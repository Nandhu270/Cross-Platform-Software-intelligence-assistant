"""URL routing for ingestion provider auth and repository management."""

from django.urls import path

from apps.ingestion.views.github_auth_views import (
    GitHubConnectionView,
    GitHubOAuthAuthorizeView,
    GitHubOAuthCallbackView,
    GitHubTokenConnectView,
)
from apps.ingestion.views.jira_views import (
    JiraConnectionDetailView,
    JiraConnectionListCreateView,
)
from apps.ingestion.views.repository_views import (
    RepositoryDetailView,
    RepositoryFilesListView,
    RepositorySyncView,
    SourceFileContentView,
)

app_name = "ingestion"

urlpatterns = [
    path(
        "ingestion/jira/connections/",
        JiraConnectionListCreateView.as_view(),
        name="jira-connection-list-create",
    ),
    path(
        "ingestion/jira/connections/<uuid:connection_id>/",
        JiraConnectionDetailView.as_view(),
        name="jira-connection-detail",
    ),
    path(
        "ingestion/github/connection/",
        GitHubConnectionView.as_view(),
        name="github-connection",
    ),
    path(
        "ingestion/github/token/",
        GitHubTokenConnectView.as_view(),
        name="github-token-connect",
    ),
    path(
        "ingestion/github/oauth/authorize/",
        GitHubOAuthAuthorizeView.as_view(),
        name="github-oauth-authorize",
    ),
    path(
        "ingestion/github/oauth/callback/",
        GitHubOAuthCallbackView.as_view(),
        name="github-oauth-callback",
    ),
    path(
        "repositories/<uuid:repo_id>/",
        RepositoryDetailView.as_view(),
        name="repository-detail",
    ),
    path(
        "repositories/<uuid:repo_id>/sync/",
        RepositorySyncView.as_view(),
        name="repository-sync",
    ),
    path(
        "repositories/<uuid:repo_id>/files/",
        RepositoryFilesListView.as_view(),
        name="repository-files",
    ),
    path(
        "repositories/<uuid:repo_id>/files/<uuid:file_id>/content/",
        SourceFileContentView.as_view(),
        name="source-file-content",
    ),
]
