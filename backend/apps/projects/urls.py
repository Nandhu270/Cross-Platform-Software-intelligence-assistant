"""URL routing for project endpoints."""

from django.urls import path

from apps.ingestion.views.repository_views import ProjectRepositoryListCreateView
from apps.projects.views.project_views import ProjectDetailView, ProjectUnarchiveView

app_name = "projects"

urlpatterns = [
    path("<uuid:project_id>/", ProjectDetailView.as_view(), name="project-detail"),
    path(
        "<uuid:project_id>/unarchive/",
        ProjectUnarchiveView.as_view(),
        name="project-unarchive",
    ),
    path(
        "<uuid:project_id>/repositories/",
        ProjectRepositoryListCreateView.as_view(),
        name="project-repository-list-create",
    ),
]
