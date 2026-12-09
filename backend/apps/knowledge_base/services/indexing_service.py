"""End-to-end chunk embedding, Qdrant indexing, and failure tracking across repositories and external sources."""

from django.conf import settings
from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from apps.ingestion.services.ingestion_service import get_repository_for_user
from apps.knowledge_base.models import (
    DocumentChunk,
    ExternalSourceDocument,
    IndexingStatus,
    VectorIndexEntry,
)
from apps.knowledge_base.services.chunking_service import chunk_repository_documents
from apps.knowledge_base.services.embedding_service import (
    EmbeddingService,
    get_embedding_service,
)
from apps.knowledge_base.services.hybrid_search_service import _map_vector_error
from apps.knowledge_base.services.qdrant_service import (
    QdrantService,
    VectorChunkRecord,
    deterministic_point_id,
    get_qdrant_service,
)
from apps.operations.models import AuditOutcome, PipelineStage
from apps.operations.services.audit_service import record_audit_event
from apps.operations.services.pipeline_tracker import track_pipeline_run
from apps.organizations.models import OrganizationRole
from core.storage.base import StorageBackend

_DEFAULT_ALLOWED_ROLES = [
    OrganizationRole.OWNER,
    OrganizationRole.ADMIN,
    OrganizationRole.MEMBER,
    OrganizationRole.VIEWER,
]


def _build_qdrant_extra_payload(chunk: DocumentChunk, default_source_type: str) -> dict:
    meta = chunk.metadata or {}
    loc = chunk.source_location or {}
    permissions = meta.get("permissions") if isinstance(meta.get("permissions"), dict) else {}
    allowed_roles = permissions.get("allowed_roles") or list(_DEFAULT_ALLOWED_ROLES)

    doc_id = (
        str(chunk.external_source_id)
        if chunk.external_source_id
        else (str(chunk.parsed_document.source_file_id) if chunk.parsed_document_id else chunk.chunk_id)
    )
    payload = {
        "document_id": doc_id,
        "repository_id": str(chunk.repository_id) if chunk.repository_id else "",
        "external_source_id": str(chunk.external_source_id) if chunk.external_source_id else "",
        "parent_chunk_id": chunk.parent_chunk_id,
        "document_type": chunk.document_type,
        "start_line": chunk.start_line,
        "end_line": chunk.end_line,
        "source_commit_sha": str(
            loc.get("source_commit_sha") or meta.get("commit_sha") or ""
        ),
        "chunk_version": chunk.chunk_version,
        "content_hash": chunk.content_hash,
        "symbol_name": meta.get("symbol_name", ""),
        "qualified_name": meta.get("qualified_name", ""),
        "source_type": meta.get("source_type", default_source_type),
        "source_url": meta.get("source_url") or loc.get("source_url") or "",
        "headings": meta.get("headings") or [],
        "allowed_roles": allowed_roles,
        "content": chunk.content,
    }
    for key in (
        "page_number",
        "page_end",
        "api_path",
        "http_method",
        "operation_id",
        "issue_id",
        "issue_key",
        "pr_id",
        "pr_number",
        "commit_sha",
        "timestamp",
    ):
        if key in meta and meta[key] not in (None, ""):
            payload[key] = meta[key]
    return payload


