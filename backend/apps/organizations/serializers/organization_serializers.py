"""Serializers for organization creation, retrieval, and updates."""

from rest_framework import serializers

from apps.organizations.models import Organization


class OrganizationSerializer(serializers.ModelSerializer):
    """Read serializer for organization details with caller's role and counts."""

    owner_id = serializers.UUIDField(source="owner.id", read_only=True)
    owner_email = serializers.EmailField(source="owner.email", read_only=True)
    current_user_role = serializers.SerializerMethodField()
    member_count = serializers.SerializerMethodField()
    project_count = serializers.SerializerMethodField()

    class Meta:
        model = Organization
        fields = (
            "id",
            "name",
            "slug",
            "owner_id",
            "owner_email",
            "current_user_role",
            "member_count",
            "project_count",
            "is_archived",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields

    def get_current_user_role(self, obj):
        return getattr(obj, "current_user_role", None)

    def get_member_count(self, obj):
        return getattr(obj, "member_count", obj.memberships.count())

    def get_project_count(self, obj):
        return getattr(
            obj, "project_count", obj.projects.filter(is_archived=False).count()
        )


class OrganizationCreateSerializer(serializers.Serializer):
    """Validate payload for creating a new organization."""

    name = serializers.CharField(min_length=2, max_length=150)
    slug = serializers.CharField(
        max_length=160, required=False, allow_blank=True, default=""
    )


class OrganizationUpdateSerializer(serializers.Serializer):
    """Validate payload for updating an existing organization."""

    name = serializers.CharField(min_length=2, max_length=150, required=False)
    slug = serializers.CharField(max_length=160, required=False)
