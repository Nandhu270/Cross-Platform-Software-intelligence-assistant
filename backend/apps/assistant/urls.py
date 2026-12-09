"""URL routing for project-scoped AI assistant endpoints."""

from django.urls import path

from apps.assistant.views import (
    AssistantHealthView,
    ProjectChatView,
    ProjectConversationDetailView,
    ProjectConversationListView,
)

app_name = "assistant"

urlpatterns = [
    path("health/", AssistantHealthView.as_view(), name="assistant-health"),
    path(
        "projects/<uuid:project_id>/chat/",
        ProjectChatView.as_view(),
        name="project-chat",
    ),
    path(
        "projects/<uuid:project_id>/conversations/",
        ProjectConversationListView.as_view(),
        name="project-conversation-list",
    ),
    path(
        "projects/<uuid:project_id>/conversations/<uuid:conversation_id>/",
        ProjectConversationDetailView.as_view(),
        name="project-conversation-detail",
    ),
]
