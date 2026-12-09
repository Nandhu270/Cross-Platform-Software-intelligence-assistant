"""Qdrant vector database service targeting the existing multi-tenant collection."""

import uuid
from dataclasses import dataclass, field

from django.conf import settings
from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import UnexpectedResponse

from apps.knowledge_base.services.sparse_encoder import SparseVectorData


class QdrantServiceError(Exception):
    """Base error for Qdrant operations."""


class QdrantConfigError(QdrantServiceError):
    """Raised when Qdrant settings or collection configuration are invalid."""


class QdrantAuthError(QdrantServiceError):
    """Raised when Qdrant rejects authentication or permissions (401/403)."""


class QdrantCollectionMismatchError(QdrantServiceError):
    """Raised when the existing Qdrant collection configuration mismatches expected schema."""


@dataclass(frozen=True)
class VectorChunkRecord:
    """Canonical chunk payload and named vectors to persist in Qdrant."""

    tenant_id: str
    project_id: str
    chunk_id: str
    dense_vector: list[float]
    sparse_vector: SparseVectorData
    source_type: str = "github"
    language: str = "unknown"
    file_path: str = ""
    extra_payload: dict = field(default_factory=dict)


def deterministic_point_id(tenant_id: str, project_id: str, chunk_id: str) -> str:
    """Derive a deterministic UUID point ID scoped to tenant, project, and chunk."""
    if not tenant_id or not project_id or not chunk_id:
        raise ValueError("tenant_id, project_id, and chunk_id are required.")
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{tenant_id}:{project_id}:{chunk_id}"))


