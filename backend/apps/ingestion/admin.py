"""Django admin registrations for repository ingestion models."""

from django.contrib import admin

from apps.ingestion.models import GitProviderAccount, Repository, SourceFile


@admin.register(GitProviderAccount)
class GitProviderAccountAdmin(admin.ModelAdmin):
    list_display = ("user", "provider", "provider_username", "updated_at")
    search_fields = ("user__email", "provider_username")
    readonly_fields = ("created_at", "updated_at")


@admin.register(Repository)
class RepositoryAdmin(admin.ModelAdmin):
    list_display = (
        "repository_identifier",
        "project",
        "provider",
        "default_branch",
        "connection_status",
        "last_synced_at",
    )
    list_filter = ("provider", "connection_status", "is_private")
    search_fields = ("repository_identifier", "repository_url", "project__name")
    readonly_fields = ("created_at", "updated_at", "last_synced_at")


@admin.register(SourceFile)
class SourceFileAdmin(admin.ModelAdmin):
    list_display = (
        "file_path",
        "repository",
        "detected_language",
        "file_size",
        "processing_status",
    )
    list_filter = ("processing_status", "detected_language")
    search_fields = ("file_path", "repository__repository_identifier")
    readonly_fields = ("created_at", "updated_at")
