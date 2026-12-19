"""End-to-end chunk embedding, Qdrant indexing, and failure tracking across repositories and external sources."""

import threading
from datetime import timedelta
from typing import Callable

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import close_old_connections, transaction
from django.db.models import Count
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework import status

from apps.ingestion.models import ConnectionStatus, Repository
from apps.ingestion.services.ingestion_service import (
    _update_repo_progress,
    get_repository_for_user,
    register_repository_job,
    unregister_repository_job,
)
from config.exceptions import ServiceError
from apps.knowledge_base.models import (
    CacheTier,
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


def _build_qdrant_extra_payload(
    chunk: DocumentChunk,
    default_source_type: str,
    *,
    store_content: bool | None = None,
    cache_tier: str = CacheTier.CORE,
) -> dict:
    meta = chunk.metadata or {}
    loc = chunk.source_location or {}
    permissions = meta.get("permissions") if isinstance(meta.get("permissions"), dict) else {}
    allowed_roles = permissions.get("allowed_roles") or list(_DEFAULT_ALLOWED_ROLES)
    include_content = (
        bool(getattr(settings, "QDRANT_STORE_CONTENT", False))
        if store_content is None
        else store_content
    )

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
        "cache_tier": str(meta.get("cache_tier") or cache_tier),
        "allowed_roles": allowed_roles,
    }
    if include_content:
        payload["content"] = chunk.content
    for key in (
        "branch",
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


def _bulk_upsert_vector_entries(
    *,
    project,
    repository,
    external_source,
    chunks: list[DocumentChunk],
    point_ids: list[str] | None,
    existing_entries: dict[str, VectorIndexEntry],
    default_source_type: str,
    provider_name: str,
    model_name: str,
    indexing_status: str,
    last_error: str,
    indexed_at,
    store_content: bool,
    cache_tier: str = CacheTier.CORE,
) -> None:
    """Bulk-create or bulk-update VectorIndexEntry records in minimal SQL queries."""
    to_create: list[VectorIndexEntry] = []
    to_update: list[VectorIndexEntry] = []
    tenant_id = str(project.organization_id)
    project_id_str = str(project.id)

    for idx, c in enumerate(chunks):
        pid = (
            point_ids[idx]
            if point_ids is not None
            else deterministic_point_id(tenant_id, project_id_str, c.chunk_id)
        )
        extra_payload = _build_qdrant_extra_payload(
            c,
            default_source_type,
            store_content=store_content,
            cache_tier=cache_tier,
        )
        resolved_tier = extra_payload["cache_tier"]
        existing = existing_entries.get(c.chunk_id)
        resolved_ext_source = external_source or c.external_source
        if existing is None:
            entry = VectorIndexEntry(
                project=project,
                chunk_id=c.chunk_id,
                repository=repository,
                external_source=resolved_ext_source,
                document_chunk=c,
                document_id=extra_payload["document_id"],
                qdrant_point_id=pid,
                source_type=extra_payload["source_type"],
                language=c.language,
                file_path=c.file_path,
                source_location=c.source_location,
                content_hash=c.content_hash,
                chunk_version=c.chunk_version,
                embedding_provider=provider_name,
                embedding_model=model_name,
                cache_tier=resolved_tier,
                last_accessed_at=indexed_at if resolved_tier == CacheTier.ON_DEMAND else None,
                access_count=1 if (resolved_tier == CacheTier.ON_DEMAND and indexed_at) else 0,
                indexing_status=indexing_status,
                last_error=last_error[:1000],
                indexed_at=indexed_at,
            )
            to_create.append(entry)
            existing_entries[c.chunk_id] = entry
        else:
            existing.repository = repository
            existing.external_source = resolved_ext_source
            existing.document_chunk = c
            existing.document_id = extra_payload["document_id"]
            existing.qdrant_point_id = pid
            existing.source_type = extra_payload["source_type"]
            existing.language = c.language
            existing.file_path = c.file_path
            existing.source_location = c.source_location
            existing.content_hash = c.content_hash
            existing.chunk_version = c.chunk_version
            existing.embedding_provider = provider_name
            existing.embedding_model = model_name
            existing.cache_tier = resolved_tier
            if resolved_tier == CacheTier.ON_DEMAND and indexed_at is not None:
                existing.last_accessed_at = indexed_at
            existing.indexing_status = indexing_status
            existing.last_error = last_error[:1000]
            existing.indexed_at = indexed_at
            to_update.append(existing)

    with transaction.atomic():
        if to_create:
            VectorIndexEntry.objects.bulk_create(to_create, batch_size=500)
        if to_update:
            VectorIndexEntry.objects.bulk_update(
                to_update,
                fields=[
                    "repository",
                    "external_source",
                    "document_chunk",
                    "document_id",
                    "qdrant_point_id",
                    "source_type",
                    "language",
                    "file_path",
                    "source_location",
                    "content_hash",
                    "chunk_version",
                    "embedding_provider",
                    "embedding_model",
                    "cache_tier",
                    "last_accessed_at",
                    "indexing_status",
                    "last_error",
                    "indexed_at",
                ],
                batch_size=500,
            )


def evict_stale_on_demand_vectors(
    *,
    project,
    incoming_count: int = 0,
    qdrant_service: QdrantService | None = None,
) -> dict:
    """Evict expired/LRU Tier-2 on_demand vectors from Qdrant while retaining core code pinned."""
    qdrant = qdrant_service or get_qdrant_service()
    tenant_id = str(project.organization_id)
    project_id_str = str(project.id)
    now = timezone.now()

    ttl_days = max(1, int(getattr(settings, "QDRANT_ON_DEMAND_TTL_DAYS", 14) or 14))
    max_on_demand = max(
        0, int(getattr(settings, "QDRANT_ON_DEMAND_MAX_CHUNKS", 2000) or 0)
    )
    mysql_ttl_days = max(
        ttl_days, int(getattr(settings, "QDRANT_ON_DEMAND_MYSQL_TTL_DAYS", 30) or 30)
    )

    active_qs = VectorIndexEntry.objects.filter(
        project=project,
        cache_tier=CacheTier.ON_DEMAND,
        indexing_status=IndexingStatus.INDEXED,
    ).annotate(
        effective_last_used=Coalesce("last_accessed_at", "indexed_at", "created_at")
    )

    ttl_cutoff = now - timedelta(days=ttl_days)
    expired_entries = list(active_qs.filter(effective_last_used__lt=ttl_cutoff))
    evict_ids = [e.id for e in expired_entries]
    evict_chunk_ids = [e.chunk_id for e in expired_entries]

    remaining_count = max(0, active_qs.count() - len(expired_entries))
    overflow = max(0, (remaining_count + max(0, incoming_count)) - max_on_demand)
    if overflow > 0:
        lru_entries = list(
            active_qs.exclude(id__in=evict_ids)
            .order_by("effective_last_used", "access_count", "created_at")[:overflow]
        )
        evict_ids.extend(e.id for e in lru_entries)
        evict_chunk_ids.extend(e.chunk_id for e in lru_entries)

    if evict_chunk_ids:
        qdrant.delete_chunks(
            tenant_id=tenant_id,
            project_id=project_id_str,
            chunk_ids=evict_chunk_ids,
        )
        VectorIndexEntry.objects.filter(id__in=evict_ids).update(
            indexing_status=IndexingStatus.EVICTED,
            last_error="",
            updated_at=now,
        )

    mysql_cutoff = now - timedelta(days=mysql_ttl_days)
    stale_ext_ids = list(
        VectorIndexEntry.objects.filter(
            project=project,
            cache_tier=CacheTier.ON_DEMAND,
            indexing_status=IndexingStatus.EVICTED,
            updated_at__lt=mysql_cutoff,
            external_source__external_id__startswith="ondemand:",
        )
        .values_list("external_source_id", flat=True)
        .distinct()
    )
    purged_sources = 0
    if stale_ext_ids:
        purged_sources, _ = ExternalSourceDocument.objects.filter(
            id__in=[sid for sid in stale_ext_ids if sid is not None]
        ).delete()

    return {
        "evicted_vectors": len(evict_chunk_ids),
        "purged_mysql_sources": purged_sources,
    }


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
    progress_callback: Callable[[int, int], None] | None = None,
    cache_tier: str = CacheTier.CORE,
) -> tuple[int, int]:
    """Shared idempotent embed + upsert + stale-cleanup loop for repo and external source chunks."""
    tenant_id = str(project.organization_id)
    project_id_str = str(project.id)
    store_content = bool(getattr(settings, "QDRANT_STORE_CONTENT", False))

    owns_embedder = embedding_service is None
    embedder = embedding_service or get_embedding_service()
    qdrant = qdrant_service or get_qdrant_service()

    try:
        qdrant.ensure_collection(allow_create=allow_create_collection)
    except Exception as exc:
        if owns_embedder and hasattr(embedder.dense_provider, "close"):
            embedder.dense_provider.close()
        raise _map_vector_error(exc) from exc

    provider_name = getattr(embedder.dense_provider, "provider_name", settings.EMBEDDING_PROVIDER)
    model_name = getattr(embedder.dense_provider, "model_name", settings.EMBEDDING_MODEL)
    provider_batch = max(1, getattr(embedder.dense_provider, "batch_size", 100))
    upsert_batch_size = max(
        provider_batch,
        int(getattr(settings, "QDRANT_UPSERT_BATCH_SIZE", 256) or 256),
    )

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
            for cid in stale_chunk_ids:
                existing_entries.pop(cid, None)
        except Exception as exc:
            if owns_embedder and hasattr(embedder.dense_provider, "close"):
                embedder.dense_provider.close()
            raise _map_vector_error(exc) from exc

    # Strip any legacy duplicated 'content' payload from existing Qdrant points to reclaim space.
    if not store_content and existing_entries:
        try:
            qdrant.delete_payload_keys(
                tenant_id=tenant_id,
                project_id=project_id_str,
                keys=["content"],
            )
        except Exception:
            # Non-fatal if an in-memory client mock does not support delete_payload.
            pass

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

    if cache_tier == CacheTier.ON_DEMAND and to_index:
        try:
            evict_stale_on_demand_vectors(
                project=project,
                incoming_count=len(to_index),
                qdrant_service=qdrant,
            )
        except Exception as exc:
            if owns_embedder and hasattr(embedder.dense_provider, "close"):
                embedder.dense_provider.close()
            raise _map_vector_error(exc) from exc

    indexed_count = 0
    total_chunks = len(chunks)
    if progress_callback is not None:
        progress_callback(skipped_count, total_chunks)

    try:
        for start in range(0, len(to_index), upsert_batch_size):
            batch = to_index[start : start + upsert_batch_size]
            texts = [c.content for c in batch]

            try:
                embeddings = embedder.embed_documents(texts)
                records = []
                for c, emb in zip(batch, embeddings, strict=True):
                    extra_payload = _build_qdrant_extra_payload(
                        c,
                        default_source_type,
                        store_content=store_content,
                        cache_tier=cache_tier,
                    )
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
                _bulk_upsert_vector_entries(
                    project=project,
                    repository=repository,
                    external_source=external_source,
                    chunks=batch,
                    point_ids=None,
                    existing_entries=existing_entries,
                    default_source_type=default_source_type,
                    provider_name=provider_name,
                    model_name=model_name,
                    indexing_status=IndexingStatus.FAILED,
                    last_error=str(exc),
                    indexed_at=None,
                    store_content=store_content,
                    cache_tier=cache_tier,
                )
                raise _map_vector_error(exc) from exc

            now = timezone.now()
            _bulk_upsert_vector_entries(
                project=project,
                repository=repository,
                external_source=external_source,
                chunks=batch,
                point_ids=point_ids,
                existing_entries=existing_entries,
                default_source_type=default_source_type,
                provider_name=provider_name,
                model_name=model_name,
                indexing_status=IndexingStatus.INDEXED,
                last_error="",
                indexed_at=now,
                store_content=store_content,
                cache_tier=cache_tier,
            )
            indexed_count += len(batch)
            if progress_callback is not None:
                progress_callback(skipped_count + indexed_count, total_chunks)
    finally:
        if owns_embedder and hasattr(embedder.dense_provider, "close"):
            embedder.dense_provider.close()

    return indexed_count, skipped_count


