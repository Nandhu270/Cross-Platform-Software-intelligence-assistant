"""Models for tracking vector indexing state in the relational database."""

import uuid

from django.db import models

from apps.projects.models import Project


class VectorIndexEntry(models.Model):
    """Tracks indexed chunk point IDs and metadata in MySQL alongside Qdrant."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="vector_entries",
    )
    chunk_id = models.CharField(max_length=150)
    qdrant_point_id = models.UUIDField(db_index=True)
    source_type = models.CharField(max_length=64, default="github")
    language = models.CharField(max_length=64, blank=True, default="unknown")
    file_path = models.CharField(max_length=500, blank=True, default="")
    content_hash = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "knowledge_base_vector_index_entry"
        ordering = ["-updated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "chunk_id"],
                name="unique_project_chunk_vector_entry",
            )
        ]

    def __str__(self) -> str:
        return f"{self.project_id}:{self.chunk_id}"
