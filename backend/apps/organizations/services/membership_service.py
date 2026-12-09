"""Membership management and RBAC hierarchy services."""

from django.contrib.auth import get_user_model
from django.db import transaction
from rest_framework import status

from apps.organizations.models import Membership, OrganizationRole, ROLE_HIERARCHY
from apps.organizations.permissions import resolve_organization_membership
from config.exceptions import ServiceError

User = get_user_model()


def list_memberships(*, user, organization_id):
    """List memberships for an organization the user belongs to."""
    membership = resolve_organization_membership(
        user=user,
        organization_id=organization_id,
        minimum_role=OrganizationRole.VIEWER,
    )
    return (
        Membership.objects.select_related("user", "organization")
        .filter(organization=membership.organization)
        .order_by("joined_at")
    )


def add_member_by_email(*, actor, organization_id, email: str, role: str) -> Membership:
    """Add an existing user to an organization with role enforcement."""
    actor_membership = resolve_organization_membership(
        user=actor,
        organization_id=organization_id,
        minimum_role=OrganizationRole.ADMIN,
    )

    if actor_membership.role != OrganizationRole.OWNER and role in (
        OrganizationRole.OWNER,
        OrganizationRole.ADMIN,
    ):
        raise ServiceError(
            message="Only organization owners can assign Owner or Admin roles.",
            code="insufficient_role_assignment",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    normalized_email = User.objects.normalize_email(email).strip().lower()
    target_user = User.objects.filter(email=normalized_email, is_active=True).first()
    if target_user is None:
        raise ServiceError(
            message="No active user found with that email address.",
            code="user_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
            details={"email": ["No active user found with that email address."]},
        )

    if Membership.objects.filter(
        organization=actor_membership.organization, user=target_user
    ).exists():
        raise ServiceError(
            message="User is already a member of this organization.",
            code="already_member",
            status_code=status.HTTP_400_BAD_REQUEST,
            details={"email": ["User is already a member of this organization."]},
        )

    return Membership.objects.create(
        organization=actor_membership.organization,
        user=target_user,
        role=role,
    )


def update_membership_role(
    *, actor, organization_id, membership_id, new_role: str
) -> Membership:
    """Update a member's role while protecting hierarchy and last-owner invariants."""
    actor_membership = resolve_organization_membership(
        user=actor,
        organization_id=organization_id,
        minimum_role=OrganizationRole.ADMIN,
    )
    organization = actor_membership.organization

    try:
        target = Membership.objects.select_related("user", "organization").get(
            pk=membership_id, organization=organization
        )
    except Membership.DoesNotExist as exc:
        raise ServiceError(
            message="Membership not found in this organization.",
            code="membership_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        ) from exc

    if actor_membership.role != OrganizationRole.OWNER:
        if ROLE_HIERARCHY[target.role] >= ROLE_HIERARCHY[OrganizationRole.ADMIN]:
            raise ServiceError(
                message="Only organization owners can modify Owner or Admin memberships.",
                code="insufficient_role_modification",
                status_code=status.HTTP_403_FORBIDDEN,
            )
        if new_role in (OrganizationRole.OWNER, OrganizationRole.ADMIN):
            raise ServiceError(
                message="Only organization owners can promote members to Owner or Admin.",
                code="insufficient_role_assignment",
                status_code=status.HTTP_403_FORBIDDEN,
            )

    with transaction.atomic():
        if target.role == OrganizationRole.OWNER and new_role != OrganizationRole.OWNER:
            other_owner = (
                Membership.objects.filter(
                    organization=organization, role=OrganizationRole.OWNER
                )
                .exclude(pk=target.pk)
                .select_related("user")
                .first()
            )
            if other_owner is None:
                raise ServiceError(
                    message="An organization must retain at least one owner.",
                    code="last_owner_required",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            if organization.owner_id == target.user_id:
                organization.owner = other_owner.user
                organization.save(update_fields=["owner", "updated_at"])

        target.role = new_role
        target.save(update_fields=["role", "updated_at"])

    return target


def remove_membership(*, actor, organization_id, membership_id) -> None:
    """Remove a member from an organization while protecting the last owner."""
    actor_membership = resolve_organization_membership(
        user=actor,
        organization_id=organization_id,
        minimum_role=OrganizationRole.VIEWER,
    )
    organization = actor_membership.organization

    try:
        target = Membership.objects.select_related("user").get(
            pk=membership_id, organization=organization
        )
    except Membership.DoesNotExist as exc:
        raise ServiceError(
            message="Membership not found in this organization.",
            code="membership_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        ) from exc

    is_self_removal = target.user_id == actor.id
    if not is_self_removal:
        if ROLE_HIERARCHY[actor_membership.role] < ROLE_HIERARCHY[OrganizationRole.ADMIN]:
            raise ServiceError(
                message="You do not have permission to remove members.",
                code="insufficient_organization_role",
                status_code=status.HTTP_403_FORBIDDEN,
            )
        if (
            actor_membership.role != OrganizationRole.OWNER
            and ROLE_HIERARCHY[target.role] >= ROLE_HIERARCHY[OrganizationRole.ADMIN]
        ):
            raise ServiceError(
                message="Only organization owners can remove Owners or Admins.",
                code="insufficient_role_removal",
                status_code=status.HTTP_403_FORBIDDEN,
            )

    with transaction.atomic():
        if target.role == OrganizationRole.OWNER:
            other_owner = (
                Membership.objects.filter(
                    organization=organization, role=OrganizationRole.OWNER
                )
                .exclude(pk=target.pk)
                .select_related("user")
                .first()
            )
            if other_owner is None:
                raise ServiceError(
                    message="Cannot remove the last owner of an organization.",
                    code="last_owner_required",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            if organization.owner_id == target.user_id:
                organization.owner = other_owner.user
                organization.save(update_fields=["owner", "updated_at"])

        target.delete()
