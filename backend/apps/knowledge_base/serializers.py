"""Serializers for knowledge base vector indexing and hybrid search."""

from rest_framework import serializers

from apps.knowledge_base.models import (
    DocumentChunk,
    ExternalSourceDocument,
    ExternalSourceType,
    VectorIndexEntry,
)


class VectorIndexEntrySerializer(serializers.ModelSerializer):
    """Read serializer for tracking per-chunk vector indexing status."""

    class Meta:
        model = VectorIndexEntry
        fields = (
            "id",
            "project",
            "repository",
            "document_id",
            "chunk_id",
            "qdrant_point_id",
            "source_type",
            "language",
            "file_path",
            "source_location",
            "content_hash",
            "chunk_version",
            "embedding_provider",
            "embedding_model",
            "cache_tier",
            "access_count",
            "last_accessed_at",
            "indexing_status",
            "last_error",
            "indexed_at",
            "updated_at",
        )
        read_only_fields = fields


class DocumentChunkSerializer(serializers.ModelSerializer):
    """Canonical chunk serializer matching the unified chunk output schema."""

    document_id = serializers.SerializerMethodField()
    project_id = serializers.UUIDField(source="project.id", read_only=True)
    repository_id = serializers.UUIDField(source="repository.id", read_only=True, allow_null=True)
    external_source_id = serializers.UUIDField(source="external_source.id", read_only=True, allow_null=True)

    def get_document_id(self, obj: DocumentChunk) -> str:
        if obj.external_source_id:
            return str(obj.external_source_id)
        if obj.parsed_document_id:
            return str(obj.parsed_document.source_file_id)
        return str(obj.id)

    class Meta:
        model = DocumentChunk
        fields = (
            "chunk_id",
            "document_id",
            "project_id",
            "repository_id",
            "external_source_id",
            "content",
            "document_type",
            "language",
            "metadata",
            "parent_chunk_id",
            "source_location",
            "content_hash",
            "chunk_version",
            "token_count",
            "updated_at",
        )
        read_only_fields = fields


class ChunkUpsertItemSerializer(serializers.Serializer):
    """Validate an individual chunk record for embedding and Qdrant upsert."""

    chunk_id = serializers.CharField(max_length=150)
    content = serializers.CharField(min_length=1)
    source_type = serializers.CharField(max_length=64, required=False, default="github")
    language = serializers.CharField(max_length=64, required=False, default="unknown")
    file_path = serializers.CharField(
        max_length=500, required=False, allow_blank=True, default=""
    )


class ChunkUpsertBatchSerializer(serializers.Serializer):
    """Validate batch chunk upsert payload."""

    chunks = ChunkUpsertItemSerializer(many=True, min_length=1, max_length=64)


class ChunkDeleteSerializer(serializers.Serializer):
    """Validate chunk deletion request by chunk_ids or file_path."""

    chunk_ids = serializers.ListField(
        child=serializers.CharField(max_length=150), required=False
    )
    file_path = serializers.CharField(max_length=500, required=False)

    def validate(self, attrs):
        if not attrs.get("chunk_ids") and not attrs.get("file_path"):
            raise serializers.ValidationError(
                "Provide either 'chunk_ids' or 'file_path' to delete chunks."
            )
        return attrs


class HybridSearchSerializer(serializers.Serializer):
    """Validate tenant-scoped search request (never accepts client tenant_id)."""

    query = serializers.CharField(min_length=1, max_length=4000)
    mode = serializers.ChoiceField(
        choices=("hybrid", "dense", "sparse"), default="hybrid"
    )
    limit = serializers.IntegerField(min_value=1, max_value=50, default=10)
    source_type = serializers.CharField(max_length=64, required=False)
    document_type = serializers.CharField(max_length=32, required=False)
    language = serializers.CharField(max_length=64, required=False)
    file_path = serializers.CharField(max_length=500, required=False)


class ExternalSourceDocumentSerializer(serializers.ModelSerializer):
    """Read serializer for multi-source documents and software engineering records."""

    class Meta:
        model = ExternalSourceDocument
        fields = (
            "id",
            "project_id",
            "repository_id",
            "source_type",
            "external_id",
            "title",
            "file_path",
            "language",
            "document_type",
            "source_url",
            "source_timestamp",
            "version",
            "content_hash",
            "permissions",
            "parse_status",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields


class ExternalSourceIngestSerializer(serializers.Serializer):
    """Validate ingestion requests for Markdown, HTML, PDF, OpenAPI, JSON/YAML, Jira, PR, and Commit."""

    source_type = serializers.ChoiceField(choices=ExternalSourceType.choices)
    external_id = serializers.CharField(min_length=1, max_length=255)
    file_path = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    title = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")
    content = serializers.CharField(required=False, allow_blank=True, default="")
    content_base64 = serializers.CharField(required=False, allow_blank=True, default="")
    record = serializers.JSONField(required=False, allow_null=True)
    file = serializers.FileField(required=False, allow_null=True)
    source_url = serializers.CharField(max_length=1000, required=False, allow_blank=True, default="")
    source_timestamp = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    version = serializers.CharField(max_length=128, required=False, allow_blank=True, default="1")
    permissions = serializers.JSONField(required=False, default=dict)
    repository_id = serializers.UUIDField(required=False, allow_null=True)
    auto_index = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs):
        has_payload = any(
            [
                bool(attrs.get("content")),
                bool(attrs.get("content_base64")),
                attrs.get("record") is not None,
                attrs.get("file") is not None,
            ]
        )
        if not has_payload:
            raise serializers.ValidationError(
                "Provide 'content', 'content_base64', 'record', or multipart 'file'."
            )
        return attrs
