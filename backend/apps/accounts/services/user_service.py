"""User profile retrieval and update services."""

from django.contrib.auth import get_user_model

User = get_user_model()

UPDATABLE_PROFILE_FIELDS = ("full_name", "job_title", "bio")


def get_user_profile(user: User) -> User:
    """Return the fresh User record for the authenticated user."""
    return User.objects.get(pk=user.pk)


def update_user_profile(user: User, validated_data: dict) -> User:
    """Update allowed profile fields on the authenticated user."""
    updated_fields: list[str] = []
    for field in UPDATABLE_PROFILE_FIELDS:
        if field in validated_data:
            value = validated_data[field]
            setattr(user, field, value.strip() if isinstance(value, str) else value)
            updated_fields.append(field)

    if updated_fields:
        updated_fields.append("updated_at")
        user.save(update_fields=updated_fields)

    return user
