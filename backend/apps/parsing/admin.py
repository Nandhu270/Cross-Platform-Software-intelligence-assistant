"""Admin registration for ParsedDocument records."""

from django.contrib import admin

from apps.parsing.models import ParsedDocument


@admin.register(ParsedDocument)
class ParsedDocumentAdmin(admin.ModelAdmin):
    list_display = (
        "file_path",
        "repository",
        "language",
        "parser_name",
        "status",
        "symbols_count",
        "errors_count",
        "updated_at",
    )
    list_filter = ("status", "language", "document_type", "parser_name")
    search_fields = ("file_path", "repository__repository_identifier")
    readonly_fields = ("created_at", "updated_at")
