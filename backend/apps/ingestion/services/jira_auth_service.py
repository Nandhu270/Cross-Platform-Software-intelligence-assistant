"""Secure per-user encrypted Jira credential management and resolution."""

from __future__ import annotations

from urllib.parse import urlparse

from django.conf import settings
from rest_framework import status

from apps.ingestion.models import JiraConnection
from apps.ingestion.services.token_crypto import decrypt_token, encrypt_token
from config.exceptions import ServiceError
from core.ingestion.jira_client import (
    JiraClient,
    JiraClientError,
    JiraForbiddenError,
    JiraUnauthorizedError,
)
from core.ingestion.jira_url import InvalidJiraUrlError, normalize_jira_base_url


def serialize_jira_connection(conn: JiraConnection) -> dict:
    """Serialize non-sensitive Jira connection metadata (never returning secrets)."""
    return {
        "id": str(conn.id),
        "base_url": conn.base_url,
        "auth_type": conn.auth_type,
        "user_email": conn.user_email,
        "display_name": conn.display_name,
        "has_token": bool(conn.encrypted_api_token),
        "updated_at": conn.updated_at.isoformat() if conn.updated_at else "",
    }


def list_user_jira_connections(user) -> list[dict]:
    """Return all Jira connections configured by this user (without secret tokens)."""
    conns = JiraConnection.objects.filter(user=user).order_by("-updated_at")
    return [serialize_jira_connection(c) for c in conns]


def save_jira_connection(
    *,
    user,
    base_url: str,
    email: str = "",
    api_token: str = "",
    auth_type: str = "auto",
    verify: bool = True,
    jira_client: JiraClient | None = None,
) -> dict:
    """Validate Jira credentials against REST /myself or /serverInfo and store encrypted."""
    try:
        normalized_base = normalize_jira_base_url(base_url)
    except InvalidJiraUrlError as exc:
        raise ServiceError(
            message=str(exc),
            code="invalid_jira_url",
            status_code=status.HTTP_400_BAD_REQUEST,
            details={"base_url": [str(exc)]},
        ) from exc

    clean_email = (email or "").strip()
    clean_token = (api_token or "").strip()
    clean_auth = (auth_type or "auto").strip().lower()
    if clean_auth not in {
        JiraConnection.AuthType.AUTO,
        JiraConnection.AuthType.BASIC,
        JiraConnection.AuthType.BEARER,
        JiraConnection.AuthType.NONE,
    }:
        clean_auth = JiraConnection.AuthType.AUTO

    # Allow updating email/auth_type without clearing existing token if api_token left blank
    existing = JiraConnection.objects.filter(user=user, base_url=normalized_base).first()
    effective_token = clean_token or (
        decrypt_token(existing.encrypted_api_token)
        if existing and existing.encrypted_api_token
        else ""
    )

    if clean_auth == JiraConnection.AuthType.BASIC and (not clean_email or not effective_token):
        raise ServiceError(
            message="Jira Cloud Basic authentication requires both email and API token.",
            code="jira_credentials_incomplete",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    if clean_auth == JiraConnection.AuthType.BEARER and not effective_token:
        raise ServiceError(
            message="Jira Bearer PAT authentication requires an API/personal access token.",
            code="jira_credentials_incomplete",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    display_name = existing.display_name if existing else ""
    if verify:
        client = jira_client or JiraClient(
            base_url=normalized_base,
            email=clean_email,
            api_token=effective_token,
            auth_type=clean_auth,
            timeout_seconds=getattr(settings, "JIRA_REQUEST_TIMEOUT_SECONDS", 20),
        )
        try:
            info = client.validate_connection()
            display_name = str(
                info.get("display_name") or info.get("server_title") or display_name or ""
            ).strip()
            if not clean_email and info.get("email"):
                clean_email = str(info["email"]).strip()
        except (JiraUnauthorizedError, JiraForbiddenError) as exc:
            raise ServiceError(
                message=str(exc),
                code="invalid_jira_credentials",
                status_code=status.HTTP_400_BAD_REQUEST,
                details={"api_token": [str(exc)]},
            ) from exc
        except JiraClientError as exc:
            raise ServiceError(
                message=str(exc),
                code="jira_api_error",
                status_code=status.HTTP_502_BAD_GATEWAY,
            ) from exc
        finally:
            if jira_client is None:
                client.close()

    conn, _ = JiraConnection.objects.update_or_create(
        user=user,
        base_url=normalized_base,
        defaults={
            "auth_type": clean_auth,
            "user_email": clean_email,
            "display_name": display_name,
            "encrypted_api_token": encrypt_token(effective_token) if effective_token else "",
        },
    )
    return serialize_jira_connection(conn)


def delete_user_jira_connection(*, user, connection_id) -> None:
    """Remove a saved user Jira credential."""
    deleted, _ = JiraConnection.objects.filter(id=connection_id, user=user).delete()
    if deleted == 0:
        raise ServiceError(
            message="Jira connection not found.",
            code="jira_connection_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        )


def resolve_jira_credentials(
    *,
    user=None,
    base_url: str = "",
) -> dict[str, str]:
    """Resolve effective Jira base_url/email/token/auth_type from user DB first, then backend .env."""
    clean_base = (base_url or "").strip().rstrip("/")
    target_host = urlparse(clean_base).netloc.lower() if clean_base else ""

    if user is not None and getattr(user, "is_authenticated", False):
        conns = list(JiraConnection.objects.filter(user=user).order_by("-updated_at"))
        matched: JiraConnection | None = None
        if clean_base:
            for c in conns:
                if c.base_url.rstrip("/").lower() == clean_base.lower():
                    matched = c
                    break
            if matched is None and target_host:
                for c in conns:
                    if urlparse(c.base_url).netloc.lower() == target_host:
                        matched = c
                        break
        elif conns:
            matched = conns[0]

        if matched is not None:
            return {
                "base_url": clean_base or matched.base_url,
                "email": matched.user_email,
                "api_token": decrypt_token(matched.encrypted_api_token)
                if matched.encrypted_api_token
                else "",
                "auth_type": matched.auth_type or "auto",
            }

    env_base = getattr(settings, "JIRA_BASE_URL", "").strip().rstrip("/")
    env_email = getattr(settings, "JIRA_USER_EMAIL", "").strip()
    env_token = getattr(settings, "JIRA_API_TOKEN", "").strip()
    env_auth = getattr(settings, "JIRA_AUTH_TYPE", "auto").strip().lower() or "auto"
    env_host = urlparse(env_base).netloc.lower() if env_base else ""

    # Apply env credentials only when host matches env_base or no base_url/env_base restriction applies
    if not clean_base:
        return {
            "base_url": env_base,
            "email": env_email,
            "api_token": env_token,
            "auth_type": env_auth,
        }
    if env_token and (not env_host or env_host == target_host):
        return {
            "base_url": clean_base,
            "email": env_email,
            "api_token": env_token,
            "auth_type": env_auth,
        }

    return {
        "base_url": clean_base,
        "email": "",
        "api_token": "",
        "auth_type": "none",
    }
