"""Django admin registration for Project model."""

from django.contrib import admin

from apps.projects.models import Project


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    """Admin view for organization-scoped projects."""

    list_display = ("name", "organization", "created_by", "is_archived", "updated_at")
    list_filter = ("is_archived",)
    search_fields = ("name", "organization__name", "created_by__email")
    readonly_fields = ("created_at", "updated_at", "archived_at")
