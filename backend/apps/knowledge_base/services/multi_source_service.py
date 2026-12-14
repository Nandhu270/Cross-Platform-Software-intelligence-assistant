"""Multi-source ingestion, duplicate detection, parsing, chunking, and indexing service."""

import hashlib
import json
from datetime import datetime

from django.conf import settings
from django.db import transaction
from django.utils.dateparse import parse_datetime
from rest_framework import status

from apps.ingestion.models import Repository
from apps.knowledge_base.models import (
    CacheTier,
    DocumentChunk,
    ExternalSourceDocument,
    ExternalSourceType,
    IndexingStatus,
    VectorIndexEntry,
)
from apps.knowledge_base.services.chunking_service import get_chunking_config
from apps.knowledge_base.services.embedding_service import EmbeddingService
from apps.knowledge_base.services.hybrid_search_service import _map_vector_error
from apps.knowledge_base.services.indexing_service import index_chunk_collection
from apps.knowledge_base.services.qdrant_service import QdrantService, get_qdrant_service
from apps.organizations.models import OrganizationRole
from apps.organizations.permissions import resolve_organization_membership
from apps.projects.services.project_service import get_project_for_user
from config.exceptions import ServiceError
from core.chunking.models import CanonicalDocument
from core.chunking.pipeline import build_default_chunking_router
from core.parsing.models import (
    ParseErrorRecord,
    ParseResult,
    ParsedImport,
    ParsedSymbol,
    validate_parse_result,
)
from core.parsing.pipeline import build_default_parser_registry, parse_source_content
from core.storage.base import StorageBackend
from core.storage.factory import get_storage_backend

_ALL_ROLES = [
    OrganizationRole.OWNER,
    OrganizationRole.ADMIN,
    OrganizationRole.MEMBER,
    OrganizationRole.VIEWER,
]

_SOURCE_TYPE_SPEC = {
    ExternalSourceType.MARKDOWN: {"language": "markdown", "document_type": "documentation", "ext": ".md"},
    ExternalSourceType.HTML: {"language": "html", "document_type": "documentation", "ext": ".html"},
    ExternalSourceType.PDF: {"language": "pdf", "document_type": "documentation", "ext": ".pdf"},
    ExternalSourceType.OPENAPI: {"language": "yaml", "document_type": "api_spec", "ext": ".yaml"},
    ExternalSourceType.JSON: {"language": "json", "document_type": "config", "ext": ".json"},
    ExternalSourceType.YAML: {"language": "yaml", "document_type": "config", "ext": ".yaml"},
    ExternalSourceType.JIRA_ISSUE: {"language": "jira", "document_type": "jira_issue", "ext": ".json"},
    ExternalSourceType.GITHUB_ISSUE: {"language": "json", "document_type": "github_issue", "ext": ".json"},
    ExternalSourceType.PULL_REQUEST: {"language": "pull_request", "document_type": "pull_request", "ext": ".json"},
    ExternalSourceType.COMMIT: {"language": "commit", "document_type": "commit", "ext": ".json"},
}


def _default_storage() -> StorageBackend:
    return get_storage_backend(
        backend_name=settings.STORAGE_BACKEND,
        local_root=settings.LOCAL_STORAGE_ROOT,
    )


