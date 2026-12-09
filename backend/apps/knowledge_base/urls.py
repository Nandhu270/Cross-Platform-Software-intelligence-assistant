"""URL routing for knowledge base vector endpoints."""

from django.urls import path

from apps.knowledge_base.views import (
    KnowledgeBaseHealthView,
    ProjectChunkUpsertDeleteView,
    ProjectExternalSourceDetailView,
    ProjectExternalSourceIndexView,
    ProjectExternalSourceIngestView,
    ProjectExternalSourceListView,
    ProjectHybridSearchView,
    RepositoryChunkGenerateView,
    RepositoryChunkListView,
    RepositoryIndexStatusView,
    RepositoryIndexView,
)

app_name = "knowledge_base"

urlpatterns = [
    path("health/", KnowledgeBaseHealthView.as_view(), name="kb-health"),
    path(
        "repositories/<uuid:repo_id>/chunk/",
        RepositoryChunkGenerateView.as_view(),
        name="repository-chunk-generate",
    ),
    path(
        "repositories/<uuid:repo_id>/chunks/",
        RepositoryChunkListView.as_view(),
        name="repository-chunk-list",
    ),
    path(
        "repositories/<uuid:repo_id>/index/",
        RepositoryIndexView.as_view(),
        name="repository-index",
    ),
    path(
        "repositories/<uuid:repo_id>/index-status/",
        RepositoryIndexStatusView.as_view(),
        name="repository-index-status",
    ),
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
    path(
        "projects/<uuid:project_id>/sources/",
        ProjectExternalSourceListView.as_view(),
        name="project-external-sources",
    ),
    path(
        "projects/<uuid:project_id>/sources/ingest/",
        ProjectExternalSourceIngestView.as_view(),
        name="project-external-source-ingest",
    ),
    path(
        "projects/<uuid:project_id>/sources/<uuid:source_id>/index/",
        ProjectExternalSourceIndexView.as_view(),
        name="project-external-source-index",
    ),
    path(
        "projects/<uuid:project_id>/sources/<uuid:source_id>/",
        ProjectExternalSourceDetailView.as_view(),
        name="project-external-source-detail",
    ),
]
