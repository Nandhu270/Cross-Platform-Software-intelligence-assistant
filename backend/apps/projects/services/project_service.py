"""Project CRUD and cross-tenant isolation services."""

from django.utils import timezone
from rest_framework import status

from apps.organizations.models import OrganizationRole
from apps.organizations.permissions import resolve_organization_membership
from apps.projects.models import Project
from config.exceptions import ServiceError


def list_organization_projects(
    *,
    user,
    organization_id,
    archived_only: bool = False,
    include_archived: bool = False,
):
    """Return projects in an active organization where user is a member."""
    membership = resolve_organization_membership(
        user=user,
        organization_id=organization_id,
        minimum_role=OrganizationRole.VIEWER,
    )
    qs = Project.objects.select_related("organization", "created_by").filter(
        organization=membership.organization
    )
    if archived_only:
        qs = qs.filter(is_archived=True)
    elif not include_archived:
        qs = qs.filter(is_archived=False)
    projects = list(qs.order_by("-updated_at", "name"))
    for project in projects:
        project.current_user_role = membership.role
    return projects


def create_project(
    *, user, organization_id, name: str, description: str = ""
) -> Project:
    """Create a project within an organization if user has Member+ role."""
    membership = resolve_organization_membership(
        user=user,
        organization_id=organization_id,
        minimum_role=OrganizationRole.MEMBER,
    )
    organization = membership.organization
    clean_name = name.strip()

    if Project.objects.filter(
        organization=organization,
        name__iexact=clean_name,
        is_archived=False,
    ).exists():
        raise ServiceError(
            message="A project with this name already exists in the organization.",
            code="project_name_exists",
            status_code=status.HTTP_400_BAD_REQUEST,
            details={
                "name": ["A project with this name already exists in the organization."]
            },
        )

    project = Project.objects.create(
        organization=organization,
        name=clean_name,
        description=description.strip(),
        created_by=user,
    )
    project.current_user_role = membership.role
    return project


def _resolve_project_with_membership(
    *,
    user,
    project_id,
    organization_id=None,
    minimum_role: str = OrganizationRole.VIEWER,
) -> Project:
    """Fetch an active project, verify org scope, and validate user membership/role."""
    try:
        project = Project.objects.select_related("organization", "created_by").get(
            pk=project_id,
            is_archived=False,
            organization__is_archived=False,
        )
    except Project.DoesNotExist as exc:
        raise ServiceError(
            message="Project not found.",
            code="project_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        ) from exc

    if organization_id is not None and str(project.organization_id) != str(
        organization_id
    ):
        raise ServiceError(
            message="Project not found in this organization.",
            code="project_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    membership = resolve_organization_membership(
        user=user,
        organization_id=project.organization_id,
        minimum_role=minimum_role,
    )
    project.current_user_role = membership.role
    return project


def get_project_for_user(*, user, project_id, organization_id=None) -> Project:
    """Retrieve a project after verifying tenant membership."""
    return _resolve_project_with_membership(
        user=user,
        project_id=project_id,
        organization_id=organization_id,
        minimum_role=OrganizationRole.VIEWER,
    )


def update_project(
    *, user, project_id, data: dict, organization_id=None
) -> Project:
    """Update a project when user has Member+ role in its organization."""
    project = _resolve_project_with_membership(
        user=user,
        project_id=project_id,
        organization_id=organization_id,
        minimum_role=OrganizationRole.MEMBER,
    )
    updated_fields: list[str] = []

    if "name" in data:
        clean_name = data["name"].strip()
        if (
            Project.objects.exclude(pk=project.pk)
            .filter(
                organization=project.organization,
                name__iexact=clean_name,
                is_archived=False,
            )
            .exists()
        ):
            raise ServiceError(
                message="A project with this name already exists in the organization.",
                code="project_name_exists",
                status_code=status.HTTP_400_BAD_REQUEST,
                details={
                    "name": [
                        "A project with this name already exists in the organization."
                    ]
                },
            )
        project.name = clean_name
        updated_fields.append("name")

    if "description" in data:
        project.description = data["description"].strip()
        updated_fields.append("description")

    if updated_fields:
        updated_fields.append("updated_at")
        project.save(update_fields=updated_fields)

    return project


def archive_project(*, user, project_id, organization_id=None) -> Project:
    """Safely archive a project when user has Admin or Owner role."""
    project = _resolve_project_with_membership(
        user=user,
        project_id=project_id,
        organization_id=organization_id,
        minimum_role=OrganizationRole.ADMIN,
    )
    project.is_archived = True
    project.archived_at = timezone.now()
    project.save(update_fields=["is_archived", "archived_at", "updated_at"])
    return project


def unarchive_project(*, user, project_id, organization_id=None) -> Project:
    """Restore an archived project when user has Admin or Owner role."""
    try:
        project = Project.objects.select_related("organization", "created_by").get(
            pk=project_id,
        )
    except Project.DoesNotExist as exc:
        raise ServiceError(
            message="Project not found.",
            code="project_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        ) from exc

    if organization_id is not None and str(project.organization_id) != str(
        organization_id
    ):
        raise ServiceError(
            message="Project not found in this organization.",
            code="project_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    if project.organization.is_archived:
        raise ServiceError(
            message="Unarchive the parent organization before unarchiving this project.",
            code="organization_archived",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    membership = resolve_organization_membership(
        user=user,
        organization_id=project.organization_id,
        minimum_role=OrganizationRole.ADMIN,
    )

    if not project.is_archived:
        raise ServiceError(
            message="Project is already active.",
            code="project_not_archived",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    if (
        Project.objects.exclude(pk=project.pk)
        .filter(
            organization=project.organization,
            name__iexact=project.name,
            is_archived=False,
        )
        .exists()
    ):
        raise ServiceError(
            message="An active project with this name already exists in the organization.",
            code="project_name_exists",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    project.is_archived = False
    project.archived_at = None
    project.save(update_fields=["is_archived", "archived_at", "updated_at"])
    project.current_user_role = membership.role
    return project
