"""Serializers for project serialization and input validation."""

from rest_framework import serializers

from apps.projects.models import Project


class ProjectSerializer(serializers.ModelSerializer):
    """Read serializer for organization-scoped projects."""

    organization_id = serializers.UUIDField(source="organization.id", read_only=True)
    organization_name = serializers.CharField(
        source="organization.name", read_only=True
    )
    created_by_id = serializers.UUIDField(
        source="created_by.id", read_only=True, allow_null=True
    )
    created_by_email = serializers.EmailField(
        source="created_by.email", read_only=True, allow_null=True
    )
    current_user_role = serializers.SerializerMethodField()

    class Meta:
        model = Project
        fields = (
            "id",
            "organization_id",
            "organization_name",
            "name",
            "description",
            "created_by_id",
            "created_by_email",
            "current_user_role",
            "is_archived",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields

    def get_current_user_role(self, obj):
        return getattr(obj, "current_user_role", None)


class ProjectCreateSerializer(serializers.Serializer):
    """Validate payload for creating a project."""

    name = serializers.CharField(min_length=2, max_length=150)
    description = serializers.CharField(
        max_length=2000, required=False, allow_blank=True, default=""
    )


class ProjectUpdateSerializer(serializers.Serializer):
    """Validate payload for updating a project."""

    name = serializers.CharField(min_length=2, max_length=150, required=False)
    description = serializers.CharField(
        max_length=2000, required=False, allow_blank=True
    )
