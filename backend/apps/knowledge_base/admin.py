"""Admin registration for vector index tracking entries."""

from django.contrib import admin

from apps.knowledge_base.models import DocumentChunk, VectorIndexEntry


@admin.register(DocumentChunk)
class DocumentChunkAdmin(admin.ModelAdmin):
    list_display = (
        "chunk_id",
        "file_path",
        "start_line",
        "end_line",
        "language",
        "token_count",
        "updated_at",
    )
    list_filter = ("document_type", "language", "chunk_version")
    search_fields = ("chunk_id", "file_path", "repository__repository_identifier")
    readonly_fields = ("created_at", "updated_at")


@admin.register(VectorIndexEntry)
class VectorIndexEntryAdmin(admin.ModelAdmin):
    list_display = (
        "chunk_id",
        "project",
        "repository",
        "indexing_status",
        "language",
        "file_path",
        "indexed_at",
    )
    list_filter = ("indexing_status", "source_type", "language", "embedding_provider")
    search_fields = ("chunk_id", "file_path", "document_id", "project__name")
    readonly_fields = ("created_at", "updated_at", "indexed_at")
