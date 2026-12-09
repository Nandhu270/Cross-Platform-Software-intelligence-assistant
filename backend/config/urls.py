"""URL configuration for config project."""

from django.contrib import admin
from django.urls import include, path
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response


@api_view(["GET"])
@permission_classes([AllowAny])
def health_check(request):
    """Health endpoint to verify Django + DRF routing."""
    return Response({"status": "ok", "service": "universal-software-assistant"})


urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/health/", health_check, name="health-check"),
    path("api/auth/", include("apps.accounts.urls")),
    path("api/organizations/", include("apps.organizations.urls")),
    path("api/projects/", include("apps.projects.urls")),
    path("api/parsing/", include("apps.parsing.urls")),
    path("api/knowledge-base/", include("apps.knowledge_base.urls")),
    path("api/graph/", include("apps.knowledge_graph.urls")),
    path("api/assistant/", include("apps.assistant.urls")),
    path("api/ops/", include("apps.operations.urls")),
    path("api/", include("apps.ingestion.urls")),
]
