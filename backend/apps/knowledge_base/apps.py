"""App configuration for knowledge_base."""

from django.apps import AppConfig


class KnowledgeBaseConfig(AppConfig):
    """Django application config for embeddings and Qdrant hybrid search."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.knowledge_base"
    verbose_name = "Knowledge Base"
