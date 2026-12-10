"""Repository connection, synchronization, and ingested source file controllers."""

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.ingestion.serializers.repository_serializers import (
    RepositoryConnectSerializer,
    RepositorySerializer,
    SourceFileSerializer,
)
from apps.ingestion.services.ingestion_service import (
    connect_and_ingest_repository,
    delete_repository,
    get_repository_for_user,
    get_source_file_content,
    list_project_repositories,
    list_repository_files,
    start_background_connect_repository,
    start_background_sync_repository,
    sync_repository,
)


def _is_background_requested(request) -> bool:
    raw = request.data.get("background") if hasattr(request, "data") and isinstance(request.data, dict) else None
    if raw is None:
        raw = request.query_params.get("background")
    if isinstance(raw, bool):
        return raw
    return str(raw or "").strip().lower() in {"1", "true", "yes"}


class ProjectRepositoryListCreateView(APIView):
    """Handle GET and POST /api/projects/<project_id>/repositories/."""

    permission_classes = [IsAuthenticated]

    def get(self, request, project_id):
        repositories = list_project_repositories(
            user=request.user, project_id=project_id
        )
        return Response(
            {"repositories": RepositorySerializer(repositories, many=True).data},
            status=status.HTTP_200_OK,
        )

    def post(self, request, project_id):
        serializer = RepositoryConnectSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        if _is_background_requested(request):
            repository = start_background_connect_repository(
                user=request.user,
                project_id=project_id,
                repository_url=serializer.validated_data["repository_url"],
            )
            return Response(
                {
                    "repository": RepositorySerializer(repository).data,
                    "background": True,
                },
                status=status.HTTP_202_ACCEPTED,
            )

        repository = connect_and_ingest_repository(
            user=request.user,
            project_id=project_id,
            repository_url=serializer.validated_data["repository_url"],
        )
        return Response(
            {"repository": RepositorySerializer(repository).data},
            status=status.HTTP_201_CREATED,
        )


class RepositoryDetailView(APIView):
    """Handle GET and DELETE /api/repositories/<repo_id>/."""

    permission_classes = [IsAuthenticated]

    def get(self, request, repo_id):
        repository = get_repository_for_user(
            user=request.user, repository_id=repo_id
        )
        return Response(
            {"repository": RepositorySerializer(repository).data},
            status=status.HTTP_200_OK,
        )

    def delete(self, request, repo_id):
        delete_repository(user=request.user, repository_id=repo_id)
        return Response(
            {"detail": "Repository disconnected and stored files removed."},
            status=status.HTTP_200_OK,
        )


class RepositorySyncView(APIView):
    """Handle POST /api/repositories/<repo_id>/sync/."""

    permission_classes = [IsAuthenticated]

    def post(self, request, repo_id):
        if _is_background_requested(request):
            repository = start_background_sync_repository(
                user=request.user, repository_id=repo_id
            )
            return Response(
                {
                    "repository": RepositorySerializer(repository).data,
                    "background": True,
                },
                status=status.HTTP_202_ACCEPTED,
            )

        repository = sync_repository(user=request.user, repository_id=repo_id)
        return Response(
            {"repository": RepositorySerializer(repository).data},
            status=status.HTTP_200_OK,
        )


class RepositoryFilesListView(APIView):
    """Handle GET /api/repositories/<repo_id>/files/."""

    permission_classes = [IsAuthenticated]

    def get(self, request, repo_id):
        files = list_repository_files(
            user=request.user,
            repository_id=repo_id,
            status_filter=request.query_params.get("status"),
            language_filter=request.query_params.get("language"),
            search=request.query_params.get("q"),
        )
        return Response(
            {"files": SourceFileSerializer(files, many=True).data},
            status=status.HTTP_200_OK,
        )


class SourceFileContentView(APIView):
    """Handle GET /api/repositories/<repo_id>/files/<file_id>/content/."""

    permission_classes = [IsAuthenticated]

    def get(self, request, repo_id, file_id):
        source_file, content = get_source_file_content(
            user=request.user,
            repository_id=repo_id,
            file_id=file_id,
        )
        return Response(
            {
                "file": SourceFileSerializer(source_file).data,
                "content": content,
            },
            status=status.HTTP_200_OK,
        )
