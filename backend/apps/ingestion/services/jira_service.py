"""Project-scoped Jira issue/project synchronization, vector indexing, and cleanup service."""

from __future__ import annotations

import hashlib
import json
import logging

from django.conf import settings
from django.utils import timezone
from rest_framework import status

from apps.ingestion.models import ConnectionStatus, JiraSyncSource
from apps.ingestion.services.jira_auth_service import (
    list_user_jira_connections,
    resolve_jira_credentials,
    save_jira_connection,
)
from apps.knowledge_base.models import (
    CacheTier,
    DocumentChunk,
    ExternalSourceDocument,
    ExternalSourceType,
    VectorIndexEntry,
)
from apps.knowledge_base.services import hybrid_search_service
from apps.knowledge_base.services.embedding_service import EmbeddingService
from apps.knowledge_base.services.multi_source_service import ingest_external_source
from apps.knowledge_base.services.qdrant_service import QdrantService
from apps.knowledge_graph.services.graph_builder import build_project_knowledge_graph
from apps.operations.models import AuditOutcome
from apps.operations.services.audit_service import record_audit_event
from apps.organizations.models import OrganizationRole
from apps.organizations.services.organization_service import resolve_organization_membership
from apps.projects.services.project_service import get_project_for_user
from config.exceptions import ServiceError
from core.ingestion.jira_client import (
    JiraClient,
    JiraClientError,
    JiraForbiddenError,
    JiraNotFoundError,
    JiraRateLimitError,
    JiraUnauthorizedError,
    extract_adf_text,
)
from core.ingestion.jira_url import InvalidJiraUrlError, ParsedJiraTarget, parse_jira_target

logger = logging.getLogger(__name__)


def _build_source_key(target: ParsedJiraTarget) -> str:
    if target.target_type == "issue" and target.issue_key:
        raw = f"{target.base_url}::issue::{target.issue_key}"
    elif target.target_type == "project" and target.project_key:
        raw = f"{target.base_url}::project::{target.project_key}"
    else:
        digest = hashlib.sha256(f"{target.base_url}::jql::{target.jql}".encode("utf-8")).hexdigest()[:24]
        raw = f"{target.base_url}::jql::{digest}"
    return raw[:255]


def serialize_jira_sync_source(src: JiraSyncSource) -> dict:
    """Serialize JiraSyncSource metadata for frontend display."""
    return {
        "id": str(src.id),
        "project_id": str(src.project_id),
        "source_url": src.source_url,
        "base_url": src.base_url,
        "target_type": src.target_type,
        "issue_key": src.issue_key,
        "project_key": src.project_key,
        "jql": src.jql,
        "synced_issue_keys": list(src.synced_issue_keys or []),
        "issues_synced_count": src.issues_synced_count,
        "connection_status": src.connection_status,
        "last_error": src.last_error,
        "last_synced_at": src.last_synced_at.isoformat() if src.last_synced_at else "",
        "updated_at": src.updated_at.isoformat() if src.updated_at else "",
    }


def parse_jira_timestamp(raw_ts: str | None):
    """Parse Jira ISO-8601 timestamps (including +0100 / Z offsets) into UTC datetimes."""
    from datetime import datetime, timezone as dt_timezone

    cleaned = str(raw_ts or "").strip()
    if not cleaned:
        return None
    # Normalize trailing Z and compact offsets like +0100 -> +01:00 for Python fromisoformat
    if cleaned.endswith("Z"):
        cleaned = f"{cleaned[:-1]}+00:00"
    elif len(cleaned) >= 5 and cleaned[-5] in {"+", "-"} and cleaned[-2:].isdigit() and cleaned[-4:-2].isdigit():
        cleaned = f"{cleaned[:-2]}:{cleaned[-2:]}"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=dt_timezone.utc)
    return dt.astimezone(dt_timezone.utc)


def get_jira_doc_timestamp(ext: ExternalSourceDocument, *, field: str = "created"):
    """Extract parsed UTC created or updated timestamp for an ExternalSourceDocument Jira record."""
    meta = (ext.parsed_payload or {}).get("source_metadata") or {}
    if field == "created":
        raw = meta.get("created_at") or meta.get("updated_at")
    else:
        raw = meta.get("updated_at") or meta.get("created_at")
    parsed = parse_jira_timestamp(raw)
    if parsed is not None:
        return parsed
    return ext.source_timestamp or ext.updated_at


