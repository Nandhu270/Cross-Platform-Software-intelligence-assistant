"""Security audit trail service with automatic secret redaction and tenant-scoped access."""

import logging

from apps.operations.models import AuditLog, AuditOutcome
from apps.organizations.models import OrganizationRole
from apps.organizations.permissions import resolve_organization_membership

audit_logger = logging.getLogger("security.audit")

_SENSITIVE_KEYS = frozenset(
    {
        "password",
        "token",
        "access",
        "refresh",
        "secret",
        "api_key",
        "authorization",
        "access_token",
        "refresh_token",
    }
)


def _sanitize_details(details: dict | None) -> dict:
    if not isinstance(details, dict):
        return {}
    cleaned = {}
    for k, v in details.items():
        if str(k).lower() in _SENSITIVE_KEYS:
            cleaned[k] = "[REDACTED]"
        elif isinstance(v, dict):
            cleaned[k] = _sanitize_details(v)
        else:
            cleaned[k] = v
    return cleaned


def extract_client_ip(request) -> str:
    if request is None:
        return ""
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if xff:
        return xff.split(",")[0].strip()[:64]
    return str(request.META.get("REMOTE_ADDR", ""))[:64]


def record_audit_event(
    *,
    action: str,
    outcome: str = AuditOutcome.SUCCESS,
    actor=None,
    actor_email: str = "",
    organization=None,
    project=None,
    resource_type: str = "",
    resource_id: str = "",
    request=None,
    request_id: str = "",
    details: dict | None = None,
) -> AuditLog | None:
    """Persist and emit a sanitized audit log entry without failing caller flow on DB unavailability."""
    resolved_email = (
        (actor_email or "").strip()
        or (getattr(actor, "email", "") if actor and getattr(actor, "is_authenticated", False) else "")
    )
    resolved_actor = actor if (actor and getattr(actor, "is_authenticated", False)) else None
    resolved_org = organization or (getattr(project, "organization", None) if project else None)
    resolved_req_id = request_id or (getattr(request, "request_id", "") if request else "")
    ip_addr = extract_client_ip(request)
    safe_details = _sanitize_details(details)

    audit_logger.info(
        "action=%s outcome=%s actor=%s org=%s project=%s resource=%s:%s req_id=%s",
        action,
        outcome,
        resolved_email or "anonymous",
        getattr(resolved_org, "id", ""),
        getattr(project, "id", ""),
        resource_type,
        resource_id,
        resolved_req_id,
    )

    try:
        return AuditLog.objects.create(
            organization=resolved_org,
            project=project,
            actor=resolved_actor,
            actor_email=resolved_email[:254],
            action=action[:120],
            outcome=outcome,
            resource_type=resource_type[:64],
            resource_id=str(resource_id)[:64],
            request_id=str(resolved_req_id)[:64],
            ip_address=ip_addr,
            details=safe_details,
        )
    except Exception:
        audit_logger.warning("Failed to persist AuditLog row for action=%s", action)
        return None


def list_organization_audit_logs(
    *,
    user,
    organization_id,
    action: str | None = None,
    outcome: str | None = None,
    limit: int = 100,
):
    """Return audit logs scoped strictly to an organization (Admin+ only)."""
    resolve_organization_membership(
        user=user,
        organization_id=organization_id,
        minimum_role=OrganizationRole.ADMIN,
    )
    qs = AuditLog.objects.filter(organization_id=organization_id)
    if action:
        qs = qs.filter(action=action.strip())
    if outcome:
        qs = qs.filter(outcome=outcome.strip())
    return qs[: max(1, min(int(limit or 100), 500))]