class QdrantService:
    """Encapsulates all Qdrant collection verification, upsert, delete, and search operations."""

    def __init__(
        self,
        *,
        url: str = "",
        api_key: str = "",
        collection_name: str = "gridlink",
        dense_vector_name: str = "bge_m3_dense",
        sparse_vector_name: str = "bge_m3_sparse",
        dense_dim: int = 1024,
        client: QdrantClient | None = None,
    ):
        self.url = (url or "").strip().rstrip("/")
        self.api_key = (api_key or "").strip()
        self.collection_name = (collection_name or "").strip()
        self.dense_vector_name = dense_vector_name
        self.sparse_vector_name = sparse_vector_name
        self.dense_dim = dense_dim
        self._client = client

    def _get_client(self) -> QdrantClient:
        if self._client is not None:
            return self._client
        if not self.url:
            raise QdrantConfigError("QDRANT_URL is not configured.")
        if not self.collection_name:
            raise QdrantConfigError("QDRANT_COLLECTION_NAME is not configured.")
        self._client = QdrantClient(
            url=self.url,
            api_key=self.api_key or None,
            timeout=20,
        )
        return self._client

    def _handle_exception(self, exc: Exception, action: str) -> QdrantServiceError:
        if isinstance(exc, QdrantServiceError):
            return exc
        if isinstance(exc, UnexpectedResponse):
            status_code = getattr(exc, "status_code", None)
            if status_code in {401, 403}:
                return QdrantAuthError(
                    f"Qdrant rejected credentials or permissions during {action} (HTTP {status_code})."
                )
            return QdrantServiceError(
                f"Qdrant API error during {action} (HTTP {status_code}): {exc}"
            )
        msg = str(exc)
        if "403" in msg or "forbidden" in msg.lower() or "401" in msg:
            return QdrantAuthError(
                f"Qdrant rejected credentials or permissions during {action}: {msg}"
            )
        return QdrantServiceError(f"Qdrant operation '{action}' failed: {msg}")

    def build_tenant_filter(
        self,
        *,
        tenant_id: str,
        project_id: str,
        metadata_filters: dict | None = None,
    ) -> models.Filter:
        """Build a strict server-side filter enforcing exact tenant_id and project_id match."""
        clean_tenant = str(tenant_id or "").strip()
        clean_project = str(project_id or "").strip()
        if not clean_tenant or not clean_project:
            raise ValueError(
                "Both tenant_id and project_id are mandatory for Qdrant operations."
            )

        conditions: list[models.FieldCondition] = [
            models.FieldCondition(
                key="tenant_id", match=models.MatchValue(value=clean_tenant)
            ),
            models.FieldCondition(
                key="project_id", match=models.MatchValue(value=clean_project)
            ),
        ]

        if metadata_filters:
            for key in ("source_type", "language", "file_path", "chunk_id"):
                val = metadata_filters.get(key)
                if val is not None and str(val).strip():
                    conditions.append(
                        models.FieldCondition(
                            key=key,
                            match=models.MatchValue(value=str(val).strip()),
                        )
                    )

        return models.Filter(must=conditions)

    def verify_collection_config(self) -> dict:
        """Connect to the existing collection and verify dense/sparse/payload configuration."""
        try:
            client = self._get_client()
            info = client.get_collection(collection_name=self.collection_name)
        except Exception as exc:
            raise self._handle_exception(exc, "verify_collection_config") from exc

        params = info.config.params
        mismatches: list[str] = []

        # 1. Verify named dense vector (bge_m3_dense: 1024, Cosine, float32, on_disk=True)
        vectors_cfg = params.vectors
        dense_cfg = (
            vectors_cfg.get(self.dense_vector_name)
            if isinstance(vectors_cfg, dict)
            else None
        )
        if dense_cfg is None:
            mismatches.append(
                f"Missing dense vector '{self.dense_vector_name}' in collection '{self.collection_name}'."
            )
        else:
            if dense_cfg.size != self.dense_dim:
                mismatches.append(
                    f"Dense vector '{self.dense_vector_name}' size is {dense_cfg.size}, expected {self.dense_dim}."
                )
            if dense_cfg.distance != models.Distance.COSINE:
                mismatches.append(
                    f"Dense vector distance is {dense_cfg.distance}, expected Cosine."
                )
            if dense_cfg.datatype and dense_cfg.datatype != models.Datatype.FLOAT32:
                mismatches.append(
                    f"Dense vector datatype is {dense_cfg.datatype}, expected float32."
                )
            if dense_cfg.on_disk is False:
                mismatches.append("Dense vector on_disk is False, expected True.")

            hnsw = dense_cfg.hnsw_config or info.config.hnsw_config
            if hnsw is not None:
                if hnsw.m is not None and hnsw.m != 0:
                    mismatches.append(f"HNSW m is {hnsw.m}, expected 0.")
                if hnsw.payload_m is not None and hnsw.payload_m != 24:
                    mismatches.append(
                        f"HNSW payload_m is {hnsw.payload_m}, expected 24."
                    )
                if hnsw.ef_construct is not None and hnsw.ef_construct != 256:
                    mismatches.append(
                        f"HNSW ef_construct is {hnsw.ef_construct}, expected 256."
                    )

        # 2. Verify named sparse vector (bge_m3_sparse: on_disk=True)
        sparse_cfg_map = params.sparse_vectors
        sparse_cfg = (
            sparse_cfg_map.get(self.sparse_vector_name)
            if isinstance(sparse_cfg_map, dict)
            else None
        )
        if sparse_cfg is None:
            mismatches.append(
                f"Missing sparse vector '{self.sparse_vector_name}' in collection '{self.collection_name}'."
            )
        elif sparse_cfg.index is not None and sparse_cfg.index.on_disk is False:
            mismatches.append("Sparse vector index on_disk is False, expected True.")

        # 3. Verify payload indexes (tenant_id & project_id)
        payload_schema = info.payload_schema or {}
        tenant_idx = payload_schema.get("tenant_id")
        project_idx = payload_schema.get("project_id")
        if tenant_idx is None:
            mismatches.append("Missing payload index for 'tenant_id'.")
        elif tenant_idx.data_type != models.PayloadSchemaType.KEYWORD:
            mismatches.append(
                f"tenant_id index type is {tenant_idx.data_type}, expected keyword."
            )

        if project_idx is None:
            mismatches.append("Missing payload index for 'project_id'.")
        elif project_idx.data_type != models.PayloadSchemaType.KEYWORD:
            mismatches.append(
                f"project_id index type is {project_idx.data_type}, expected keyword."
            )

        if mismatches:
            raise QdrantCollectionMismatchError("; ".join(mismatches))

        return {
            "ok": True,
            "collection_name": self.collection_name,
            "status": str(info.status),
            "points_count": info.points_count,
            "dense_vector": self.dense_vector_name,
            "sparse_vector": self.sparse_vector_name,
            "payload_indexes": list(payload_schema.keys()),
        }

    def upsert_chunks(self, records: list[VectorChunkRecord]) -> list[str]:
        """Insert or update chunk vectors and metadata in the existing collection."""
        if not records:
            return []

        points: list[models.PointStruct] = []
        point_ids: list[str] = []

        for rec in records:
            if len(rec.dense_vector) != self.dense_dim:
                raise QdrantServiceError(
                    f"Dense vector dimension {len(rec.dense_vector)} != {self.dense_dim}."
                )
            pid = deterministic_point_id(rec.tenant_id, rec.project_id, rec.chunk_id)
            payload = {
                **rec.extra_payload,
                "tenant_id": str(rec.tenant_id),
                "project_id": str(rec.project_id),
                "chunk_id": str(rec.chunk_id),
                "source_type": rec.source_type,
                "language": rec.language,
                "file_path": rec.file_path,
            }
            vector = {
                self.dense_vector_name: rec.dense_vector,
                self.sparse_vector_name: models.SparseVector(
                    indices=rec.sparse_vector.indices,
                    values=rec.sparse_vector.values,
                ),
            }
            points.append(models.PointStruct(id=pid, vector=vector, payload=payload))
            point_ids.append(pid)

        try:
            self._get_client().upsert(
                collection_name=self.collection_name,
                points=points,
                wait=True,
            )
        except Exception as exc:
            raise self._handle_exception(exc, "upsert_chunks") from exc

        return point_ids

    def update_chunk_vectors(self, records: list[VectorChunkRecord]) -> list[str]:
        """Update existing vectors and metadata payloads idempotently."""
        return self.upsert_chunks(records)

    def retrieve_chunks(
        self,
        *,
        tenant_id: str,
        project_id: str,
        limit: int = 50,
        metadata_filters: dict | None = None,
    ) -> list[dict]:
        """Retrieve stored chunk payloads strictly scoped to tenant_id and project_id."""
        tenant_filter = self.build_tenant_filter(
            tenant_id=tenant_id,
            project_id=project_id,
            metadata_filters=metadata_filters,
        )
        try:
            records, _ = self._get_client().scroll(
                collection_name=self.collection_name,
                scroll_filter=tenant_filter,
                limit=limit,
                with_payload=True,
                with_vectors=False,
            )
        except Exception as exc:
            raise self._handle_exception(exc, "retrieve_chunks") from exc

        return [
            {"id": str(point.id), "payload": point.payload or {}} for point in records
        ]

    def delete_chunks(
        self, *, tenant_id: str, project_id: str, chunk_ids: list[str]
    ) -> None:
        """Delete chunks scoped strictly to tenant_id and project_id using deterministic point IDs."""
        if not chunk_ids:
            return
        self.build_tenant_filter(tenant_id=tenant_id, project_id=project_id)
        point_ids = [
            deterministic_point_id(tenant_id, project_id, str(cid))
            for cid in chunk_ids
        ]
        try:
            self._get_client().delete(
                collection_name=self.collection_name,
                points_selector=models.PointIdsList(points=point_ids),
                wait=True,
            )
        except Exception as exc:
            raise self._handle_exception(exc, "delete_chunks") from exc

    def delete_by_filter(
        self,
        *,
        tenant_id: str,
        project_id: str,
        metadata_filters: dict | None = None,
    ) -> None:
        """Delete outdated chunks within a tenant and project, matching optional metadata locally."""
        tenant_filter = self.build_tenant_filter(
            tenant_id=tenant_id,
            project_id=project_id,
        )
        try:
            client = self._get_client()
            if not metadata_filters:
                client.delete(
                    collection_name=self.collection_name,
                    points_selector=models.FilterSelector(filter=tenant_filter),
                    wait=True,
                )
                return

            matching_ids: list[str] = []
            offset = None
            while True:
                records, next_offset = client.scroll(
                    collection_name=self.collection_name,
                    scroll_filter=tenant_filter,
                    limit=250,
                    offset=offset,
                    with_payload=True,
                    with_vectors=False,
                )
                for point in records:
                    payload = point.payload or {}
                    if all(
                        str(payload.get(k, "")) == str(v)
                        for k, v in metadata_filters.items()
                        if v is not None and str(v).strip()
                    ):
                        matching_ids.append(point.id)
                if next_offset is None or not records:
                    break
                offset = next_offset

            if matching_ids:
                client.delete(
                    collection_name=self.collection_name,
                    points_selector=models.PointIdsList(points=matching_ids),
                    wait=True,
                )
        except Exception as exc:
            raise self._handle_exception(exc, "delete_by_filter") from exc

    def search_dense(
        self,
        *,
        tenant_id: str,
        project_id: str,
        query_dense: list[float],
        limit: int = 10,
        metadata_filters: dict | None = None,
    ) -> list[dict]:
        """Run dense vector similarity search with mandatory tenant/project filters."""
        tenant_filter = self.build_tenant_filter(
            tenant_id=tenant_id,
            project_id=project_id,
            metadata_filters=metadata_filters,
        )
        try:
            response = self._get_client().query_points(
                collection_name=self.collection_name,
                query=query_dense,
                using=self.dense_vector_name,
                query_filter=tenant_filter,
                limit=limit,
                with_payload=True,
            )
        except Exception as exc:
            raise self._handle_exception(exc, "search_dense") from exc

        return self._format_points(response.points)

    def search_sparse(
        self,
        *,
        tenant_id: str,
        project_id: str,
        query_sparse: SparseVectorData,
        limit: int = 10,
        metadata_filters: dict | None = None,
    ) -> list[dict]:
        """Run sparse lexical search with mandatory tenant/project filters."""
        tenant_filter = self.build_tenant_filter(
            tenant_id=tenant_id,
            project_id=project_id,
            metadata_filters=metadata_filters,
        )
        if not query_sparse.indices:
            return []
        try:
            response = self._get_client().query_points(
                collection_name=self.collection_name,
                query=models.SparseVector(
                    indices=query_sparse.indices,
                    values=query_sparse.values,
                ),
                using=self.sparse_vector_name,
                query_filter=tenant_filter,
                limit=limit,
                with_payload=True,
            )
        except Exception as exc:
            raise self._handle_exception(exc, "search_sparse") from exc

        return self._format_points(response.points)

    def search_hybrid(
        self,
        *,
        tenant_id: str,
        project_id: str,
        query_dense: list[float],
        query_sparse: SparseVectorData,
        limit: int = 10,
        prefetch_limit: int = 20,
        metadata_filters: dict | None = None,
    ) -> list[dict]:
        """Run RRF hybrid dense + sparse search with mandatory tenant/project filters."""
        tenant_filter = self.build_tenant_filter(
            tenant_id=tenant_id,
            project_id=project_id,
            metadata_filters=metadata_filters,
        )
        if not query_sparse.indices:
            return self.search_dense(
                tenant_id=tenant_id,
                project_id=project_id,
                query_dense=query_dense,
                limit=limit,
                metadata_filters=metadata_filters,
            )

        effective_prefetch = max(limit, prefetch_limit)
        try:
            response = self._get_client().query_points(
                collection_name=self.collection_name,
                prefetch=[
                    models.Prefetch(
                        query=query_dense,
                        using=self.dense_vector_name,
                        filter=tenant_filter,
                        limit=effective_prefetch,
                    ),
                    models.Prefetch(
                        query=models.SparseVector(
                            indices=query_sparse.indices,
                            values=query_sparse.values,
                        ),
                        using=self.sparse_vector_name,
                        filter=tenant_filter,
                        limit=effective_prefetch,
                    ),
                ],
                query=models.FusionQuery(fusion=models.Fusion.RRF),
                query_filter=tenant_filter,
                limit=limit,
                with_payload=True,
            )
        except Exception as exc:
            raise self._handle_exception(exc, "search_hybrid") from exc

        return self._format_points(response.points)

    @staticmethod
    def _format_points(points) -> list[dict]:
        return [
            {
                "id": str(point.id),
                "score": float(point.score) if point.score is not None else 0.0,
                "payload": point.payload or {},
            }
            for point in points
        ]


def get_qdrant_service() -> QdrantService:
    """Build QdrantService from Django environment settings."""
    return QdrantService(
        url=settings.QDRANT_URL,
        api_key=settings.QDRANT_API_KEY,
        collection_name=settings.QDRANT_COLLECTION_NAME,
        dense_vector_name=settings.QDRANT_DENSE_VECTOR_NAME,
        sparse_vector_name=settings.QDRANT_SPARSE_VECTOR_NAME,
        dense_dim=settings.QDRANT_DENSE_DIM,
    )
