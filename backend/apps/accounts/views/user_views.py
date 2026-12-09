"""User profile API controller."""

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.serializers.user_serializers import (
    UserProfileSerializer,
    UserProfileUpdateSerializer,
)
from apps.accounts.services.user_service import get_user_profile, update_user_profile


class MeView(APIView):
    """Handle GET and PATCH /api/auth/me/ for the authenticated user."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = get_user_profile(request.user)
        return Response(
            {"user": UserProfileSerializer(user).data},
            status=status.HTTP_200_OK,
        )

    def patch(self, request):
        serializer = UserProfileUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        user = update_user_profile(request.user, serializer.validated_data)
        return Response(
            {"user": UserProfileSerializer(user).data},
            status=status.HTTP_200_OK,
        )
