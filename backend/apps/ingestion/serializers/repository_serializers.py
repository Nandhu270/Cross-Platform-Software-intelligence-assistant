"""Serializers for repositories, source files, and GitHub connection payloads."""

from rest_framework import serializers

from apps.ingestion.models import FileProcessingStatus, Repository, SourceFile
from apps.ingestion.services.ingestion_service import is_repository_job_active


class RepositorySerializer(serializers.ModelSerializer):
    """Read serializer for connected repositories with ingestion counts."""

    project_id = serializers.UUIDField(source="project.id", read_only=True)
    project_name = serializers.CharField(source="project.name", read_only=True)
    organization_id = serializers.UUIDField(
        source="project.organization_id", read_only=True
    )
    connected_by_email = serializers.EmailField(
        source="connected_by.email", read_only=True, allow_null=True
    )
    total_files = serializers.SerializerMethodField()
    stored_files = serializers.SerializerMethodField()
    skipped_files = serializers.SerializerMethodField()
    current_user_role = serializers.SerializerMethodField()
    is_job_active = serializers.SerializerMethodField()

    class Meta:
        model = Repository
        fields = (
            "id",
            "project_id",
            "project_name",
            "organization_id",
            "connected_by_email",
            "provider",
            "repository_url",
            "repository_identifier",
            "default_branch",
            "latest_commit_sha",
            "latest_commit_date",
            "latest_commit_author",
            "latest_commit_message",
            "github_metadata",
            "is_private",
            "connection_status",
            "last_error",
            "sync_progress",
            "is_job_active",
            "ignored_files_count",
            "total_files",
            "stored_files",
            "skipped_files",
            "current_user_role",
            "last_synced_at",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields

    def get_is_job_active(self, obj):
        return is_repository_job_active(obj.id)

    def get_total_files(self, obj):
        return getattr(obj, "total_files", obj.source_files.count())

    def get_stored_files(self, obj):
        return getattr(
            obj,
            "stored_files",
            obj.source_files.filter(
                processing_status=FileProcessingStatus.STORED
            ).count(),
        )

    def get_skipped_files(self, obj):
        return getattr(
            obj,
            "skipped_files",
            obj.source_files.exclude(
                processing_status=FileProcessingStatus.STORED
            ).count(),
        )

    def get_current_user_role(self, obj):
        return getattr(obj, "current_user_role", None)


class RepositoryConnectSerializer(serializers.Serializer):
    """Validate repository connection payload."""

    repository_url = serializers.CharField(max_length=500)


class SourceFileSerializer(serializers.ModelSerializer):
    """Read serializer for ingested repository source files."""

    class Meta:
        model = SourceFile
        fields = (
            "id",
            "repository",
            "file_path",
            "file_name",
            "extension",
            "detected_language",
            "content_hash",
            "file_size",
            "source_commit_sha",
            "processing_status",
            "skip_reason",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields


class GitHubTokenConnectSerializer(serializers.Serializer):
    """Validate personal access token payload for private GitHub repository access."""

    access_token = serializers.CharField(write_only=True, trim_whitespace=True)


class GitHubOAuthCallbackSerializer(serializers.Serializer):
    """Validate GitHub OAuth callback code and signed state."""

    code = serializers.CharField()
    state = serializers.CharField()