def sort_jira_docs_by_timestamp(
    docs: list[ExternalSourceDocument],
    *,
    field: str = "created",
) -> list[ExternalSourceDocument]:
    """Deterministically sort Jira ExternalSourceDocument records newest-first by created or updated."""
    from datetime import datetime, timezone as dt_timezone

    epoch = datetime(1970, 1, 1, tzinfo=dt_timezone.utc)
    return sorted(
        docs,
        key=lambda d: get_jira_doc_timestamp(d, field=field) or epoch,
        reverse=True,
    )


def serialize_synced_jira_issue(ext: ExternalSourceDocument) -> dict:
    """Serialize an ingested Jira issue document without exposing internal tokens."""
    meta = (ext.parsed_payload or {}).get("source_metadata") or {}
    issue_key = str(meta.get("issue_key") or ext.external_id.removeprefix("jira:")).upper()
    return {
        "id": str(ext.id),
        "issue_key": issue_key,
        "title": ext.title,
        "summary": str(meta.get("summary") or ext.title),
        "issue_status": str(meta.get("issue_status") or ""),
        "priority": str(meta.get("priority") or ""),
        "issue_type": str(meta.get("issue_type") or ""),
        "labels": list(meta.get("labels") or []),
        "source_url": ext.source_url,
        "created_at": str(meta.get("created_at") or ""),
        "jira_updated_at": str(meta.get("updated_at") or ""),
        "source_timestamp": ext.source_timestamp.isoformat() if ext.source_timestamp else "",
        "updated_at": ext.updated_at.isoformat() if ext.updated_at else "",
    }


def list_project_jira_sources(*, user, project_id) -> dict:
    """List connected Jira sources, synced Jira issues, and saved user connections."""
    project = get_project_for_user(user=user, project_id=project_id)
    resolve_organization_membership(
        user=user,
        organization_id=project.organization_id,
        minimum_role=OrganizationRole.VIEWER,
    )
    sources = [
        serialize_jira_sync_source(src)
        for src in JiraSyncSource.objects.filter(project=project).order_by("-updated_at")
    ]
    issues = [
        serialize_synced_jira_issue(ext)
        for ext in ExternalSourceDocument.objects.filter(
            project=project,
            source_type=ExternalSourceType.JIRA_ISSUE,
        ).order_by("-source_timestamp", "-updated_at")[:100]
    ]
    return {
        "sources": sources,
        "issues": issues,
        "connections": list_user_jira_connections(user),
    }


