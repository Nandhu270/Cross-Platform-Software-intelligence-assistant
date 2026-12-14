"""Organization list, create, retrieve, update, and archive controllers."""

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.organizations.serializers.organization_serializers import (
    OrganizationCreateSerializer,
    OrganizationSerializer,
    OrganizationUpdateSerializer,
)
from apps.organizations.services.organization_service import (
    archive_organization,
    create_organization,
    get_organization_for_user,
    list_user_organizations,
    unarchive_organization,
    update_organization,
)


class OrganizationListCreateView(APIView):
    """Handle GET and POST /api/organizations/."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        archived_param = str(
            request.query_params.get("archived", "")
        ).strip().lower()
        include_archived = str(
            request.query_params.get("include_archived", "")
        ).strip().lower() in {"1", "true", "yes"}
        archived_only = archived_param in {"1", "true", "yes", "only"}
        organizations = list_user_organizations(
            request.user,
            archived_only=archived_only,
            include_archived=include_archived,
        )
        return Response(
            {"organizations": OrganizationSerializer(organizations, many=True).data},
            status=status.HTTP_200_OK,
        )

    def post(self, request):
        serializer = OrganizationCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        organization = create_organization(
            user=request.user,
            name=data["name"],
            slug=data.get("slug"),
        )
        return Response(
            {"organization": OrganizationSerializer(organization).data},
            status=status.HTTP_201_CREATED,
        )


class OrganizationDetailView(APIView):
    """Handle GET, PATCH, and DELETE (archive) /api/organizations/<org_id>/."""

    permission_classes = [IsAuthenticated]

    def get(self, request, org_id):
        organization = get_organization_for_user(
            user=request.user, organization_id=org_id
        )
        return Response(
            {"organization": OrganizationSerializer(organization).data},
            status=status.HTTP_200_OK,
        )

    def patch(self, request, org_id):
        serializer = OrganizationUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        organization = update_organization(
            user=request.user,
            organization_id=org_id,
            data=serializer.validated_data,
        )
        return Response(
            {"organization": OrganizationSerializer(organization).data},
            status=status.HTTP_200_OK,
        )

    def delete(self, request, org_id):
        archive_organization(user=request.user, organization_id=org_id)
        return Response(
            {"detail": "Organization archived successfully."},
            status=status.HTTP_200_OK,
        )


class OrganizationUnarchiveView(APIView):
    """Handle POST /api/organizations/<org_id>/unarchive/."""

    permission_classes = [IsAuthenticated]

    def post(self, request, org_id):
        organization = unarchive_organization(
            user=request.user, organization_id=org_id
        )
        return Response(
            {"organization": OrganizationSerializer(organization).data},
            status=status.HTTP_200_OK,
        )