def index_repository_chunks(
    *,
    user,
    repository_id,
    storage: StorageBackend | None = None,
    embedding_service: EmbeddingService | None = None,
    qdrant_service: QdrantService | None = None,
    allow_create_collection: bool = False,
    progress_callback: Callable[[int, int], None] | None = None,
) -> dict:
    """Embed and index all DocumentChunks for an authorized repository into Qdrant."""
    repository = get_repository_for_user(
        user=user,
        repository_id=repository_id,
        minimum_role=OrganizationRole.MEMBER,
    )
    project = repository.project

    code_chunks = chunk_repository_documents(
        user=user,
        repository_id=repository_id,
        storage=storage,
    )
    from apps.knowledge_base.services.multi_source_service import (
        rechunk_missing_repository_external_sources,
    )

    rechunk_missing_repository_external_sources(repository)
    ext_chunks = list(
        DocumentChunk.objects.filter(
            repository_id=repository_id,
            external_source__isnull=False,
        )
        .exclude(external_source__external_id__startswith="ondemand:")
        .select_related("external_source")
        .order_by("file_path", "start_line")
    )
    chunks = [*code_chunks, *ext_chunks]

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
            progress_callback=progress_callback,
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
    failed_count = entries.filter(indexing_status=IndexingStatus.FAILED).count()
    if failed_count == 0 and repository.connection_status == ConnectionStatus.FAILED:
        Repository.objects.filter(pk=repository.id).update(
            connection_status=ConnectionStatus.SYNCED,
            last_error="",
            updated_at=timezone.now(),
        )
    return {
        "repository_id": str(repository.id),
        "project_id": str(project.id),
        "tenant_id": str(project.organization_id),
        "total_chunks": len(chunks),
        "indexed_count": indexed_count,
        "skipped_count": skipped_count,
        "failed_count": failed_count,
        "entries": entries,
    }


