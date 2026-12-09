"""Serializers for organization memberships and role updates."""

from rest_framework import serializers

from apps.organizations.models import Membership, OrganizationRole


class MembershipSerializer(serializers.ModelSerializer):
    """Read serializer for organization memberships."""

    user_id = serializers.UUIDField(source="user.id", read_only=True)
    email = serializers.EmailField(source="user.email", read_only=True)
    full_name = serializers.CharField(source="user.full_name", read_only=True)
    job_title = serializers.CharField(source="user.job_title", read_only=True)

    class Meta:
        model = Membership
        fields = (
            "id",
            "organization",
            "user_id",
            "email",
            "full_name",
            "job_title",
            "role",
            "joined_at",
            "updated_at",
        )
        read_only_fields = fields


class MembershipCreateSerializer(serializers.Serializer):
    """Validate payload for adding a user to an organization."""

    email = serializers.EmailField(max_length=255)
    role = serializers.ChoiceField(
        choices=OrganizationRole.choices,
        default=OrganizationRole.MEMBER,
    )


class MembershipUpdateSerializer(serializers.Serializer):
    """Validate payload for updating a member's organization role."""

    role = serializers.ChoiceField(choices=OrganizationRole.choices)