def index_chunk_collection(
    *,
    project,
    chunks: list[DocumentChunk],
    repository=None,
    external_source: ExternalSourceDocument | None = None,
    default_source_type: str = "github",
    embedding_service: EmbeddingService | None = None,
    qdrant_service: QdrantService | None = None,
    allow_create_collection: bool = False,
) -> tuple[int, int]:
    """Shared idempotent embed + upsert + stale-cleanup loop for repo and external source chunks."""
    tenant_id = str(project.organization_id)
    project_id_str = str(project.id)

    embedder = embedding_service or get_embedding_service()
    qdrant = qdrant_service or get_qdrant_service()

    try:
        qdrant.ensure_collection(allow_create=allow_create_collection)
    except Exception as exc:
        raise _map_vector_error(exc) from exc

    provider_name = getattr(embedder.dense_provider, "provider_name", settings.EMBEDDING_PROVIDER)
    model_name = getattr(embedder.dense_provider, "model_name", settings.EMBEDDING_MODEL)
    batch_size = max(1, getattr(embedder.dense_provider, "batch_size", 32))

    entry_filter = {"project": project}
    if external_source is not None:
        entry_filter["external_source"] = external_source
    elif repository is not None:
        entry_filter["repository"] = repository

    active_chunk_ids = {c.chunk_id for c in chunks}
    existing_entries = {
        e.chunk_id: e for e in VectorIndexEntry.objects.filter(**entry_filter)
    }

    stale_chunk_ids = [cid for cid in existing_entries if cid not in active_chunk_ids]
    if stale_chunk_ids:
        try:
            qdrant.delete_chunks(
                tenant_id=tenant_id,
                project_id=project_id_str,
                chunk_ids=stale_chunk_ids,
            )
            VectorIndexEntry.objects.filter(
                **entry_filter, chunk_id__in=stale_chunk_ids
            ).delete()
        except Exception as exc:
            raise _map_vector_error(exc) from exc

    to_index: list[DocumentChunk] = []
    skipped_count = 0
    for chunk in chunks:
        entry = existing_entries.get(chunk.chunk_id)
        if (
            entry is not None
            and entry.indexing_status == IndexingStatus.INDEXED
            and entry.content_hash == chunk.content_hash
            and entry.embedding_model == model_name
        ):
            skipped_count += 1
            continue
        to_index.append(chunk)

    indexed_count = 0
    for start in range(0, len(to_index), batch_size):
        batch = to_index[start : start + batch_size]
        texts = [c.content for c in batch]

        try:
            embeddings = embedder.embed_documents(texts)
            records = []
            for c, emb in zip(batch, embeddings, strict=True):
                extra_payload = _build_qdrant_extra_payload(c, default_source_type)
                records.append(
                    VectorChunkRecord(
                        tenant_id=tenant_id,
                        project_id=project_id_str,
                        chunk_id=c.chunk_id,
                        dense_vector=emb.dense,
                        sparse_vector=emb.sparse,
                        source_type=extra_payload["source_type"],
                        language=c.language,
                        file_path=c.file_path,
                        extra_payload=extra_payload,
                    )
                )
            point_ids = qdrant.upsert_chunks(records)
        except Exception as exc:
            with transaction.atomic():
                for c in batch:
                    pid = deterministic_point_id(tenant_id, project_id_str, c.chunk_id)
                    extra_payload = _build_qdrant_extra_payload(c, default_source_type)
                    VectorIndexEntry.objects.update_or_create(
                        project=project,
                        chunk_id=c.chunk_id,
                        defaults={
                            "repository": repository,
                            "external_source": external_source,
                            "document_chunk": c,
                            "document_id": extra_payload["document_id"],
                            "qdrant_point_id": pid,
                            "source_type": extra_payload["source_type"],
                            "language": c.language,
                            "file_path": c.file_path,
                            "source_location": c.source_location,
                            "content_hash": c.content_hash,
                            "chunk_version": c.chunk_version,
                            "embedding_provider": provider_name,
                            "embedding_model": model_name,
                            "indexing_status": IndexingStatus.FAILED,
                            "last_error": str(exc)[:1000],
                            "indexed_at": None,
                        },
                    )
            raise _map_vector_error(exc) from exc

        now = timezone.now()
        with transaction.atomic():
            for c, pid in zip(batch, point_ids, strict=True):
                extra_payload = _build_qdrant_extra_payload(c, default_source_type)
                VectorIndexEntry.objects.update_or_create(
                    project=project,
                    chunk_id=c.chunk_id,
                    defaults={
                        "repository": repository,
                        "external_source": external_source,
                        "document_chunk": c,
                        "document_id": extra_payload["document_id"],
                        "qdrant_point_id": pid,
                        "source_type": extra_payload["source_type"],
                        "language": c.language,
                        "file_path": c.file_path,
                        "source_location": c.source_location,
                        "content_hash": c.content_hash,
                        "chunk_version": c.chunk_version,
                        "embedding_provider": provider_name,
                        "embedding_model": model_name,
                        "indexing_status": IndexingStatus.INDEXED,
                        "last_error": "",
                        "indexed_at": now,
                    },
                )
        indexed_count += len(batch)

    return indexed_count, skipped_count


def index_repository_chunks(
    *,
    user,
    repository_id,
    storage: StorageBackend | None = None,
    embedding_service: EmbeddingService | None = None,
    qdrant_service: QdrantService | None = None,
    allow_create_collection: bool = False,
) -> dict:
    """Embed and index all DocumentChunks for an authorized repository into Qdrant."""
    repository = get_repository_for_user(
        user=user,
        repository_id=repository_id,
        minimum_role=OrganizationRole.MEMBER,
    )
    project = repository.project

    chunks = chunk_repository_documents(
        user=user,
        repository_id=repository_id,
        storage=storage,
    )

    with track_pipeline_run(
        project=project,
        repository=repository,
        user=user,
        stage=PipelineStage.INDEXING,
    ) as tracker:
        indexed_count, skipped_count = index_chunk_collection(
            project=project,
            chunks=chunks,
            repository=repository,
            default_source_type="github",
            embedding_service=embedding_service,
            qdrant_service=qdrant_service,
            allow_create_collection=allow_create_collection,
        )
        tracker.items_processed = indexed_count
        tracker.items_skipped = skipped_count

    record_audit_event(
        action="indexing.completed",
        outcome=AuditOutcome.SUCCESS,
        actor=user,
        organization=project.organization,
        project=project,
        resource_type="repository",
        resource_id=str(repository.id),
        details={
            "total_chunks": len(chunks),
            "indexed_count": indexed_count,
            "skipped_count": skipped_count,
        },
    )

    entries = VectorIndexEntry.objects.filter(
        project=project, repository=repository
    ).order_by("file_path", "chunk_id")
    return {
        "repository_id": str(repository.id),
        "project_id": str(project.id),
        "tenant_id": str(project.organization_id),
        "total_chunks": len(chunks),
        "indexed_count": indexed_count,
        "skipped_count": skipped_count,
        "failed_count": entries.filter(indexing_status=IndexingStatus.FAILED).count(),
        "entries": entries,
    }


def get_repository_index_status(*, user, repository_id) -> dict:
    """Return vector indexing summary and entry list for an authorized repository."""
    repository = get_repository_for_user(
        user=user,
        repository_id=repository_id,
        minimum_role=OrganizationRole.VIEWER,
    )
    entries = VectorIndexEntry.objects.filter(
        project=repository.project, repository=repository
    ).order_by("file_path", "chunk_id")
    counts = {
        row["indexing_status"]: row["count"]
        for row in entries.values("indexing_status").annotate(count=Count("id"))
    }
    return {
        "repository_id": str(repository.id),
        "project_id": str(repository.project_id),
        "tenant_id": str(repository.project.organization_id),
        "total_entries": entries.count(),
        "indexed_count": counts.get(IndexingStatus.INDEXED, 0),
        "failed_count": counts.get(IndexingStatus.FAILED, 0),
        "pending_count": counts.get(IndexingStatus.PENDING, 0),
        "entries": entries,
    }
