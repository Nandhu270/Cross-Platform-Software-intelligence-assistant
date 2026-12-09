"""App configuration for projects."""

from django.apps import AppConfig


class ProjectsConfig(AppConfig):
    """Django application config for organization-scoped projects."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.projects"
    verbose_name = "Projects"
