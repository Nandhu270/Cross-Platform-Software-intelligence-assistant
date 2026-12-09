"""Password change and password reset workflow services."""

from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from rest_framework import status

from config.exceptions import ServiceError

User = get_user_model()


def change_user_password(*, user: User, current_password: str, new_password: str) -> None:
    """Verify the user's current password and update to the new password."""
    if not user.check_password(current_password):
        raise ServiceError(
            message="Current password is incorrect.",
            code="incorrect_password",
            status_code=status.HTTP_400_BAD_REQUEST,
            details={"current_password": ["Current password is incorrect."]},
        )

    user.set_password(new_password)
    user.save(update_fields=["password", "updated_at"])


def request_password_reset(*, email: str) -> None:
    """Send a password reset link if an active user exists for the email."""
    normalized_email = User.objects.normalize_email(email).strip().lower()
    user = User.objects.filter(email=normalized_email, is_active=True).first()
    if user is None:
        return

    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    query = urlencode({"uid": uid, "token": token})
    reset_url = f"{settings.FRONTEND_BASE_URL}/reset-password?{query}"

    subject = "Reset your password — Universal Software Intelligence Assistant"
    body = (
        f"Hello {user.full_name or user.email},\n\n"
        f"Use the link below to reset your password:\n{reset_url}\n\n"
        "If you did not request a password reset, you can safely ignore this email."
    )
    send_mail(
        subject=subject,
        message=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[user.email],
        fail_silently=False,
    )


def confirm_password_reset(*, uidb64: str, token: str, new_password: str) -> None:
    """Validate reset UID and token, then set the user's new password."""
    try:
        user_id = force_str(urlsafe_base64_decode(uidb64))
        user = User.objects.get(pk=user_id, is_active=True)
    except (TypeError, ValueError, OverflowError, User.DoesNotExist) as exc:
        raise ServiceError(
            message="Password reset link is invalid or has expired.",
            code="invalid_reset_token",
            status_code=status.HTTP_400_BAD_REQUEST,
        ) from exc

    if not default_token_generator.check_token(user, token):
        raise ServiceError(
            message="Password reset link is invalid or has expired.",
            code="invalid_reset_token",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    user.set_password(new_password)
    user.save(update_fields=["password", "updated_at"])
