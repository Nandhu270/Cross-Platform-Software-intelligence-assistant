"""REST API views for Jira credential management and project Jira link synchronization."""

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.ingestion.serializers.jira_serializers import (
    JiraConnectionCreateSerializer,
    JiraSyncSourceSerializer,
)
from apps.ingestion.services.jira_auth_service import (
    delete_user_jira_connection,
    list_user_jira_connections,
    save_jira_connection,
)
from apps.ingestion.services.jira_service import (
    delete_jira_source,
    list_project_jira_sources,
    resync_jira_source,
    sync_jira_source,
)


class JiraConnectionListCreateView(APIView):
    """Handle GET/POST /api/ingestion/jira/connections/."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(
            {"connections": list_user_jira_connections(request.user)},
            status=status.HTTP_200_OK,
        )

    def post(self, request):
        serializer = JiraConnectionCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        connection = save_jira_connection(
            user=request.user,
            base_url=data["base_url"],
            email=data.get("email", ""),
            api_token=data.get("api_token", ""),
            auth_type=data.get("auth_type", "auto"),
            verify=data.get("verify", True),
        )
        return Response({"connection": connection}, status=status.HTTP_201_CREATED)


class JiraConnectionDetailView(APIView):
    """Handle DELETE /api/ingestion/jira/connections/<uuid:connection_id>/."""

    permission_classes = [IsAuthenticated]

    def delete(self, request, connection_id):
        delete_user_jira_connection(user=request.user, connection_id=connection_id)
        return Response(
            {"detail": "Jira credentials removed."},
            status=status.HTTP_200_OK,
        )


class ProjectJiraSourceListCreateView(APIView):
    """Handle GET/POST /api/projects/<uuid:project_id>/jira/sources/."""

    permission_classes = [IsAuthenticated]

    def get(self, request, project_id):
        payload = list_project_jira_sources(user=request.user, project_id=project_id)
        return Response(payload, status=status.HTTP_200_OK)

    def post(self, request, project_id):
        serializer = JiraSyncSourceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        result = sync_jira_source(
            user=request.user,
            project_id=project_id,
            jira_url=data["jira_url"],
            email=data.get("email", ""),
            api_token=data.get("api_token", ""),
            auth_type=data.get("auth_type", ""),
            save_credentials=data.get("save_credentials", True),
            max_issues=data.get("max_issues"),
        )
        return Response(result, status=status.HTTP_201_CREATED)


class ProjectJiraSourceDetailView(APIView):
    """Handle DELETE /api/projects/<uuid:project_id>/jira/sources/<uuid:source_id>/."""

    permission_classes = [IsAuthenticated]

    def delete(self, request, project_id, source_id):
        summary = delete_jira_source(
            user=request.user,
            project_id=project_id,
            source_id=source_id,
        )
        return Response(summary, status=status.HTTP_200_OK)


class ProjectJiraSourceSyncView(APIView):
    """Handle POST /api/projects/<uuid:project_id>/jira/sources/<uuid:source_id>/sync/."""

    permission_classes = [IsAuthenticated]

    def post(self, request, project_id, source_id):
        result = resync_jira_source(
            user=request.user,
            project_id=project_id,
            source_id=source_id,
        )
        return Response(result, status=status.HTTP_200_OK)
