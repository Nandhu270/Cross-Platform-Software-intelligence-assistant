"""Models storing canonical parse results and parser status per SourceFile."""

import uuid

from django.db import models

from apps.ingestion.models import Repository, SourceFile


class ParseStatus(models.TextChoices):
    """Possible outcomes recorded when parsing a SourceFile."""

    PARSED = "parsed", "Parsed"
    PARTIAL = "partial", "Partial (Syntax Errors)"
    FALLBACK = "fallback", "Fallback"
    EMPTY = "empty", "Empty"
    SKIPPED_LARGE = "skipped_large", "Skipped (Too Large)"
    FAILED = "failed", "Failed"


class ParsedDocument(models.Model):
    """Persisted canonical parse result for an ingested SourceFile."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    repository = models.ForeignKey(
        Repository,
        on_delete=models.CASCADE,
        related_name="parsed_documents",
    )
    source_file = models.OneToOneField(
        SourceFile,
        on_delete=models.CASCADE,
        related_name="parsed_document",
    )
    file_path = models.CharField(max_length=500)
    language = models.CharField(max_length=64, db_index=True)
    document_type = models.CharField(max_length=32, db_index=True)
    parser_name = models.CharField(max_length=100)
    parser_version = models.CharField(max_length=32)
    status = models.CharField(
        max_length=32,
        choices=ParseStatus.choices,
        db_index=True,
    )
    symbols_count = models.PositiveIntegerField(default=0)
    imports_count = models.PositiveIntegerField(default=0)
    errors_count = models.PositiveIntegerField(default=0)
    source_commit_sha = models.CharField(max_length=64, blank=True, default="")
    content_hash = models.CharField(max_length=64, blank=True, default="")
    parsed_payload = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "parsing_parsed_document"
        ordering = ["file_path"]

    def __str__(self) -> str:
        return f"{self.file_path} ({self.parser_name}: {self.status})"
