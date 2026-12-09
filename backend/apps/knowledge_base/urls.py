"""URL routing for knowledge base vector endpoints."""

from django.urls import path

from apps.knowledge_base.views import (
    KnowledgeBaseHealthView,
    ProjectChunkUpsertDeleteView,
    ProjectHybridSearchView,
)

app_name = "knowledge_base"

urlpatterns = [
    path("health/", KnowledgeBaseHealthView.as_view(), name="kb-health"),
    path(
        "projects/<uuid:project_id>/chunks/",
        ProjectChunkUpsertDeleteView.as_view(),
        name="project-chunks",
    ),
    path(
        "projects/<uuid:project_id>/search/",
        ProjectHybridSearchView.as_view(),
        name="project-search",
    ),
]
