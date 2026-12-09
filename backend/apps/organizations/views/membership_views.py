"""Organization membership list, add, role update, and removal controllers."""

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.organizations.serializers.membership_serializers import (
    MembershipCreateSerializer,
    MembershipSerializer,
    MembershipUpdateSerializer,
)
from apps.organizations.services.membership_service import (
    add_member_by_email,
    list_memberships,
    remove_membership,
    update_membership_role,
)


class MembershipListCreateView(APIView):
    """Handle GET and POST /api/organizations/<org_id>/members/."""

    permission_classes = [IsAuthenticated]

    def get(self, request, org_id):
        memberships = list_memberships(user=request.user, organization_id=org_id)
        return Response(
            {"memberships": MembershipSerializer(memberships, many=True).data},
            status=status.HTTP_200_OK,
        )

    def post(self, request, org_id):
        serializer = MembershipCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        membership = add_member_by_email(
            actor=request.user,
            organization_id=org_id,
            email=data["email"],
            role=data["role"],
        )
        return Response(
            {"membership": MembershipSerializer(membership).data},
            status=status.HTTP_201_CREATED,
        )


class MembershipDetailView(APIView):
    """Handle PATCH and DELETE /api/organizations/<org_id>/members/<membership_id>/."""

    permission_classes = [IsAuthenticated]

    def patch(self, request, org_id, membership_id):
        serializer = MembershipUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        membership = update_membership_role(
            actor=request.user,
            organization_id=org_id,
            membership_id=membership_id,
            new_role=serializer.validated_data["role"],
        )
        return Response(
            {"membership": MembershipSerializer(membership).data},
            status=status.HTTP_200_OK,
        )

    def delete(self, request, org_id, membership_id):
        remove_membership(
            actor=request.user,
            organization_id=org_id,
            membership_id=membership_id,
        )
        return Response(
            {"detail": "Member removed from organization."},
            status=status.HTTP_200_OK,
        )
