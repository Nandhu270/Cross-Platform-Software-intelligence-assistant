"""Serializers for knowledge base vector indexing and hybrid search."""

from rest_framework import serializers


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
    language = serializers.CharField(max_length=64, required=False)
    file_path = serializers.CharField(max_length=500, required=False)