def _map_jira_client_error(exc: Exception) -> ServiceError:
    if isinstance(exc, JiraUnauthorizedError):
        return ServiceError(
            message=str(exc),
            code="jira_unauthorized",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    if isinstance(exc, JiraForbiddenError):
        return ServiceError(
            message=str(exc),
            code="jira_forbidden",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    if isinstance(exc, JiraNotFoundError):
        return ServiceError(
            message=str(exc),
            code="jira_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    if isinstance(exc, JiraRateLimitError):
        return ServiceError(
            message=str(exc),
            code="jira_rate_limited",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
    return ServiceError(
        message=str(exc),
        code="jira_api_error",
        status_code=status.HTTP_502_BAD_GATEWAY,
    )


_KEPT_JIRA_FIELDS = (
    "summary",
    "description",
    "status",
    "priority",
    "issuetype",
    "labels",
    "components",
    "fixVersions",
    "assignee",
    "reporter",
    "created",
    "updated",
    "project",
    "parent",
    "subtasks",
    "issuelinks",
    "comment",
)


def _compact_jira_issue_payload(raw_issue: dict, *, issue_key: str, issue_url: str) -> dict:
    """Keep canonical Jira fields and cap comments so huge customfields never overflow storage caps."""
    raw_fields = raw_issue.get("fields") if isinstance(raw_issue.get("fields"), dict) else raw_issue
    compact_fields: dict = {}
    for k in _KEPT_JIRA_FIELDS:
        if k in raw_fields:
            compact_fields[k] = raw_fields[k]

    # Bound comment count to the latest 40 non-empty comments so gigantic automated threads stay within limits
    raw_comment = compact_fields.get("comment")
    if isinstance(raw_comment, dict) and isinstance(raw_comment.get("comments"), list):
        comments_list = raw_comment["comments"][-40:]
        compact_fields["comment"] = {
            "comments": [
                {
                    "id": c.get("id"),
                    "author": c.get("author"),
                    "created": c.get("created") or c.get("created_at"),
                    "body": c.get("body"),
                }
                for c in comments_list
                if isinstance(c, dict)
            ]
        }
    return {
        "id": raw_issue.get("id") or raw_fields.get("issue_id") or issue_key,
        "key": issue_key,
        "url": issue_url or raw_issue.get("url") or raw_issue.get("self") or "",
        "self": raw_issue.get("self") or "",
        "fields": compact_fields,
    }


def ingest_jira_issue_payloads(
    *,
    user,
    project,
    issue_payloads: list[dict],
    base_url: str = "",
    cache_tier: str = CacheTier.CORE,
    auto_index: bool | None = None,
    embedding_service: EmbeddingService | None = None,
    qdrant_service: QdrantService | None = None,
) -> list[dict]:
    """Normalize, parse, chunk, and vector-index a list of raw Jira issue dicts."""
    should_index = (
        bool(getattr(settings, "INGESTION_AUTO_INDEX_ON_SYNC", True))
        if auto_index is None
        else bool(auto_index)
    )
    results: list[dict] = []
    for raw_issue in issue_payloads:
        if not isinstance(raw_issue, dict):
            continue
        fields = raw_issue.get("fields") if isinstance(raw_issue.get("fields"), dict) else raw_issue
        issue_key = str(
            raw_issue.get("key") or fields.get("issue_key") or raw_issue.get("id") or ""
        ).strip().upper()
        if not issue_key:
            continue

        summary = str(fields.get("summary") or fields.get("title") or issue_key).strip()
        desc_text = extract_adf_text(fields.get("description"))
        created_str = str(fields.get("created") or "").strip()
        updated_str = str(fields.get("updated") or created_str).strip()
        issue_url = str(
            raw_issue.get("url")
            or (f"{base_url.rstrip('/')}/browse/{issue_key}" if base_url else "")
            or raw_issue.get("self")
            or ""
        ).strip()

        compact_issue = _compact_jira_issue_payload(
            raw_issue, issue_key=issue_key, issue_url=issue_url
        )
        raw_bytes = json.dumps(compact_issue, ensure_ascii=False, sort_keys=True).encode("utf-8")
        version_digest = hashlib.sha256(
            f"{issue_key}|{updated_str}|{summary}|{desc_text}".encode("utf-8")
        ).hexdigest()[:16]

        res = ingest_external_source(
            user=user,
            project_id=project.id,
            source_type=ExternalSourceType.JIRA_ISSUE,
            external_id=f"jira:{issue_key}",
            raw_bytes=raw_bytes,
            file_path=f"jira/{issue_key}.json",
            title=f"{issue_key}: {summary}"[:300],
            source_url=issue_url,
            source_timestamp=updated_str or None,
            version=version_digest,
            auto_index=should_index,
            cache_tier=cache_tier,
            extra_metadata={
                "issue_key": issue_key,
                "jira_base_url": base_url.rstrip("/") if base_url else "",
                "jira_created_at": created_str,
                "jira_updated_at": updated_str,
            },
            embedding_service=embedding_service,
            qdrant_service=qdrant_service,
        )
        results.append(
            {
                "issue_key": issue_key,
                "title": f"{issue_key}: {summary}"[:300],
                "source_url": issue_url,
                "chunks_count": res["chunks_count"],
                "indexing_result": res.get("indexing_result"),
            }
        )
    return results


def sync_jira_source(
    *,
    user,
    project_id,
    jira_url: str,
    email: str = "",
    api_token: str = "",
    auth_type: str = "",
    save_credentials: bool = True,
    max_issues: int | None = None,
    rebuild_graph: bool = True,
    jira_client: JiraClient | None = None,
    embedding_service: EmbeddingService | None = None,
    qdrant_service: QdrantService | None = None,
) -> dict:
    """Connect and synchronize a Jira issue, project, or JQL link into the project."""
    project = get_project_for_user(user=user, project_id=project_id)
    resolve_organization_membership(
        user=user,
        organization_id=project.organization_id,
        minimum_role=OrganizationRole.MEMBER,
    )

    fallback_creds = resolve_jira_credentials(user=user, base_url="")
    try:
        target = parse_jira_target(jira_url, default_base_url=fallback_creds["base_url"])
    except InvalidJiraUrlError as exc:
        raise ServiceError(
            message=str(exc),
            code="invalid_jira_url",
            status_code=status.HTTP_400_BAD_REQUEST,
            details={"jira_url": [str(exc)]},
        ) from exc

    stored_creds = resolve_jira_credentials(user=user, base_url=target.base_url)
    eff_email = (email or "").strip() or stored_creds["email"]
    eff_token = (api_token or "").strip() or stored_creds["api_token"]
    eff_auth = (auth_type or "").strip().lower() or stored_creds["auth_type"] or "auto"
    if (email or "").strip() or (api_token or "").strip():
        if not (auth_type or "").strip():
            eff_auth = "auto"

    source_key = _build_source_key(target)
    sync_source, _ = JiraSyncSource.objects.update_or_create(
        project=project,
        source_key=source_key,
        defaults={
            "connected_by": user,
            "source_url": target.normalized_url[:1000],
            "base_url": target.base_url[:255],
            "target_type": target.target_type,
            "issue_key": target.issue_key[:64],
            "project_key": target.project_key[:64],
            "jql": target.jql,
            "connection_status": ConnectionStatus.SYNCING,
            "last_error": "",
        },
    )

    client = jira_client or JiraClient(
        base_url=target.base_url,
        email=eff_email,
        api_token=eff_token,
        auth_type=eff_auth,
        timeout_seconds=getattr(settings, "JIRA_REQUEST_TIMEOUT_SECONDS", 20),
    )

    issue_cap = max_issues or getattr(settings, "JIRA_MAX_ISSUES_PER_SYNC", 25)
    try:
        if target.target_type == "issue" and target.issue_key:
            issues = [client.get_issue(target.issue_key)]
        else:
            issues = client.search_issues(jql=target.jql, max_results=issue_cap)
    except (
        JiraUnauthorizedError,
        JiraForbiddenError,
        JiraNotFoundError,
        JiraRateLimitError,
        JiraClientError,
    ) as exc:
        sync_source.connection_status = ConnectionStatus.FAILED
        sync_source.last_error = str(exc)[:1000]
        sync_source.save(update_fields=["connection_status", "last_error", "updated_at"])
        record_audit_event(
            action="jira.sync_failed",
            outcome=AuditOutcome.FAILURE,
            actor=user,
            organization=project.organization,
            project=project,
            resource_type="jira_source",
            resource_id=str(sync_source.id),
            details={"source_url": target.normalized_url, "error": str(exc)[:300]},
        )
        raise _map_jira_client_error(exc) from exc
    finally:
        if jira_client is None:
            client.close()

    # Save verified encrypted Jira credentials if the user entered new ones inline
    if save_credentials and ((api_token or "").strip() or (email or "").strip()):
        try:
            save_jira_connection(
                user=user,
                base_url=target.base_url,
                email=eff_email,
                api_token=eff_token,
                auth_type=eff_auth,
                verify=False,
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("Failed persisting Jira credentials for user %s: %s", user.id, exc)

    try:
        ingested = ingest_jira_issue_payloads(
            user=user,
            project=project,
            issue_payloads=issues,
            base_url=target.base_url,
            cache_tier=CacheTier.CORE,
            embedding_service=embedding_service,
            qdrant_service=qdrant_service,
        )
    except ServiceError as exc:
        sync_source.connection_status = ConnectionStatus.FAILED
        sync_source.last_error = str(exc.detail)[:1000]
        sync_source.save(update_fields=["connection_status", "last_error", "updated_at"])
        raise

    synced_keys = [item["issue_key"] for item in ingested]
    sync_source.synced_issue_keys = synced_keys
    sync_source.issues_synced_count = len(synced_keys)
    sync_source.connection_status = ConnectionStatus.SYNCED
    sync_source.last_error = ""
    sync_source.last_synced_at = timezone.now()
    sync_source.save(
        update_fields=[
            "synced_issue_keys",
            "issues_synced_count",
            "connection_status",
            "last_error",
            "last_synced_at",
            "updated_at",
        ]
    )

    graph_summary = None
    if rebuild_graph:
        try:
            graph_summary = build_project_knowledge_graph(user=user, project_id=project.id)
        except Exception as exc:  # pragma: no cover - keep sync resilient
            logger.warning("Knowledge graph rebuild after Jira sync failed: %s", exc)

    record_audit_event(
        action="jira.synced",
        outcome=AuditOutcome.SUCCESS,
        actor=user,
        organization=project.organization,
        project=project,
        resource_type="jira_source",
        resource_id=str(sync_source.id),
        details={
            "source_url": target.normalized_url,
            "target_type": target.target_type,
            "issues_synced_count": len(synced_keys),
            "issue_keys": synced_keys[:25],
        },
    )

    return {
        "source": serialize_jira_sync_source(sync_source),
        "issues_synced": ingested,
        "graph_summary": graph_summary,
    }


def resync_jira_source(*, user, project_id, source_id, **kwargs) -> dict:
    """Re-synchronize a previously connected Jira source."""
    project = get_project_for_user(user=user, project_id=project_id)
    resolve_organization_membership(
        user=user,
        organization_id=project.organization_id,
        minimum_role=OrganizationRole.MEMBER,
    )
    src = JiraSyncSource.objects.filter(id=source_id, project=project).first()
    if src is None:
        raise ServiceError(
            message="Jira source not found for this project.",
            code="jira_source_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    return sync_jira_source(
        user=user,
        project_id=project.id,
        jira_url=src.source_url,
        **kwargs,
    )


def delete_jira_source(
    *,
    user,
    project_id,
    source_id,
    qdrant_service: QdrantService | None = None,
) -> dict:
    """Disconnect a Jira link and clean up exclusively linked Jira documents, Qdrant vectors, and graph."""
    project = get_project_for_user(user=user, project_id=project_id)
    resolve_organization_membership(
        user=user,
        organization_id=project.organization_id,
        minimum_role=OrganizationRole.MEMBER,
    )
    src = JiraSyncSource.objects.filter(id=source_id, project=project).first()
    if src is None:
        raise ServiceError(
            message="Jira source not found for this project.",
            code="jira_source_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    other_keys: set[str] = set()
    for other in JiraSyncSource.objects.filter(project=project).exclude(id=src.id):
        other_keys.update(str(k).upper() for k in (other.synced_issue_keys or []))

    keys_to_remove = [
        str(k).upper()
        for k in (src.synced_issue_keys or ([src.issue_key] if src.issue_key else []))
        if str(k).upper() not in other_keys
    ]
    external_ids = [f"jira:{k}" for k in keys_to_remove]

    docs = list(
        ExternalSourceDocument.objects.filter(
            project=project,
            source_type=ExternalSourceType.JIRA_ISSUE,
            external_id__in=external_ids,
        )
    )
    doc_ids = [d.id for d in docs]
    chunk_ids = list(
        DocumentChunk.objects.filter(
            project=project,
            external_source_id__in=doc_ids,
        ).values_list("chunk_id", flat=True)
    )
    if chunk_ids:
        qdrant = qdrant_service or hybrid_search_service.get_qdrant_service()
        try:
            qdrant.delete_chunks(
                tenant_id=str(project.organization_id),
                project_id=str(project.id),
                chunk_ids=chunk_ids,
            )
        except Exception as exc:  # pragma: no cover
            logger.warning("Failed deleting Qdrant points for disconnected Jira source: %s", exc)
        VectorIndexEntry.objects.filter(project=project, chunk_id__in=chunk_ids).delete()
    if doc_ids:
        DocumentChunk.objects.filter(project=project, external_source_id__in=doc_ids).delete()
        ExternalSourceDocument.objects.filter(id__in=doc_ids).delete()

    src.delete()

    try:
        build_project_knowledge_graph(user=user, project_id=project.id)
    except Exception as exc:  # pragma: no cover
        logger.warning("Knowledge graph refresh after Jira delete failed: %s", exc)

    record_audit_event(
        action="jira.disconnected",
        outcome=AuditOutcome.SUCCESS,
        actor=user,
        organization=project.organization,
        project=project,
        resource_type="jira_source",
        resource_id=str(source_id),
        details={"removed_issue_keys": keys_to_remove},
    )
    return {
        "removed_issue_keys": keys_to_remove,
        "removed_chunks_count": len(chunk_ids),
    }
