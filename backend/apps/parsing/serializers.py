"""Serializers for parsed documents and parser registry metadata."""

from rest_framework import serializers

from apps.parsing.models import ParsedDocument


class ParsedDocumentSummarySerializer(serializers.ModelSerializer):
    """Summary serializer for listing parsed repository files."""

    source_file_id = serializers.UUIDField(source="source_file.id", read_only=True)

    class Meta:
        model = ParsedDocument
        fields = (
            "id",
            "repository",
            "source_file_id",
            "file_path",
            "language",
            "document_type",
            "parser_name",
            "parser_version",
            "status",
            "symbols_count",
            "imports_count",
            "errors_count",
            "source_commit_sha",
            "updated_at",
        )
        read_only_fields = fields


class ParsedDocumentDetailSerializer(serializers.ModelSerializer):
    """Full canonical parse result serializer."""

    source_file_id = serializers.UUIDField(source="source_file.id", read_only=True)

    class Meta:
        model = ParsedDocument
        fields = (
            "id",
            "repository",
            "source_file_id",
            "file_path",
            "language",
            "document_type",
            "parser_name",
            "parser_version",
            "status",
            "symbols_count",
            "imports_count",
            "errors_count",
            "source_commit_sha",
            "parsed_payload",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields
