"""Authentication, registration, JWT issuance, rotation, and logout services."""

from dataclasses import dataclass

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.utils import timezone
from rest_framework import status
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.models import User
from apps.operations.models import AuditOutcome
from apps.operations.services.audit_service import record_audit_event
from config.exceptions import ServiceError

User = get_user_model()


@dataclass(frozen=True)
class AuthTokens:
    """Container for an authenticated user and newly issued JWT pair."""

    user: User
    access_token: str
    refresh_token: str
    session_expires_at: int | None = None


def issue_tokens_for_user(user: User) -> AuthTokens:
    """Generate a fresh access/refresh token pair with an absolute 7-day session deadline."""
    refresh = RefreshToken.for_user(user)
    lifetime_seconds = int(settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"].total_seconds())
    session_expires_at = int(timezone.now().timestamp()) + max(1, lifetime_seconds)
    refresh["session_expires_at"] = session_expires_at
    return AuthTokens(
        user=user,
        access_token=str(refresh.access_token),
        refresh_token=str(refresh),
        session_expires_at=session_expires_at,
    )


def register_user(*, email: str, password: str, full_name: str, job_title: str = "") -> AuthTokens:
    """Create a new user account and issue initial JWT tokens."""
    normalized_email = User.objects.normalize_email(email).strip().lower()
    if User.objects.filter(email=normalized_email).exists():
        raise ServiceError(
            message="An account with this email already exists.",
            code="email_already_exists",
            status_code=status.HTTP_400_BAD_REQUEST,
            details={"email": ["An account with this email already exists."]},
        )

    user = User.objects.create_user(
        email=normalized_email,
        password=password,
        full_name=full_name.strip(),
        job_title=job_title.strip(),
    )
    record_audit_event(
        action="auth.register",
        outcome=AuditOutcome.SUCCESS,
        actor=user,
        resource_type="user",
        resource_id=str(user.id),
    )
    return issue_tokens_for_user(user)


def authenticate_user(*, email: str, password: str, request=None) -> AuthTokens:
    """Verify credentials, enforce active status, and issue JWT tokens."""
    normalized_email = User.objects.normalize_email(email).strip().lower()
    user = authenticate(request=request, username=normalized_email, password=password)
    if user is None:
        record_audit_event(
            action="auth.login_failed",
            outcome=AuditOutcome.DENIED,
            actor_email=normalized_email,
            request=request,
            details={"reason": "invalid_credentials"},
        )
        raise ServiceError(
            message="Invalid email or password.",
            code="invalid_credentials",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    if not user.is_active:
        record_audit_event(
            action="auth.login_failed",
            outcome=AuditOutcome.DENIED,
            actor_email=normalized_email,
            request=request,
            details={"reason": "account_inactive"},
        )
        raise ServiceError(
            message="This account is inactive.",
            code="account_inactive",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    user.last_login = timezone.now()
    user.save(update_fields=["last_login"])
    record_audit_event(
        action="auth.login",
        outcome=AuditOutcome.SUCCESS,
        actor=user,
        request=request,
        resource_type="user",
        resource_id=str(user.id),
    )
    return issue_tokens_for_user(user)


def rotate_refresh_token(raw_refresh_token: str | None) -> AuthTokens:
    """Validate, rotate, and blacklist an existing refresh token while enforcing max session lifetime."""
    if not raw_refresh_token:
        raise ServiceError(
            message="Refresh token is missing.",
            code="refresh_token_missing",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    now_ts = int(timezone.now().timestamp())
    try:
        incoming = RefreshToken(raw_refresh_token)
    except TokenError as exc:
        raise ServiceError(
            message="Refresh token is invalid or expired.",
            code="invalid_refresh_token",
            status_code=status.HTTP_401_UNAUTHORIZED,
        ) from exc

    session_expires_at = incoming.get("session_expires_at")
    if session_expires_at is not None and now_ts >= int(session_expires_at):
        try:
            incoming.blacklist()
        except Exception:
            pass
        raise ServiceError(
            message="Session expired after maximum lifetime. Please sign in again.",
            code="session_expired",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    serializer = TokenRefreshSerializer(data={"refresh": raw_refresh_token})
    try:
        serializer.is_valid(raise_exception=True)
    except TokenError as exc:
        raise ServiceError(
            message="Refresh token is invalid or expired.",
            code="invalid_refresh_token",
            status_code=status.HTTP_401_UNAUTHORIZED,
        ) from exc
    except Exception as exc:
        raise ServiceError(
            message="Refresh token is invalid or expired.",
            code="invalid_refresh_token",
            status_code=status.HTTP_401_UNAUTHORIZED,
        ) from exc

    validated = serializer.validated_data
    new_refresh = validated.get("refresh") or raw_refresh_token
    new_access = validated["access"]

    token_obj = RefreshToken(new_refresh)
    preserved_exp = token_obj.get("session_expires_at") or session_expires_at
    user_id = token_obj.get(settings.SIMPLE_JWT["USER_ID_CLAIM"])
    try:
        user = User.objects.get(pk=user_id, is_active=True)
    except User.DoesNotExist as exc:
        raise ServiceError(
            message="User associated with token no longer exists or is inactive.",
            code="user_not_found",
            status_code=status.HTTP_401_UNAUTHORIZED,
        ) from exc

    return AuthTokens(
        user=user,
        access_token=new_access,
        refresh_token=new_refresh,
        session_expires_at=int(preserved_exp) if preserved_exp is not None else None,
    )


def logout_user(raw_refresh_token: str | None) -> None:
    """Blacklist the provided refresh token to revoke the session."""
    if not raw_refresh_token:
        raise ServiceError(
            message="Refresh token is missing.",
            code="refresh_token_missing",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    try:
        token = RefreshToken(raw_refresh_token)
        token.blacklist()
    except TokenError as exc:
        raise ServiceError(
            message="Refresh token is invalid, expired, or already revoked.",
            code="invalid_refresh_token",
            status_code=status.HTTP_400_BAD_REQUEST,
        ) from exc