def _normalize_permissions(raw_permissions: dict | None) -> dict:
    perms = dict(raw_permissions or {})
    visibility = str(perms.get("visibility") or "project").strip().lower()
    raw_roles = perms.get("allowed_roles")
    if isinstance(raw_roles, list) and raw_roles:
        allowed_roles = [r for r in raw_roles if r in set(_ALL_ROLES)]
        if not allowed_roles:
            raise ServiceError(
                message="permissions.allowed_roles must contain valid organization roles.",
                code="invalid_permissions",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
    elif visibility == "restricted":
        allowed_roles = [OrganizationRole.OWNER, OrganizationRole.ADMIN]
    else:
        allowed_roles = list(_ALL_ROLES)

    return {
        "visibility": "restricted" if set(allowed_roles) != set(_ALL_ROLES) else "project",
        "allowed_roles": allowed_roles,
    }


def _parse_timestamp(raw_ts: str | datetime | None):
    if isinstance(raw_ts, datetime):
        return raw_ts
    if isinstance(raw_ts, str) and raw_ts.strip():
        return parse_datetime(raw_ts.strip())
    return None


def _user_can_access_source(source: ExternalSourceDocument, user_role: str) -> bool:
    perms = source.permissions if isinstance(source.permissions, dict) else {}
    allowed = perms.get("allowed_roles")
    if isinstance(allowed, list) and allowed:
        return user_role in allowed
    return True


def _detect_structured_language(source_type: str, file_path: str, raw_bytes: bytes) -> str:
    if source_type == ExternalSourceType.OPENAPI:
        if file_path.lower().endswith(".json") or raw_bytes.lstrip().startswith(b"{"):
            return "json"
        return "yaml"
    return _SOURCE_TYPE_SPEC[source_type]["language"]


def ingest_external_source(
    *,
    user,
    project_id,
    source_type: str,
    external_id: str,
    raw_bytes: bytes,
    file_path: str = "",
    title: str = "",
    source_url: str = "",
    source_timestamp: str | None = None,
    version: str = "1",
    permissions: dict | None = None,
    repository_id=None,
    auto_index: bool = False,
    cache_tier: str = CacheTier.CORE,
    extra_metadata: dict | None = None,
    storage: StorageBackend | None = None,
    embedding_service: EmbeddingService | None = None,
    qdrant_service: QdrantService | None = None,
    allow_create_collection: bool = False,
) -> dict:
    """Ingest, deduplicate, parse, chunk, and optionally vector-index a multi-source item."""
    if source_type not in _SOURCE_TYPE_SPEC:
        raise ServiceError(
            message=f"Unsupported source_type '{source_type}'.",
            code="unsupported_source_type",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    project = get_project_for_user(user=user, project_id=project_id)
    resolve_organization_membership(
        user=user,
        organization_id=project.organization_id,
        minimum_role=OrganizationRole.MEMBER,
    )

    repository = None
    if repository_id:
        repository = Repository.objects.filter(id=repository_id, project=project).first()
        if repository is None:
            raise ServiceError(
                message="Repository not found for this project.",
                code="repository_not_found",
                status_code=status.HTTP_404_NOT_FOUND,
            )

    clean_external_id = (external_id or "").strip()
    if not clean_external_id:
        raise ServiceError(
            message="external_id is required.",
            code="invalid_external_id",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    max_size = getattr(settings, "INGESTION_MAX_FILE_SIZE_BYTES", 512 * 1024)
    if len(raw_bytes) > max_size:
        raise ServiceError(
            message=f"Source payload ({len(raw_bytes)} bytes) exceeds max limit ({max_size} bytes).",
            code="source_too_large",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    normalized_perms = _normalize_permissions(permissions)
    content_hash = hashlib.sha256(raw_bytes).hexdigest()

    spec = _SOURCE_TYPE_SPEC[source_type]
    logical_path = (file_path or "").strip() or f"sources/{source_type}/{clean_external_id}{spec['ext']}"
    detected_lang = _detect_structured_language(source_type, logical_path, raw_bytes)
    document_type = spec["document_type"]

    existing_same_key = ExternalSourceDocument.objects.filter(
        project=project,
        source_type=source_type,
        external_id=clean_external_id,
    ).first()
    if (
        existing_same_key is not None
        and existing_same_key.content_hash == content_hash
        and existing_same_key.permissions == normalized_perms
    ):
        chunks = list(DocumentChunk.objects.filter(external_source=existing_same_key))
        indexed_count = 0
        skipped_count = len(chunks)
        if auto_index and chunks:
            has_unindexed = (
                VectorIndexEntry.objects.filter(
                    project=project,
                    external_source=existing_same_key,
                    indexing_status=IndexingStatus.INDEXED,
                ).count()
                < len(chunks)
            )
            if has_unindexed:
                indexed_count, skipped_count = index_chunk_collection(
                    project=project,
                    chunks=chunks,
                    repository=repository,
                    external_source=existing_same_key,
                    default_source_type=source_type,
                    embedding_service=embedding_service,
                    qdrant_service=qdrant_service,
                    allow_create_collection=allow_create_collection,
                    cache_tier=cache_tier,
                )
        return {
            "source": existing_same_key,
            "duplicate": True,
            "ingestion_status": "unchanged",
            "chunks_count": len(chunks),
            "indexed_count": indexed_count,
            "skipped_count": skipped_count,
        }

    existing_dup_hash = (
        ExternalSourceDocument.objects.filter(
            project=project,
            source_type=source_type,
            content_hash=content_hash,
        )
        .exclude(external_id=clean_external_id)
        .first()
    )
    if existing_dup_hash is not None:
        chunks = list(DocumentChunk.objects.filter(external_source=existing_dup_hash))
        return {
            "source": existing_dup_hash,
            "duplicate": True,
            "ingestion_status": "duplicate_content",
            "chunks_count": len(chunks),
            "indexed_count": 0,
            "skipped_count": len(chunks),
        }

    storage_backend = storage or _default_storage()
    if getattr(settings, "INGESTION_STORE_RAW_FILES", False):
        storage_key = f"projects/{project.id}/external_sources/{source_type}/{content_hash[:16]}_{clean_external_id.replace('/', '_')}{spec['ext']}"
        storage_backend.save(storage_key, raw_bytes)
    else:
        storage_key = ""

    doc_uuid_seed = str(existing_same_key.id) if existing_same_key else hashlib.md5(f"{project.id}:{source_type}:{clean_external_id}".encode()).hexdigest()

    base_meta = {
        "organization_id": str(project.organization_id),
        "project_id": str(project.id),
        "repository_id": str(repository.id) if repository else "",
        "source_type": source_type,
        "external_id": clean_external_id,
        "source_url": (source_url or "").strip(),
        "source_timestamp": source_timestamp or "",
        "version": (version or "1").strip(),
        "permissions": normalized_perms,
        "content_hash": content_hash,
        "cache_tier": cache_tier,
        **(extra_metadata or {}),
    }

    registry = build_default_parser_registry()
    if document_type in {"jira_issue", "github_issue", "pull_request", "commit", "api_spec", "config"}:
        parser = registry.resolve(
            language=detected_lang,
            document_type=document_type,
            file_path=logical_path,
        )
        decoded_text = raw_bytes.decode("utf-8", errors="replace")
        try:
            parse_result = validate_parse_result(
                parser.parse(
                    document_id=doc_uuid_seed,
                    file_path=logical_path,
                    content=decoded_text,
                    language=detected_lang,
                    document_type=document_type,
                    source_metadata=base_meta,
                )
            )
        except Exception as exc:
            parse_result = validate_parse_result(
                ParseResult(
                    document_id=doc_uuid_seed,
                    file_path=logical_path,
                    language=detected_lang,
                    document_type=document_type,
                    source_metadata=base_meta,
                    parser_name=parser.name,
                    parser_version=parser.version,
                    status="failed",
                    errors=[ParseErrorRecord(message=str(exc), severity="error")],
                )
            )
    else:
        parse_result = parse_source_content(
            document_id=doc_uuid_seed,
            file_path=logical_path,
            raw_bytes=raw_bytes,
            max_file_size_bytes=max_size,
            source_metadata=base_meta,
            registry=registry,
        )

    resolved_title = (
        (title or "").strip()
        or str(parse_result.source_metadata.get("title") or "").strip()
        or clean_external_id
    )[:300]
    resolved_url = (
        (source_url or "").strip()
        or str(parse_result.source_metadata.get("source_url") or "").strip()
    )[:1000]
    resolved_ts = _parse_timestamp(
        source_timestamp
        or parse_result.source_metadata.get("updated_at")
        or parse_result.source_metadata.get("created_at")
        or parse_result.source_metadata.get("timestamp")
    )

    with transaction.atomic():
        source_obj, created = ExternalSourceDocument.objects.update_or_create(
            project=project,
            source_type=source_type,
            external_id=clean_external_id,
            defaults={
                "repository": repository,
                "created_by": user,
                "title": resolved_title,
                "file_path": logical_path,
                "language": parse_result.language,
                "document_type": parse_result.document_type,
                "source_url": resolved_url,
                "source_timestamp": resolved_ts,
                "version": (version or "1").strip(),
                "content_hash": content_hash,
                "permissions": normalized_perms,
                "storage_key": storage_key,
                "parse_status": parse_result.status,
                "parsed_payload": parse_result.to_dict(),
            },
        )
        # Re-bind document_id on parse_result so chunk IDs match persisted ExternalSourceDocument.id
        parse_result.document_id = str(source_obj.id)
        source_obj.parsed_payload = parse_result.to_dict()
        source_obj.save(update_fields=["parsed_payload"])

        canonical_content = (
            str(parse_result.source_metadata.get("extracted_text") or "")
            if parse_result.language == "pdf"
            else raw_bytes.decode("utf-8", errors="replace")
        )
        persisted_chunks = _chunk_and_persist_external_source(
            project=project,
            repository=repository,
            source_obj=source_obj,
            parse_result=parse_result,
            canonical_content=canonical_content,
        )

    indexed_count = 0
    skipped_count = 0
    if auto_index and persisted_chunks:
        indexed_count, skipped_count = index_chunk_collection(
            project=project,
            chunks=persisted_chunks,
            repository=repository,
            external_source=source_obj,
            default_source_type=source_type,
            embedding_service=embedding_service,
            qdrant_service=qdrant_service,
            allow_create_collection=allow_create_collection,
            cache_tier=cache_tier,
        )

    return {
        "source": source_obj,
        "duplicate": False,
        "ingestion_status": "created" if created else "updated",
        "chunks_count": len(persisted_chunks),
        "indexed_count": indexed_count,
        "skipped_count": skipped_count,
    }


def list_project_external_sources(*, user, project_id, source_type: str | None = None):
    """List external sources inside an authorized project respecting document permissions."""
    project = get_project_for_user(user=user, project_id=project_id)
    membership = resolve_organization_membership(
        user=user,
        organization_id=project.organization_id,
    )
    qs = ExternalSourceDocument.objects.filter(project=project)
    if source_type:
        qs = qs.filter(source_type=source_type.strip().lower())
    return [src for src in qs if _user_can_access_source(src, membership.role)]


def _chunk_and_persist_external_source(
    *,
    project,
    repository,
    source_obj: ExternalSourceDocument,
    parse_result: ParseResult,
    canonical_content: str,
) -> list[DocumentChunk]:
    """Chunk a parsed ExternalSourceDocument and persist its DocumentChunk rows."""
    chunk_config = get_chunking_config()
    router = build_default_chunking_router(config=chunk_config)
    canonical_doc = CanonicalDocument(
        document_id=str(source_obj.id),
        project_id=str(project.id),
        organization_id=str(project.organization_id),
        repository_id=str(repository.id) if repository else "",
        file_path=source_obj.file_path,
        language=parse_result.language,
        document_type=parse_result.document_type,
        content=canonical_content,
        source_commit_sha=str(parse_result.source_metadata.get("commit_sha") or ""),
        parse_result=parse_result,
        source_metadata=parse_result.source_metadata,
    )
    canonical_chunks = router.chunk_document(canonical_doc, config=chunk_config)

    new_chunk_ids = [c.chunk_id for c in canonical_chunks]
    DocumentChunk.objects.filter(external_source=source_obj).exclude(
        chunk_id__in=new_chunk_ids
    ).delete()

    persisted_chunks: list[DocumentChunk] = []
    for c in canonical_chunks:
        loc = c.source_location
        persisted, _ = DocumentChunk.objects.update_or_create(
            project=project,
            chunk_id=c.chunk_id,
            defaults={
                "repository": repository,
                "parsed_document": None,
                "external_source": source_obj,
                "parent_chunk_id": c.parent_chunk_id,
                "document_type": c.document_type,
                "language": str(c.metadata.get("language", source_obj.language)),
                "file_path": str(loc["file_path"]),
                "start_line": int(loc["start_line"]),
                "end_line": int(loc["end_line"]),
                "token_count": int(c.metadata.get("token_count", 0)),
                "content": c.content,
                "content_hash": c.content_hash,
                "chunk_version": c.chunk_version,
                "metadata": c.metadata,
                "source_location": loc,
            },
        )
        persisted_chunks.append(persisted)
    return persisted_chunks


def _reconstruct_external_content(source_obj: ExternalSourceDocument, meta: dict) -> str:
    """Rebuild canonical text for chunkless ExternalSourceDocuments from stored payload metadata."""
    if meta.get("extracted_text"):
        return str(meta["extracted_text"])
    sections = meta.get("sections")
    if isinstance(sections, list) and sections:
        parts: list[str] = []
        for sec in sections:
            if not isinstance(sec, dict):
                continue
            heading = str(sec.get("heading") or "").strip()
            body = str(sec.get("content") or "").strip()
            if heading and heading not in body:
                parts.append(f"# {heading}\n{body}".strip())
            elif body:
                parts.append(body)
        if parts:
            return "\n\n".join(parts)
    return json.dumps(meta, ensure_ascii=False, default=str)


def rechunk_missing_repository_external_sources(repository: Repository) -> list[DocumentChunk]:
    """Ensure every repository ExternalSourceDocument has persisted DocumentChunks."""
    missing_sources = (
        ExternalSourceDocument.objects.filter(repository=repository)
        .exclude(external_id__startswith="ondemand:")
        .filter(chunks__isnull=True)
        .distinct()
    )
    created_chunks: list[DocumentChunk] = []
    for source_obj in missing_sources:
        payload = source_obj.parsed_payload or {}
        meta = dict(payload.get("source_metadata") or {})
        symbols = [
            ParsedSymbol(**sym)
            for sym in payload.get("symbols", [])
            if isinstance(sym, dict)
        ]
        imports = [
            ParsedImport(**imp)
            for imp in payload.get("imports", [])
            if isinstance(imp, dict)
        ]
        errors = [
            ParseErrorRecord(**err)
            for err in payload.get("errors", [])
            if isinstance(err, dict)
        ]
        parse_result = ParseResult(
            document_id=str(source_obj.id),
            file_path=str(payload.get("file_path") or source_obj.file_path),
            language=str(payload.get("language") or source_obj.language),
            document_type=str(payload.get("document_type") or source_obj.document_type),
            symbols=symbols,
            imports=imports,
            source_metadata=meta,
            parser_name=str(payload.get("parser_name") or "stored_payload"),
            parser_version=str(payload.get("parser_version") or "1.0.0"),
            status=str(payload.get("status") or source_obj.parse_status or "parsed"),
            errors=errors,
        )
        canonical_content = _reconstruct_external_content(source_obj, meta)
        with transaction.atomic():
            created_chunks.extend(
                _chunk_and_persist_external_source(
                    project=repository.project,
                    repository=repository,
                    source_obj=source_obj,
                    parse_result=parse_result,
                    canonical_content=canonical_content,
                )
            )
    return created_chunks


def index_project_external_source(
    *,
    user,
    project_id,
    source_id,
    embedding_service: EmbeddingService | None = None,
    qdrant_service: QdrantService | None = None,
    allow_create_collection: bool = False,
) -> dict:
    """Embed and index chunks for an authorized ExternalSourceDocument into Qdrant."""
    project = get_project_for_user(user=user, project_id=project_id)
    membership = resolve_organization_membership(
        user=user,
        organization_id=project.organization_id,
        minimum_role=OrganizationRole.MEMBER,
    )
    source_obj = ExternalSourceDocument.objects.filter(id=source_id, project=project).first()
    if source_obj is None:
        raise ServiceError(
            message="Source document not found for this project.",
            code="source_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    if not _user_can_access_source(source_obj, membership.role):
        raise ServiceError(
            message="You do not have permission to index this restricted source.",
            code="source_permission_denied",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    chunks = list(DocumentChunk.objects.filter(external_source=source_obj))
    indexed_count, skipped_count = index_chunk_collection(
        project=project,
        chunks=chunks,
        repository=source_obj.repository,
        external_source=source_obj,
        default_source_type=source_obj.source_type,
        embedding_service=embedding_service,
        qdrant_service=qdrant_service,
        allow_create_collection=allow_create_collection,
    )
    return {
        "source_id": str(source_obj.id),
        "total_chunks": len(chunks),
        "indexed_count": indexed_count,
        "skipped_count": skipped_count,
    }


def delete_project_external_source(
    *,
    user,
    project_id,
    source_id,
    qdrant_service: QdrantService | None = None,
    storage: StorageBackend | None = None,
) -> None:
    """Delete an ExternalSourceDocument, its stored content, chunks, and Qdrant vectors."""
    project = get_project_for_user(user=user, project_id=project_id)
    membership = resolve_organization_membership(
        user=user,
        organization_id=project.organization_id,
        minimum_role=OrganizationRole.MEMBER,
    )
    source_obj = ExternalSourceDocument.objects.filter(id=source_id, project=project).first()
    if source_obj is None:
        raise ServiceError(
            message="Source document not found for this project.",
            code="source_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    if not _user_can_access_source(source_obj, membership.role):
        raise ServiceError(
            message="You do not have permission to delete this restricted source.",
            code="source_permission_denied",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    chunk_ids = list(
        DocumentChunk.objects.filter(external_source=source_obj).values_list("chunk_id", flat=True)
    )
    if chunk_ids:
        qdrant = qdrant_service or get_qdrant_service()
        try:
            qdrant.delete_chunks(
                tenant_id=str(project.organization_id),
                project_id=str(project.id),
                chunk_ids=chunk_ids,
            )
        except Exception as exc:
            raise _map_vector_error(exc) from exc

    if source_obj.storage_key:
        storage_backend = storage or _default_storage()
        storage_backend.delete(source_obj.storage_key)

    VectorIndexEntry.objects.filter(external_source=source_obj).delete()
    source_obj.delete()
