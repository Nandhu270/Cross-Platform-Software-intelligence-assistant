"""URL routing for repository parsing endpoints."""

from django.urls import path

from apps.parsing.views import (
    ParsedDocumentDetailView,
    ParserRegistryListView,
    RepositoryParseView,
    RepositoryParsedDocumentsListView,
)

app_name = "parsing"

urlpatterns = [
    path("parsers/", ParserRegistryListView.as_view(), name="parser-registry-list"),
    path(
        "repositories/<uuid:repo_id>/parse/",
        RepositoryParseView.as_view(),
        name="repository-parse",
    ),
    path(
        "repositories/<uuid:repo_id>/documents/",
        RepositoryParsedDocumentsListView.as_view(),
        name="repository-parsed-documents",
    ),
    path(
        "documents/<uuid:doc_id>/",
        ParsedDocumentDetailView.as_view(),
        name="parsed-document-detail",
    ),
]
