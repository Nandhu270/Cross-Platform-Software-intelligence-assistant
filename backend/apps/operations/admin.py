"""Admin registrations for audit logs and pipeline run records."""

from django.contrib import admin

from apps.operations.models import AuditLog, PipelineRun


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "action", "outcome", "actor_email", "organization", "project")
    list_filter = ("outcome", "action")
    search_fields = ("actor_email", "action", "resource_id")
    readonly_fields = ("id", "created_at")


@admin.register(PipelineRun)
class PipelineRunAdmin(admin.ModelAdmin):
    list_display = ("started_at", "stage", "status", "duration_ms", "items_processed", "project")
    list_filter = ("stage", "status")
    readonly_fields = ("id", "started_at", "finished_at")
