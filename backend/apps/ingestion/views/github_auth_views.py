"""GitHub OAuth and personal access token controllers."""

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.ingestion.serializers.repository_serializers import (
    GitHubOAuthCallbackSerializer,
    GitHubTokenConnectSerializer,
)
from apps.ingestion.services.github_auth_service import (
    build_github_oauth_authorize_url,
    complete_github_oauth_callback,
    connect_github_token,
    disconnect_github_account,
    get_github_connection_status,
)


class GitHubConnectionView(APIView):
    """Handle GET and DELETE /api/ingestion/github/connection/."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(
            {"connection": get_github_connection_status(request.user)},
            status=status.HTTP_200_OK,
        )

    def delete(self, request):
        disconnect_github_account(request.user)
        return Response(
            {"detail": "GitHub account disconnected."},
            status=status.HTTP_200_OK,
        )


class GitHubTokenConnectView(APIView):
    """Handle POST /api/ingestion/github/token/."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = GitHubTokenConnectSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        connection = connect_github_token(
            user=request.user,
            access_token=serializer.validated_data["access_token"],
        )
        return Response({"connection": connection}, status=status.HTTP_200_OK)


class GitHubOAuthAuthorizeView(APIView):
    """Handle GET /api/ingestion/github/oauth/authorize/."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        authorize_url = build_github_oauth_authorize_url(request.user)
        return Response({"authorize_url": authorize_url}, status=status.HTTP_200_OK)


class GitHubOAuthCallbackView(APIView):
    """Handle POST /api/ingestion/github/oauth/callback/."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = GitHubOAuthCallbackSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        connection = complete_github_oauth_callback(
            user=request.user,
            code=data["code"],
            state=data["state"],
        )
        return Response({"connection": connection}, status=status.HTTP_200_OK)
