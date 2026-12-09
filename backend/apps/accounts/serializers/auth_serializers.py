"""Input validation serializers for authentication and password workflows."""

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers

User = get_user_model()


class RegisterSerializer(serializers.Serializer):
    """Validate user registration payload."""

    email = serializers.EmailField(max_length=255)
    full_name = serializers.CharField(min_length=2, max_length=150)
    job_title = serializers.CharField(
        max_length=100, required=False, allow_blank=True, default=""
    )
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    password_confirm = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        if attrs["password"] != attrs["password_confirm"]:
            raise serializers.ValidationError(
                {"password_confirm": ["Passwords do not match."]}
            )

        candidate_user = User(
            email=attrs["email"].strip().lower(),
            full_name=attrs["full_name"].strip(),
        )
        validate_password(attrs["password"], user=candidate_user)
        return attrs


class LoginSerializer(serializers.Serializer):
    """Validate email/password login credentials."""

    email = serializers.EmailField(max_length=255)
    password = serializers.CharField(write_only=True, trim_whitespace=False)


class ChangePasswordSerializer(serializers.Serializer):
    """Validate authenticated password change payload."""

    current_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_password_confirm = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        if attrs["new_password"] != attrs["new_password_confirm"]:
            raise serializers.ValidationError(
                {"new_password_confirm": ["New passwords do not match."]}
            )
        validate_password(attrs["new_password"], user=self.context.get("user"))
        return attrs


class ForgotPasswordSerializer(serializers.Serializer):
    """Validate forgot-password request payload."""

    email = serializers.EmailField(max_length=255)


class ResetPasswordSerializer(serializers.Serializer):
    """Validate password reset confirmation payload."""

    uid = serializers.CharField()
    token = serializers.CharField()
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_password_confirm = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        if attrs["new_password"] != attrs["new_password_confirm"]:
            raise serializers.ValidationError(
                {"new_password_confirm": ["New passwords do not match."]}
            )
        validate_password(attrs["new_password"])
        return attrs
