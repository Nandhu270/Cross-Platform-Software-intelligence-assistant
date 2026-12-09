"""DRF serializers for knowledge graph requests."""

from rest_framework import serializers


class GraphSearchSerializer(serializers.Serializer):
    """Validate integrated vector + knowledge graph retrieval request."""

    query = serializers.CharField(min_length=1, max_length=4000)
    mode = serializers.ChoiceField(choices=("hybrid", "dense", "sparse"), default="hybrid")
    limit = serializers.IntegerField(min_value=1, max_value=30, default=10)
    include_inferred = serializers.BooleanField(default=True, required=False)
    source_type = serializers.CharField(max_length=64, required=False)
    document_type = serializers.CharField(max_length=32, required=False)
    language = serializers.CharField(max_length=64, required=False)
    file_path = serializers.CharField(max_length=500, required=False)
