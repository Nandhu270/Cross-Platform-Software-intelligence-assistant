"""App configuration for ingestion."""

from django.apps import AppConfig


class IngestionConfig(AppConfig):
    """Django application config for repository integration and source ingestion."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.ingestion"
    verbose_name = "Ingestion"
