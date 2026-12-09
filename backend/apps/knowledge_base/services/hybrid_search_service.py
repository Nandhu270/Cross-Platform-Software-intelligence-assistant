"""Multi-tenant hybrid search and vector indexing orchestration service."""

import hashlib

from django.db import transaction
from rest_framework import status

from apps.knowledge_base.models import VectorIndexEntry
from apps.knowledge_base.services.cloudflare_provider import (
    EmbeddingAuthError,
    EmbeddingConfigError,
    EmbeddingError,
    EmbeddingRateLimitError,
)
from apps.knowledge_base.services.embedding_service import (
    EmbeddingService,
    get_embedding_service,
)
from apps.knowledge_base.services.qdrant_service import (
    QdrantAuthError,
    QdrantCollectionMismatchError,
    QdrantConfigError,
    QdrantService,
    QdrantServiceError,
    VectorChunkRecord,
    deterministic_point_id,
    get_qdrant_service,
)
from apps.organizations.models import OrganizationRole
from apps.organizations.permissions import resolve_organization_membership
from apps.projects.services.project_service import get_project_for_user
from config.exceptions import ServiceError


def _map_vector_error(exc: Exception) -> ServiceError:
    if isinstance(exc, (EmbeddingConfigError, QdrantConfigError)):
        return ServiceError(
            message=str(exc),
            code="knowledge_base_not_configured",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    if isinstance(exc, (EmbeddingAuthError, QdrantAuthError)):
        return ServiceError(
            message=str(exc),
            code="vector_provider_unauthorized",
            status_code=status.HTTP_502_BAD_GATEWAY,
        )
    if isinstance(exc, EmbeddingRateLimitError):
        return ServiceError(
            message=str(exc),
            code="embedding_rate_limited",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
    if isinstance(exc, QdrantCollectionMismatchError):
        return ServiceError(
            message=str(exc),
            code="qdrant_collection_mismatch",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
    if isinstance(exc, (EmbeddingError, QdrantServiceError)):
        return ServiceError(
            message=str(exc),
            code="knowledge_base_error",
            status_code=status.HTTP_502_BAD_GATEWAY,
        )
    return ServiceError(
        message="Unexpected knowledge base error.",
        code="knowledge_base_error",
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


def check_knowledge_base_health(
    *, qdrant_service: QdrantService | None = None
) -> dict:
    """Verify Qdrant collection configuration and embedding provider settings."""
    service = qdrant_service or get_qdrant_service()
    try:
        qdrant_info = service.verify_collection_config()
    except Exception as exc:
        raise _map_vector_error(exc) from exc

    return {
        "qdrant": qdrant_info,
        "embedding": {
            "provider": "cloudflare",
        },
    }


def index_project_chunks(
    *,
    user,
    project_id,
    chunks: list[dict],
    embedding_service: EmbeddingService | None = None,
    qdrant_service: QdrantService | None = None,
) -> list[dict]:
    """Embed and upsert chunks scoped to the authenticated user's authorized project."""
    project = get_project_for_user(user=user, project_id=project_id)
    resolve_organization_membership(
        user=user,
        organization_id=project.organization_id,
        minimum_role=OrganizationRole.MEMBER,
    )

    tenant_id = str(project.organization_id)
    project_id_str = str(project.id)
    embedder = embedding_service or get_embedding_service()
    qdrant = qdrant_service or get_qdrant_service()

    texts = [chunk["content"] for chunk in chunks]
    try:
        embeddings = embedder.embed_documents(texts)
        records = [
            VectorChunkRecord(
                tenant_id=tenant_id,
                project_id=project_id_str,
                chunk_id=chunk["chunk_id"],
                dense_vector=emb.dense,
                sparse_vector=emb.sparse,
                source_type=chunk.get("source_type", "github"),
                language=chunk.get("language", "unknown"),
                file_path=chunk.get("file_path", ""),
                extra_payload={"content": chunk["content"]},
            )
            for chunk, emb in zip(chunks, embeddings, strict=True)
        ]
        point_ids = qdrant.upsert_chunks(records)
    except Exception as exc:
        raise _map_vector_error(exc) from exc

    with transaction.atomic():
        for chunk, point_id in zip(chunks, point_ids, strict=True):
            content_hash = hashlib.sha256(chunk["content"].encode("utf-8")).hexdigest()
            VectorIndexEntry.objects.update_or_create(
                project=project,
                chunk_id=chunk["chunk_id"],
                defaults={
                    "qdrant_point_id": point_id,
                    "source_type": chunk.get("source_type", "github"),
                    "language": chunk.get("language", "unknown"),
                    "file_path": chunk.get("file_path", ""),
                    "content_hash": content_hash,
                },
            )

    return [
        {
            "chunk_id": chunk["chunk_id"],
            "point_id": point_id,
            "tenant_id": tenant_id,
            "project_id": project_id_str,
        }
        for chunk, point_id in zip(chunks, point_ids, strict=True)
    ]


def delete_project_chunks(
    *,
    user,
    project_id,
    chunk_ids: list[str] | None = None,
    file_path: str | None = None,
    qdrant_service: QdrantService | None = None,
) -> None:
    """Delete outdated chunk vectors scoped strictly to the authorized project."""
    project = get_project_for_user(user=user, project_id=project_id)
    resolve_organization_membership(
        user=user,
        organization_id=project.organization_id,
        minimum_role=OrganizationRole.MEMBER,
    )

    tenant_id = str(project.organization_id)
    project_id_str = str(project.id)
    qdrant = qdrant_service or get_qdrant_service()

    try:
        if chunk_ids:
            qdrant.delete_chunks(
                tenant_id=tenant_id,
                project_id=project_id_str,
                chunk_ids=chunk_ids,
            )
            VectorIndexEntry.objects.filter(
                project=project, chunk_id__in=chunk_ids
            ).delete()
        elif file_path:
            qdrant.delete_by_filter(
                tenant_id=tenant_id,
                project_id=project_id_str,
                metadata_filters={"file_path": file_path},
            )
            VectorIndexEntry.objects.filter(
                project=project, file_path=file_path
            ).delete()
    except Exception as exc:
        raise _map_vector_error(exc) from exc


def search_project_knowledge(
    *,
    user,
    project_id,
    query: str,
    mode: str = "hybrid",
    limit: int = 10,
    metadata_filters: dict | None = None,
    embedding_service: EmbeddingService | None = None,
    qdrant_service: QdrantService | None = None,
) -> list[dict]:
    """Perform tenant- and project-isolated dense, sparse, or hybrid search."""
    project = get_project_for_user(user=user, project_id=project_id)
    tenant_id = str(project.organization_id)
    project_id_str = str(project.id)

    embedder = embedding_service or get_embedding_service()
    qdrant = qdrant_service or get_qdrant_service()

    try:
        if mode == "sparse":
            query_sparse = embedder.sparse_encoder.encode(query)
            return qdrant.search_sparse(
                tenant_id=tenant_id,
                project_id=project_id_str,
                query_sparse=query_sparse,
                limit=limit,
                metadata_filters=metadata_filters,
            )

        query_emb = embedder.embed_query(query)
        if mode == "dense":
            return qdrant.search_dense(
                tenant_id=tenant_id,
                project_id=project_id_str,
                query_dense=query_emb.dense,
                limit=limit,
                metadata_filters=metadata_filters,
            )

        return qdrant.search_hybrid(
            tenant_id=tenant_id,
            project_id=project_id_str,
            query_dense=query_emb.dense,
            query_sparse=query_emb.sparse,
            limit=limit,
            metadata_filters=metadata_filters,
        )
    except Exception as exc:
        raise _map_vector_error(exc) from exc
