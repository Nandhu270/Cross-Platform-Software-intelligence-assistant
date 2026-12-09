"""App configuration for parsing."""

from django.apps import AppConfig


class ParsingConfig(AppConfig):
    """Django application config for universal parsing results."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.parsing"
    verbose_name = "Parsing"
