"""Secure per-user GitHub OAuth and authorized token management."""

from urllib.parse import urlencode

import httpx
from django.conf import settings
from django.core import signing
from rest_framework import status

from apps.ingestion.models import GitProviderAccount, RepositoryProvider
from apps.ingestion.services.token_crypto import decrypt_token, encrypt_token
from config.exceptions import ServiceError
from core.ingestion.github_client import (
    GitHubClient,
    GitHubClientError,
    GitHubUnauthorizedError,
)

OAUTH_STATE_SALT = "github-oauth-state-v1"


def get_github_connection_status(user) -> dict:
    """Return non-sensitive connection metadata for the current user."""
    account = GitProviderAccount.objects.filter(
        user=user, provider=RepositoryProvider.GITHUB
    ).first()
    oauth_configured = bool(
        settings.GITHUB_OAUTH_CLIENT_ID and settings.GITHUB_OAUTH_CLIENT_SECRET
    )
    if account is None:
        return {
            "connected": False,
            "provider": RepositoryProvider.GITHUB,
            "provider_username": "",
            "oauth_configured": oauth_configured,
        }
    return {
        "connected": True,
        "provider": RepositoryProvider.GITHUB,
        "provider_username": account.provider_username,
        "oauth_configured": oauth_configured,
        "updated_at": account.updated_at,
    }


def get_user_github_token(user) -> str | None:
    """Return the decrypted GitHub token belonging strictly to user, if connected."""
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    account = GitProviderAccount.objects.filter(
        user=user, provider=RepositoryProvider.GITHUB
    ).first()
    if account is None:
        return None
    return decrypt_token(account.encrypted_access_token)


def connect_github_token(
    *, user, access_token: str, github_client: GitHubClient | None = None
) -> dict:
    """Validate a GitHub token against GitHub /user and persist it encrypted."""
    token = (access_token or "").strip()
    if not token:
        raise ServiceError(
            message="GitHub access token is required.",
            code="token_required",
            status_code=status.HTTP_400_BAD_REQUEST,
            details={"access_token": ["GitHub access token is required."]},
        )

    client = github_client or GitHubClient(
        access_token=token,
        base_url=settings.GITHUB_API_BASE_URL,
        timeout_seconds=settings.GITHUB_REQUEST_TIMEOUT_SECONDS,
    )
    try:
        profile = client.get_authenticated_user()
    except GitHubUnauthorizedError as exc:
        raise ServiceError(
            message="GitHub rejected the provided access token.",
            code="invalid_github_token",
            status_code=status.HTTP_400_BAD_REQUEST,
            details={"access_token": ["GitHub rejected the provided access token."]},
        ) from exc
    except GitHubClientError as exc:
        raise ServiceError(
            message=str(exc),
            code="github_api_error",
            status_code=status.HTTP_502_BAD_GATEWAY,
        ) from exc

    username = str(profile.get("login", "")).strip()
    GitProviderAccount.objects.update_or_create(
        user=user,
        provider=RepositoryProvider.GITHUB,
        defaults={
            "provider_username": username,
            "encrypted_access_token": encrypt_token(token),
        },
    )
    return get_github_connection_status(user)


def disconnect_github_account(user) -> None:
    """Remove the authenticated user's stored GitHub token."""
    GitProviderAccount.objects.filter(
        user=user, provider=RepositoryProvider.GITHUB
    ).delete()


def build_github_oauth_authorize_url(user) -> str:
    """Generate a signed GitHub OAuth authorization URL when OAuth is configured."""
    if not settings.GITHUB_OAUTH_CLIENT_ID or not settings.GITHUB_OAUTH_CLIENT_SECRET:
        raise ServiceError(
            message="GitHub OAuth is not configured on this server. Connect a personal access token instead.",
            code="github_oauth_not_configured",
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
        )

    state = signing.dumps({"user_id": str(user.id)}, salt=OAUTH_STATE_SALT)
    params = {
        "client_id": settings.GITHUB_OAUTH_CLIENT_ID,
        "scope": "repo read:user",
        "state": state,
    }
    if settings.GITHUB_OAUTH_REDIRECT_URI:
        params["redirect_uri"] = settings.GITHUB_OAUTH_REDIRECT_URI
    return f"https://github.com/login/oauth/authorize?{urlencode(params)}"


def complete_github_oauth_callback(*, user, code: str, state: str) -> dict:
    """Verify signed OAuth state, exchange code for access token, and store encrypted token."""
    if not settings.GITHUB_OAUTH_CLIENT_ID or not settings.GITHUB_OAUTH_CLIENT_SECRET:
        raise ServiceError(
            message="GitHub OAuth is not configured on this server.",
            code="github_oauth_not_configured",
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
        )

    try:
        payload = signing.loads(state, salt=OAUTH_STATE_SALT, max_age=600)
    except signing.BadSignature as exc:
        raise ServiceError(
            message="Invalid or expired OAuth state.",
            code="invalid_oauth_state",
            status_code=status.HTTP_400_BAD_REQUEST,
        ) from exc

    if payload.get("user_id") != str(user.id):
        raise ServiceError(
            message="OAuth state does not match the authenticated user.",
            code="oauth_state_mismatch",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    try:
        with httpx.Client(timeout=settings.GITHUB_REQUEST_TIMEOUT_SECONDS) as client:
            resp = client.post(
                "https://github.com/login/oauth/access_token",
                headers={"Accept": "application/json"},
                data={
                    "client_id": settings.GITHUB_OAUTH_CLIENT_ID,
                    "client_secret": settings.GITHUB_OAUTH_CLIENT_SECRET,
                    "code": code,
                    **(
                        {"redirect_uri": settings.GITHUB_OAUTH_REDIRECT_URI}
                        if settings.GITHUB_OAUTH_REDIRECT_URI
                        else {}
                    ),
                },
            )
            data = resp.json()
    except httpx.RequestError as exc:
        raise ServiceError(
            message=f"GitHub OAuth token exchange failed: {exc}",
            code="github_oauth_error",
            status_code=status.HTTP_502_BAD_GATEWAY,
        ) from exc

    access_token = (data.get("access_token") or "").strip()
    if not access_token:
        raise ServiceError(
            message=data.get("error_description") or "GitHub OAuth failed to return an access token.",
            code="github_oauth_failed",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    return connect_github_token(user=user, access_token=access_token)
