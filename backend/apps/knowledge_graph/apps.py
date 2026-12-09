"""Django application configuration for the universal software knowledge graph."""

from django.apps import AppConfig


class KnowledgeGraphConfig(AppConfig):
    """AppConfig for project-scoped software entities and cross-source relationships."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.knowledge_graph"
