"""Django application configuration for grounded AI assistant and RAG."""

from django.apps import AppConfig


class AssistantConfig(AppConfig):
    """AppConfig for project-scoped AI conversations and RAG services."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.assistant"
