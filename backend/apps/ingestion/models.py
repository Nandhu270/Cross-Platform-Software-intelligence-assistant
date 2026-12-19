"""Models for provider connections, connected repositories, and ingested source files."""

import uuid

from django.conf import settings
from django.db import models

from apps.projects.models import Project


class RepositoryProvider(models.TextChoices):
    """Supported repository hosting providers."""

    GITHUB = "github", "GitHub"


class ConnectionStatus(models.TextChoices):
    """Lifecycle states for a connected repository."""

    PENDING = "pending", "Pending"
    CONNECTED = "connected", "Connected"
    SYNCING = "syncing", "Syncing"
    SYNCED = "synced", "Synced"
    FAILED = "failed", "Failed"


class FileProcessingStatus(models.TextChoices):
    """Ingestion outcomes for individual repository files."""

    STORED = "stored", "Stored"
    SKIPPED_BINARY = "skipped_binary", "Skipped (Binary)"
    SKIPPED_LARGE = "skipped_large", "Skipped (Too Large)"
    FAILED = "failed", "Failed"


class GitProviderAccount(models.Model):
    """Stores an encrypted per-user provider token for private repository access."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="git_provider_accounts",
    )
    provider = models.CharField(
        max_length=32,
        choices=RepositoryProvider.choices,
        default=RepositoryProvider.GITHUB,
    )
    provider_username = models.CharField(max_length=150, blank=True, default="")
    encrypted_access_token = models.TextField()
    scopes = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "ingestion_git_provider_account"
        constraints = [
            models.UniqueConstraint(
                fields=["user", "provider"],
                name="unique_user_git_provider_account",
            )
        ]

    def __str__(self) -> str:
        return f"{self.user.email} ({self.provider}: {self.provider_username or 'connected'})"


class Repository(models.Model):
    """Source repository connected to a tenant-scoped Project."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="repositories",
    )
    connected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="connected_repositories",
    )
    provider = models.CharField(
        max_length=32,
        choices=RepositoryProvider.choices,
        default=RepositoryProvider.GITHUB,
    )
    repository_url = models.URLField(max_length=500)
    repository_identifier = models.CharField(max_length=255, db_index=True)
    default_branch = models.CharField(max_length=150, blank=True, default="")
    latest_commit_sha = models.CharField(max_length=64, blank=True, default="")
    latest_commit_date = models.DateTimeField(null=True, blank=True)
    latest_commit_author = models.CharField(max_length=255, blank=True, default="")
    latest_commit_message = models.TextField(blank=True, default="")
    github_metadata = models.JSONField(default=dict, blank=True)
    is_private = models.BooleanField(default=False)
    connection_status = models.CharField(
        max_length=32,
        choices=ConnectionStatus.choices,
        default=ConnectionStatus.PENDING,
    )
    last_error = models.TextField(blank=True, default="")
    sync_progress = models.JSONField(default=dict, blank=True)
    ignored_files_count = models.PositiveIntegerField(default=0)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "ingestion_repository"
        ordering = ["-updated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "provider", "repository_identifier"],
                name="unique_project_provider_repository",
            )
        ]

    def __str__(self) -> str:
        return f"{self.repository_identifier} ({self.project.name})"


class SourceFile(models.Model):
    """Ingested file metadata and provenance linked to stored raw content."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    repository = models.ForeignKey(
        Repository,
        on_delete=models.CASCADE,
        related_name="source_files",
    )
    file_path = models.CharField(max_length=500)
    file_name = models.CharField(max_length=255)
    extension = models.CharField(max_length=32, blank=True, default="")
    detected_language = models.CharField(max_length=64, blank=True, default="unknown")
    content_hash = models.CharField(max_length=64, blank=True, default="")
    file_size = models.BigIntegerField(default=0)
    storage_key = models.CharField(max_length=500, blank=True, default="")
    source_commit_sha = models.CharField(max_length=64, blank=True, default="")
    processing_status = models.CharField(
        max_length=32,
        choices=FileProcessingStatus.choices,
        default=FileProcessingStatus.STORED,
    )
    skip_reason = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "ingestion_source_file"
        ordering = ["file_path"]
        constraints = [
            models.UniqueConstraint(
                fields=["repository", "file_path"],
                name="unique_repository_source_file_path",
            )
        ]

    def __str__(self) -> str:
        return f"{self.repository.repository_identifier}:{self.file_path}"


class JiraConnection(models.Model):
    """Stores encrypted per-user Jira credentials (API Token or Data Center PAT) for a Jira site."""

    class AuthType(models.TextChoices):
        AUTO = "auto", "Auto"
        BASIC = "basic", "Email + API Token (Jira Cloud)"
        BEARER = "bearer", "Personal Access Token (Jira Server / DC)"
        NONE = "none", "Public / No Auth"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="jira_connections",
    )
    base_url = models.URLField(max_length=255)
    auth_type = models.CharField(
        max_length=16,
        choices=AuthType.choices,
        default=AuthType.AUTO,
    )
    user_email = models.EmailField(max_length=255, blank=True, default="")
    display_name = models.CharField(max_length=255, blank=True, default="")
    encrypted_api_token = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "ingestion_jira_connection"
        ordering = ["-updated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "base_url"],
                name="unique_user_jira_base_url",
            )
        ]

    def __str__(self) -> str:
        return f"{self.user.email} -> {self.base_url} ({self.auth_type})"


class JiraSyncSource(models.Model):
    """Tracks Jira links (issue, project, or JQL URLs) connected and synced into a project."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="jira_sources",
    )
    connected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="connected_jira_sources",
    )
    source_key = models.CharField(max_length=255)
    source_url = models.URLField(max_length=1000)
    base_url = models.URLField(max_length=255)
    target_type = models.CharField(max_length=32, default="issue")
    issue_key = models.CharField(max_length=64, blank=True, default="", db_index=True)
    project_key = models.CharField(max_length=64, blank=True, default="", db_index=True)
    jql = models.TextField(blank=True, default="")
    synced_issue_keys = models.JSONField(default=list, blank=True)
    issues_synced_count = models.PositiveIntegerField(default=0)
    connection_status = models.CharField(
        max_length=32,
        choices=ConnectionStatus.choices,
        default=ConnectionStatus.PENDING,
    )
    last_error = models.TextField(blank=True, default="")
    last_synced_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "ingestion_jira_sync_source"
        ordering = ["-updated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "source_key"],
                name="unique_project_jira_source_key",
            )
        ]

    def __str__(self) -> str:
        return f"Jira:{self.source_key} ({self.project.name})"
