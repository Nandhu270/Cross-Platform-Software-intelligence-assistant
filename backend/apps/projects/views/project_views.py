"""Project list, create, retrieve, update, and archive controllers."""

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.projects.serializers.project_serializers import (
    ProjectCreateSerializer,
    ProjectSerializer,
    ProjectUpdateSerializer,
)
from apps.projects.services.project_service import (
    archive_project,
    create_project,
    get_project_for_user,
    list_organization_projects,
    unarchive_project,
    update_project,
)


class OrganizationProjectListCreateView(APIView):
    """Handle GET and POST /api/organizations/<org_id>/projects/."""

    permission_classes = [IsAuthenticated]

    def get(self, request, org_id):
        archived_param = str(
            request.query_params.get("archived", "")
        ).strip().lower()
        include_archived = str(
            request.query_params.get("include_archived", "")
        ).strip().lower() in {"1", "true", "yes"}
        archived_only = archived_param in {"1", "true", "yes", "only"}
        projects = list_organization_projects(
            user=request.user,
            organization_id=org_id,
            archived_only=archived_only,
            include_archived=include_archived,
        )
        return Response(
            {"projects": ProjectSerializer(projects, many=True).data},
            status=status.HTTP_200_OK,
        )

    def post(self, request, org_id):
        serializer = ProjectCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        project = create_project(
            user=request.user,
            organization_id=org_id,
            name=data["name"],
            description=data.get("description", ""),
        )
        return Response(
            {"project": ProjectSerializer(project).data},
            status=status.HTTP_201_CREATED,
        )


class ProjectDetailView(APIView):
    """Handle GET, PATCH, DELETE for nested or direct project endpoints."""

    permission_classes = [IsAuthenticated]

    def get(self, request, project_id, org_id=None):
        project = get_project_for_user(
            user=request.user,
            project_id=project_id,
            organization_id=org_id,
        )
        return Response(
            {"project": ProjectSerializer(project).data},
            status=status.HTTP_200_OK,
        )

    def patch(self, request, project_id, org_id=None):
        serializer = ProjectUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        project = update_project(
            user=request.user,
            project_id=project_id,
            data=serializer.validated_data,
            organization_id=org_id,
        )
        return Response(
            {"project": ProjectSerializer(project).data},
            status=status.HTTP_200_OK,
        )

    def delete(self, request, project_id, org_id=None):
        archive_project(
            user=request.user,
            project_id=project_id,
            organization_id=org_id,
        )
        return Response(
            {"detail": "Project archived successfully."},
            status=status.HTTP_200_OK,
        )


class ProjectUnarchiveView(APIView):
    """Handle POST /api/projects/<project_id>/unarchive/ and nested org route."""

    permission_classes = [IsAuthenticated]

    def post(self, request, project_id, org_id=None):
        project = unarchive_project(
            user=request.user,
            project_id=project_id,
            organization_id=org_id,
        )
        return Response(
            {"project": ProjectSerializer(project).data},
            status=status.HTTP_200_OK,
        )
