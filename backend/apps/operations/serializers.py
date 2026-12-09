"""DRF serializers for audit logs and pipeline runs."""

from rest_framework import serializers

from apps.operations.models import AuditLog, PipelineRun


class AuditLogSerializer(serializers.ModelSerializer):
    """Read serializer for security and operational audit records."""

    class Meta:
        model = AuditLog
        fields = (
            "id",
            "organization_id",
            "project_id",
            "actor_id",
            "actor_email",
            "action",
            "outcome",
            "resource_type",
            "resource_id",
            "request_id",
            "ip_address",
            "details",
            "created_at",
        )
        read_only_fields = fields


class PipelineRunSerializer(serializers.ModelSerializer):
    """Read serializer for stage timing and failure status records."""

    class Meta:
        model = PipelineRun
        fields = (
            "id",
            "organization_id",
            "project_id",
            "repository_id",
            "stage",
            "status",
            "duration_ms",
            "items_processed",
            "items_skipped",
            "items_failed",
            "error_message",
            "metrics",
            "started_at",
            "finished_at",
        )
        read_only_fields = fields