def get_repository_index_status(*, user, repository_id) -> dict:
    """Return vector indexing summary and entry list for an authorized repository."""
    repository = get_repository_for_user(
        user=user,
        repository_id=repository_id,
        minimum_role=OrganizationRole.VIEWER,
    )
    base_qs = VectorIndexEntry.objects.filter(
        project=repository.project, repository=repository
    )
    counts = {
        row["indexing_status"]: row["count"]
        for row in base_qs.order_by()
        .values("indexing_status")
        .annotate(count=Count("id"))
    }
    total_entries = sum(counts.values())
    return {
        "repository_id": str(repository.id),
        "project_id": str(repository.project_id),
        "tenant_id": str(repository.project.organization_id),
        "total_entries": total_entries,
        "indexed_count": counts.get(IndexingStatus.INDEXED, 0),
        "failed_count": counts.get(IndexingStatus.FAILED, 0),
        "pending_count": counts.get(IndexingStatus.PENDING, 0),
        "evicted_count": counts.get(IndexingStatus.EVICTED, 0),
        "on_demand_count": base_qs.filter(
            cache_tier=CacheTier.ON_DEMAND,
            indexing_status=IndexingStatus.INDEXED,
        ).count(),
        "entries": base_qs.order_by("file_path", "chunk_id"),
    }


