"""Tenant resolution and RBAC permission helpers."""

from rest_framework import status

from apps.organizations.models import Membership, Organization, OrganizationRole, ROLE_HIERARCHY
from config.exceptions import ServiceError


def resolve_organization_membership(
    *,
    user,
    organization_id,
    minimum_role: str = OrganizationRole.VIEWER,
    allow_archived: bool = False,
) -> Membership:
    """Resolve organization membership and verify minimum RBAC role."""
    lookup = {"pk": organization_id}
    if not allow_archived:
        lookup["is_archived"] = False
    try:
        organization = Organization.objects.get(**lookup)
    except Organization.DoesNotExist as exc:
        raise ServiceError(
            message="Organization not found.",
            code="organization_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        ) from exc

    membership = (
        Membership.objects.select_related("organization", "user")
        .filter(organization=organization, user=user)
        .first()
    )
    if membership is None:
        raise ServiceError(
            message="You do not have access to this organization.",
            code="organization_access_denied",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    if ROLE_HIERARCHY.get(membership.role, 0) < ROLE_HIERARCHY.get(minimum_role, 0):
        raise ServiceError(
            message="You do not have permission to perform this action in this organization.",
            code="insufficient_organization_role",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    return membership


def has_minimum_role(role: str, minimum_role: str) -> bool:
    """Return True if role meets or exceeds minimum_role in hierarchy."""
    return ROLE_HIERARCHY.get(role, 0) >= ROLE_HIERARCHY.get(minimum_role, 0)
