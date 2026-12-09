"""Relational models for security audit trails and pipeline execution status tracking."""

import uuid

from django.conf import settings
from django.db import models

from apps.ingestion.models import Repository
from apps.organizations.models import Organization
from apps.projects.models import Project


class AuditOutcome(models.TextChoices):
    """Normalized outcomes for security and operational audit logs."""

    SUCCESS = "success", "Success"
    DENIED = "denied", "Denied"
    FAILURE = "failure", "Failure"


class PipelineStage(models.TextChoices):
    """Supported synchronous processing pipeline stages."""

    INGESTION = "ingestion", "Ingestion"
    PARSING = "parsing", "Parsing"
    CHUNKING = "chunking", "Chunking"
    INDEXING = "indexing", "Embedding & Vector Indexing"
    MULTI_SOURCE = "multi_source", "Multi-Source Ingestion"
    GRAPH_BUILD = "graph_build", "Knowledge Graph Build"


class PipelineStatus(models.TextChoices):
    """Execution statuses for tracked pipeline runs."""

    RUNNING = "running", "Running"
    COMPLETED = "completed", "Completed"
    FAILED = "failed", "Failed"


class AuditLog(models.Model):
    """Persistent security and tenant-scoped operational audit record."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_logs",
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_logs",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_logs",
    )
    actor_email = models.CharField(max_length=254, blank=True, default="")
    action = models.CharField(max_length=120, db_index=True)
    outcome = models.CharField(
        max_length=24,
        choices=AuditOutcome.choices,
        default=AuditOutcome.SUCCESS,
        db_index=True,
    )
    resource_type = models.CharField(max_length=64, blank=True, default="")
    resource_id = models.CharField(max_length=64, blank=True, default="")
    request_id = models.CharField(max_length=64, blank=True, default="")
    ip_address = models.CharField(max_length=64, blank=True, default="")
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "operations_audit_log"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["organization", "-created_at"]),
            models.Index(fields=["action", "outcome"]),
        ]

    def __str__(self) -> str:
        return f"{self.action} ({self.outcome}) by {self.actor_email or 'system'}"


class PipelineRun(models.Model):
    """Tracks timing, throughput, and failure state for processing pipeline stages."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="pipeline_runs",
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="pipeline_runs",
    )
    repository = models.ForeignKey(
        Repository,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="pipeline_runs",
    )
    triggered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="triggered_pipeline_runs",
    )
    stage = models.CharField(max_length=40, choices=PipelineStage.choices, db_index=True)
    status = models.CharField(
        max_length=24,
        choices=PipelineStatus.choices,
        default=PipelineStatus.RUNNING,
        db_index=True,
    )
    duration_ms = models.FloatField(default=0.0)
    items_processed = models.PositiveIntegerField(default=0)
    items_skipped = models.PositiveIntegerField(default=0)
    items_failed = models.PositiveIntegerField(default=0)
    error_message = models.TextField(blank=True, default="")
    metrics = models.JSONField(default=dict, blank=True)
    started_at = models.DateTimeField(auto_now_add=True, db_index=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "operations_pipeline_run"
        ordering = ["-started_at"]
        indexes = [
            models.Index(fields=["project", "stage", "-started_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.stage} [{self.status}] ({self.duration_ms:.1f} ms)"