def _run_background_index_worker(*, repository_id, user_id) -> None:
    """Execute repository chunking + Qdrant indexing asynchronously and track progress."""
    User = get_user_model()
    try:
        close_old_connections()
        repository = Repository.objects.select_related(
            "project", "project__organization"
        ).get(pk=repository_id)
        user = User.objects.get(pk=user_id)

        def _on_progress(done: int, total: int) -> None:
            _update_repo_progress(
                repository,
                stage="indexing_vectors",
                message=f"Indexing chunks into Qdrant ({done} / {total})...",
                chunks_generated=total,
                chunks_indexed=done,
                chunks_total=total,
            )

        res = index_repository_chunks(
            user=user,
            repository_id=repository_id,
            progress_callback=_on_progress,
        )
        has_failures = res["failed_count"] > 0
        failed_suffix = f", {res['failed_count']} failed" if has_failures else ""
        Repository.objects.filter(pk=repository_id).update(
            connection_status=(
                ConnectionStatus.FAILED if has_failures else ConnectionStatus.SYNCED
            ),
            last_error=(
                f"Vector indexing completed with {res['failed_count']} failed chunks."
                if has_failures
                else ""
            ),
            sync_progress={
                "stage": "failed" if has_failures else "completed",
                "message": (
                    f"Indexed {res['indexed_count']} chunks to Qdrant "
                    f"({res['skipped_count']} unchanged skipped{failed_suffix})."
                ),
                "chunks_generated": res["total_chunks"],
                "chunks_indexed": res["total_chunks"] - res["failed_count"],
                "chunks_total": res["total_chunks"],
                "updated_at": timezone.now().isoformat(),
            },
            updated_at=timezone.now(),
        )
        try:
            from apps.knowledge_graph.services.graph_builder import build_project_knowledge_graph

            build_project_knowledge_graph(user=user, project_id=repository.project_id)
        except Exception:
            pass
    except ServiceError as exc:
        Repository.objects.filter(pk=repository_id).update(
            last_error=f"Vector indexing failed: {exc.detail}"[:1000],
            sync_progress={
                "stage": "failed",
                "message": f"Vector indexing failed: {exc.detail}"[:500],
                "updated_at": timezone.now().isoformat(),
            },
            updated_at=timezone.now(),
        )
    except Exception:
        Repository.objects.filter(pk=repository_id).update(
            last_error="Background vector indexing failed unexpectedly.",
            sync_progress={
                "stage": "failed",
                "message": "Background vector indexing failed unexpectedly.",
                "updated_at": timezone.now().isoformat(),
            },
            updated_at=timezone.now(),
        )
    finally:
        unregister_repository_job(repository_id)
        close_old_connections()


def start_background_index_repository(*, user, repository_id) -> dict:
    """Queue an asynchronous vector indexing run and return immediate indexing status."""
    repository = get_repository_for_user(
        user=user,
        repository_id=repository_id,
        minimum_role=OrganizationRole.MEMBER,
    )
    if not register_repository_job(repository.id, "index"):
        raise ServiceError(
            message="A background sync or indexing job is already running for this repository.",
            code="indexing_already_in_progress",
            status_code=status.HTTP_409_CONFLICT,
        )

    total_chunks = DocumentChunk.objects.filter(repository=repository).count()
    _update_repo_progress(
        repository,
        stage="indexing_vectors",
        message=f"Starting vector indexing ({total_chunks} chunks)...",
        chunks_generated=total_chunks,
        chunks_indexed=0,
        chunks_total=total_chunks,
    )

    thread = threading.Thread(
        target=_run_background_index_worker,
        kwargs={"repository_id": repository.id, "user_id": user.id},
        name=f"repo-index-{repository.id}",
        daemon=True,
    )
    thread.start()
    status_info = get_repository_index_status(user=user, repository_id=repository_id)
    status_info["background"] = True
    status_info["sync_progress"] = repository.sync_progress
    return status_info
