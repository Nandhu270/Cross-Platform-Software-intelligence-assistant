"""Serializers for user profile retrieval and updates."""

from django.contrib.auth import get_user_model
from rest_framework import serializers

User = get_user_model()


class UserProfileSerializer(serializers.ModelSerializer):
    """Read-only serializer representing the authenticated user's profile."""

    class Meta:
        model = User
        fields = (
            "id",
            "email",
            "full_name",
            "job_title",
            "bio",
            "is_active",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields


class UserProfileUpdateSerializer(serializers.Serializer):
    """Validate editable profile fields for PATCH /api/auth/me/."""

    full_name = serializers.CharField(min_length=2, max_length=150, required=False)
    job_title = serializers.CharField(max_length=100, allow_blank=True, required=False)
    bio = serializers.CharField(max_length=2000, allow_blank=True, required=False)
