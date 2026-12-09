"""Django application configuration for audit logging, pipeline tracking, and monitoring."""

from django.apps import AppConfig


class OperationsConfig(AppConfig):
    """AppConfig for operational observability, pipeline runs, and security audit trails."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.operations"
