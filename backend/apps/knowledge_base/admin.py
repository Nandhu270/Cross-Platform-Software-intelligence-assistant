"""Admin registration for vector index tracking entries."""

from django.contrib import admin

from apps.knowledge_base.models import VectorIndexEntry


@admin.register(VectorIndexEntry)
class VectorIndexEntryAdmin(admin.ModelAdmin):
    list_display = ("chunk_id", "project", "language", "file_path", "updated_at")
    list_filter = ("source_type", "language")
    search_fields = ("chunk_id", "file_path", "project__name")
    readonly_fields = ("created_at", "updated_at")
