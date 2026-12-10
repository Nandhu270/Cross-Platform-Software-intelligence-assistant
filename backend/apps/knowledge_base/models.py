"""Models for tracking vector indexing state in the relational database."""

import uuid

from django.conf import settings
from django.db import models

from apps.ingestion.models import Repository
from apps.parsing.models import ParsedDocument
from apps.projects.models import Project


class ExternalSourceType(models.TextChoices):
    """Supported non-code and external engineering document/record sources."""

    MARKDOWN = "markdown", "Markdown"
    HTML = "html", "HTML Documentation"
    PDF = "pdf", "PDF Document"
    OPENAPI = "openapi", "OpenAPI Specification"
    JSON = "json", "JSON Document"
    YAML = "yaml", "YAML Document"
    JIRA_ISSUE = "jira_issue", "Jira Issue"
    GITHUB_ISSUE = "github_issue", "GitHub Issue"
    PULL_REQUEST = "pull_request", "Pull Request"
    COMMIT = "commit", "Git Commit"


class ExternalSourceDocument(models.Model):
    """Project-scoped multi-source document or engineering record (PDF, OpenAPI, Jira, PR, Commit)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="external_sources",
    )
    repository = models.ForeignKey(
        Repository,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="external_sources",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_external_sources",
    )
    source_type = models.CharField(
        max_length=32,
        choices=ExternalSourceType.choices,
        db_index=True,
    )
    external_id = models.CharField(max_length=255)
    title = models.CharField(max_length=300)
    file_path = models.CharField(max_length=500)
    language = models.CharField(max_length=64, db_index=True)
    document_type = models.CharField(max_length=32, db_index=True)
    source_url = models.CharField(max_length=1000, blank=True, default="")
    source_timestamp = models.DateTimeField(null=True, blank=True)
    version = models.CharField(max_length=128, blank=True, default="1")
    content_hash = models.CharField(max_length=64, db_index=True)
    permissions = models.JSONField(default=dict)
    storage_key = models.CharField(max_length=500, blank=True, default="")
    parse_status = models.CharField(max_length=32, default="parsed")
    parsed_payload = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "knowledge_base_external_source"
        ordering = ["-updated_at", "file_path"]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "source_type", "external_id"],
                name="unique_project_external_source_id",
            )
        ]

    def __str__(self) -> str:
        return f"{self.source_type}:{self.external_id} ({self.project_id})"


class DocumentChunk(models.Model):
    """Persisted canonical chunk ready for embedding and vector indexing across all sources."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="chunks",
    )
    repository = models.ForeignKey(
        Repository,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="chunks",
    )
    parsed_document = models.ForeignKey(
        ParsedDocument,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="chunks",
    )
    external_source = models.ForeignKey(
        ExternalSourceDocument,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="chunks",
    )
    chunk_id = models.CharField(max_length=150)
    parent_chunk_id = models.CharField(max_length=150, null=True, blank=True)
    document_type = models.CharField(max_length=32, db_index=True)
    language = models.CharField(max_length=64, db_index=True)
    file_path = models.CharField(max_length=500)
    start_line = models.PositiveIntegerField()
    end_line = models.PositiveIntegerField()
    token_count = models.PositiveIntegerField(default=0)
    content = models.TextField()
    content_hash = models.CharField(max_length=64, db_index=True)
    chunk_version = models.CharField(max_length=32, default="1.0.0")
    metadata = models.JSONField(default=dict)
    source_location = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "knowledge_base_document_chunk"
        ordering = ["file_path", "start_line", "end_line"]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "chunk_id"],
                name="unique_project_document_chunk_id",
            )
        ]

    def __str__(self) -> str:
        return f"{self.file_path}:{self.start_line}-{self.end_line} ({self.chunk_id})"


class IndexingStatus(models.TextChoices):
    """Lifecycle status of a chunk in the vector store."""

    PENDING = "pending", "Pending"
    INDEXED = "indexed", "Indexed"
    FAILED = "failed", "Failed"
    EVICTED = "evicted", "Evicted (MySQL Retained)"


class CacheTier(models.TextChoices):
    """Tier classification controlling vector eviction policy."""

    CORE = "core", "Core (Pinned)"
    ON_DEMAND = "on_demand", "On-Demand (LRU/TTL Cached)"


class VectorIndexEntry(models.Model):
    """Tracks indexed chunk point IDs, provenance, tier, and LRU access telemetry alongside Qdrant."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="vector_entries",
    )
    repository = models.ForeignKey(
        Repository,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="vector_entries",
    )
    external_source = models.ForeignKey(
        ExternalSourceDocument,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="vector_entries",
    )
    document_chunk = models.OneToOneField(
        DocumentChunk,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="vector_entry",
    )
    document_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    chunk_id = models.CharField(max_length=150)
    qdrant_point_id = models.UUIDField(db_index=True)
    source_type = models.CharField(max_length=64, default="github")
    language = models.CharField(max_length=64, blank=True, default="unknown")
    file_path = models.CharField(max_length=500, blank=True, default="")
    source_location = models.JSONField(default=dict)
    content_hash = models.CharField(max_length=64, blank=True, default="")
    chunk_version = models.CharField(max_length=32, default="1.0.0")
    embedding_provider = models.CharField(max_length=64, blank=True, default="")
    embedding_model = models.CharField(max_length=150, blank=True, default="")
    cache_tier = models.CharField(
        max_length=24,
        choices=CacheTier.choices,
        default=CacheTier.CORE,
        db_index=True,
    )
    access_count = models.PositiveIntegerField(default=0)
    last_accessed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    indexing_status = models.CharField(
        max_length=32,
        choices=IndexingStatus.choices,
        default=IndexingStatus.PENDING,
        db_index=True,
    )
    last_error = models.TextField(blank=True, default="")
    indexed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "knowledge_base_vector_index_entry"
        ordering = ["-updated_at"]
        indexes = [
            models.Index(
                fields=["project", "cache_tier", "indexing_status", "last_accessed_at"],
                name="idx_vindex_tier_lru",
            )
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "chunk_id"],
                name="unique_project_chunk_vector_entry",
            )
        ]

    def __str__(self) -> str:
        return f"{self.project_id}:{self.chunk_id}"
