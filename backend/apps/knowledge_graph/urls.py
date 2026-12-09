"""URL routing for project-scoped knowledge graph APIs."""

from django.urls import path

from apps.knowledge_graph.views import (
    ProjectGraphBuildView,
    ProjectGraphEntityListView,
    ProjectGraphEntityTraverseView,
    ProjectGraphHybridSearchView,
    ProjectGraphRelationshipListView,
)

app_name = "knowledge_graph"

urlpatterns = [
    path(
        "projects/<uuid:project_id>/build/",
        ProjectGraphBuildView.as_view(),
        name="project-graph-build",
    ),
    path(
        "projects/<uuid:project_id>/entities/",
        ProjectGraphEntityListView.as_view(),
        name="project-graph-entities",
    ),
    path(
        "projects/<uuid:project_id>/entities/<uuid:entity_id>/traverse/",
        ProjectGraphEntityTraverseView.as_view(),
        name="project-graph-traverse",
    ),
    path(
        "projects/<uuid:project_id>/relationships/",
        ProjectGraphRelationshipListView.as_view(),
        name="project-graph-relationships",
    ),
    path(
        "projects/<uuid:project_id>/search/",
        ProjectGraphHybridSearchView.as_view(),
        name="project-graph-search",
    ),
]
