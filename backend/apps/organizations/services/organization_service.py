"""Organization lifecycle and tenant-scoped workspace services."""

import re

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from django.utils.text import slugify
from rest_framework import status

from apps.organizations.models import Membership, Organization, OrganizationRole
from apps.organizations.permissions import resolve_organization_membership
from config.exceptions import ServiceError


def _generate_unique_slug(base_value: str, exclude_org_id=None) -> str:
    """Create a unique slug from name or explicit slug."""
    base_slug = slugify(base_value)[:140] or "workspace"
    candidate = base_slug
    counter = 2
    queryset = Organization.objects.all()
    if exclude_org_id is not None:
        queryset = queryset.exclude(pk=exclude_org_id)

    while queryset.filter(slug=candidate).exists():
        suffix = f"-{counter}"
        candidate = f"{base_slug[: 155 - len(suffix)]}{suffix}"
        counter += 1
    return candidate


def list_user_organizations(
    user, *, archived_only: bool = False, include_archived: bool = False
) -> list[dict]:
    """Return organizations the authenticated user belongs to with role metadata."""
    filters = {"user": user}
    if archived_only:
        filters["organization__is_archived"] = True
    elif not include_archived:
        filters["organization__is_archived"] = False

    memberships = (
        Membership.objects.select_related("organization", "organization__owner")
        .filter(**filters)
        .annotate(
            member_count=Count("organization__memberships", distinct=True),
            project_count=Count(
                "organization__projects",
                filter=Q(organization__projects__is_archived=False),
                distinct=True,
            ),
        )
        .order_by("organization__name", "-organization__created_at")
    )

    results = []
    for membership in memberships:
        org = membership.organization
        org.current_user_role = membership.role
        org.member_count = membership.member_count
        org.project_count = membership.project_count
        results.append(org)
    return results


def create_organization(*, user, name: str, slug: str | None = None) -> Organization:
    """Create an organization and assign the creator as Owner."""
    clean_name = name.strip()
    if slug is not None and slug.strip():
        normalized_slug = slugify(slug.strip())
        if not normalized_slug or not re.match(r"^[a-z0-9-]+$", normalized_slug):
            raise ServiceError(
                message="Slug must contain only lowercase letters, numbers, and hyphens.",
                code="invalid_slug",
                status_code=status.HTTP_400_BAD_REQUEST,
                details={"slug": ["Enter a valid slug using letters, numbers, and hyphens."]},
            )
        if Organization.objects.filter(slug=normalized_slug).exists():
            raise ServiceError(
                message="An organization with this slug already exists.",
                code="slug_already_exists",
                status_code=status.HTTP_400_BAD_REQUEST,
                details={"slug": ["An organization with this slug already exists."]},
            )
        final_slug = normalized_slug
    else:
        final_slug = _generate_unique_slug(clean_name)

    with transaction.atomic():
        organization = Organization.objects.create(
            name=clean_name,
            slug=final_slug,
            owner=user,
        )
        Membership.objects.create(
            organization=organization,
            user=user,
            role=OrganizationRole.OWNER,
        )

    organization.current_user_role = OrganizationRole.OWNER
    organization.member_count = 1
    organization.project_count = 0
    return organization


def get_organization_for_user(*, user, organization_id) -> Organization:
    """Retrieve an organization only if the user is a member."""
    membership = resolve_organization_membership(
        user=user,
        organization_id=organization_id,
        minimum_role=OrganizationRole.VIEWER,
    )
    org = (
        Organization.objects.select_related("owner")
        .annotate(
            member_count=Count("memberships", distinct=True),
            project_count=Count(
                "projects",
                filter=Q(projects__is_archived=False),
                distinct=True,
            ),
        )
        .get(pk=membership.organization_id)
    )
    org.current_user_role = membership.role
    return org


def update_organization(*, user, organization_id, data: dict) -> Organization:
    """Update organization details when user has Admin or Owner role."""
    membership = resolve_organization_membership(
        user=user,
        organization_id=organization_id,
        minimum_role=OrganizationRole.ADMIN,
    )
    organization = membership.organization
    updated_fields: list[str] = []

    if "name" in data:
        organization.name = data["name"].strip()
        updated_fields.append("name")

    if "slug" in data and data["slug"].strip():
        candidate_slug = slugify(data["slug"].strip())
        if not candidate_slug:
            raise ServiceError(
                message="Invalid organization slug.",
                code="invalid_slug",
                status_code=status.HTTP_400_BAD_REQUEST,
                details={"slug": ["Enter a valid slug."]},
            )
        if (
            Organization.objects.exclude(pk=organization.pk)
            .filter(slug=candidate_slug)
            .exists()
        ):
            raise ServiceError(
                message="An organization with this slug already exists.",
                code="slug_already_exists",
                status_code=status.HTTP_400_BAD_REQUEST,
                details={"slug": ["An organization with this slug already exists."]},
            )
        organization.slug = candidate_slug
        updated_fields.append("slug")

    if updated_fields:
        updated_fields.append("updated_at")
        organization.save(update_fields=updated_fields)

    return get_organization_for_user(user=user, organization_id=organization.pk)


def archive_organization(*, user, organization_id) -> Organization:
    """Safely archive an organization and its active projects (Owner only)."""
    membership = resolve_organization_membership(
        user=user,
        organization_id=organization_id,
        minimum_role=OrganizationRole.OWNER,
    )
    organization = membership.organization
    now = timezone.now()

    with transaction.atomic():
        organization.is_archived = True
        organization.archived_at = now
        organization.save(update_fields=["is_archived", "archived_at", "updated_at"])
        organization.projects.filter(is_archived=False).update(
            is_archived=True,
            archived_at=now,
            updated_at=now,
        )

    organization.current_user_role = membership.role
    return organization


def unarchive_organization(*, user, organization_id) -> Organization:
    """Restore a previously archived organization and its org-archived projects (Owner only)."""
    membership = resolve_organization_membership(
        user=user,
        organization_id=organization_id,
        minimum_role=OrganizationRole.OWNER,
        allow_archived=True,
    )
    organization = membership.organization
    if not organization.is_archived:
        raise ServiceError(
            message="Organization is already active.",
            code="organization_not_archived",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    prev_archived_at = organization.archived_at
    now = timezone.now()
    with transaction.atomic():
        organization.is_archived = False
        organization.archived_at = None
        organization.save(update_fields=["is_archived", "archived_at", "updated_at"])
        if prev_archived_at is not None:
            organization.projects.filter(
                is_archived=True, archived_at=prev_archived_at
            ).update(
                is_archived=False,
                archived_at=None,
                updated_at=now,
            )

    return get_organization_for_user(user=user, organization_id=organization.pk)
