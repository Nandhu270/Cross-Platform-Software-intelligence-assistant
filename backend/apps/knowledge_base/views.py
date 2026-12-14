"""API controllers for Qdrant health verification, chunk indexing, and hybrid search."""

import base64
import json

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.knowledge_base.serializers import (
    ChunkDeleteSerializer,
    ChunkUpsertBatchSerializer,
    DocumentChunkSerializer,
    ExternalSourceDocumentSerializer,
    ExternalSourceIngestSerializer,
    HybridSearchSerializer,
    VectorIndexEntrySerializer,
)
from apps.knowledge_base.services.multi_source_service import (
    delete_project_external_source,
    index_project_external_source,
    ingest_external_source,
    list_project_external_sources,
)
from apps.knowledge_base.services.chunking_service import (
    chunk_repository_documents,
    list_repository_chunks,
)
from apps.knowledge_base.services.hybrid_search_service import (
    check_knowledge_base_health,
    delete_project_chunks,
    index_project_chunks,
    search_project_knowledge,
)
from apps.knowledge_base.services.indexing_service import (
    get_repository_index_status,
    index_repository_chunks,
    start_background_index_repository,
)


class KnowledgeBaseHealthView(APIView):
    """Handle GET /api/knowledge-base/health/."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        health = check_knowledge_base_health()
        return Response(health, status=status.HTTP_200_OK)


class ProjectChunkUpsertDeleteView(APIView):
    """Handle POST and DELETE /api/knowledge-base/projects/<project_id>/chunks/."""

    permission_classes = [IsAuthenticated]

    def post(self, request, project_id):
        serializer = ChunkUpsertBatchSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        indexed = index_project_chunks(
            user=request.user,
            project_id=project_id,
            chunks=serializer.validated_data["chunks"],
        )
        return Response({"indexed": indexed}, status=status.HTTP_201_CREATED)

    def delete(self, request, project_id):
        serializer = ChunkDeleteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        delete_project_chunks(
            user=request.user,
            project_id=project_id,
            chunk_ids=data.get("chunk_ids"),
            file_path=data.get("file_path"),
        )
        return Response(
            {"detail": "Chunks deleted from vector store."},
            status=status.HTTP_200_OK,
        )


class ProjectHybridSearchView(APIView):
    """Handle POST /api/knowledge-base/projects/<project_id>/search/."""

    permission_classes = [IsAuthenticated]

    def post(self, request, project_id):
        serializer = HybridSearchSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        metadata_filters = {
            k: data[k]
            for k in ("source_type", "document_type", "language", "file_path")
            if data.get(k)
        }
        results = search_project_knowledge(
            user=request.user,
            project_id=project_id,
            query=data["query"],
            mode=data["mode"],
            limit=data["limit"],
            metadata_filters=metadata_filters,
        )
        return Response(
            {"results": results, "mode": data["mode"]},
            status=status.HTTP_200_OK,
        )


class RepositoryChunkGenerateView(APIView):
    """Handle POST /api/knowledge-base/repositories/<repo_id>/chunk/."""

    permission_classes = [IsAuthenticated]

    def post(self, request, repo_id):
        chunks = chunk_repository_documents(user=request.user, repository_id=repo_id)
        return Response(
            {
                "chunks_count": len(chunks),
                "chunks": DocumentChunkSerializer(chunks, many=True).data,
            },
            status=status.HTTP_200_OK,
        )


class RepositoryChunkListView(APIView):
    """Handle GET /api/knowledge-base/repositories/<repo_id>/chunks/."""

    permission_classes = [IsAuthenticated]

    def get(self, request, repo_id):
        chunks = list_repository_chunks(
            user=request.user,
            repository_id=repo_id,
            file_path=request.query_params.get("file_path"),
            language=request.query_params.get("language"),
            document_type=request.query_params.get("document_type"),
        )
        return Response(
            {
                "chunks_count": chunks.count(),
                "chunks": DocumentChunkSerializer(chunks, many=True).data,
            },
            status=status.HTTP_200_OK,
        )


class RepositoryIndexView(APIView):
    """Handle POST /api/knowledge-base/repositories/<repo_id>/index/."""

    permission_classes = [IsAuthenticated]

    def post(self, request, repo_id):
        raw_bg = request.data.get("background") if isinstance(request.data, dict) else None
        if raw_bg is None:
            raw_bg = request.query_params.get("background")
        is_bg = raw_bg is True or str(raw_bg or "").strip().lower() in {"1", "true", "yes"}

        if is_bg:
            result = start_background_index_repository(
                user=request.user, repository_id=repo_id
            )
            return Response(
                {
                    "repository_id": result["repository_id"],
                    "project_id": result["project_id"],
                    "tenant_id": result["tenant_id"],
                    "total_entries": result["total_entries"],
                    "indexed_count": result["indexed_count"],
                    "skipped_count": 0,
                    "failed_count": result["failed_count"],
                    "background": True,
                    "sync_progress": result["sync_progress"],
                },
                status=status.HTTP_202_ACCEPTED,
            )

        result = index_repository_chunks(user=request.user, repository_id=repo_id)
        return Response(
            {
                "repository_id": result["repository_id"],
                "project_id": result["project_id"],
                "tenant_id": result["tenant_id"],
                "total_chunks": result["total_chunks"],
                "indexed_count": result["indexed_count"],
                "skipped_count": result["skipped_count"],
                "failed_count": result["failed_count"],
                "entries": VectorIndexEntrySerializer(
                    result["entries"], many=True
                ).data,
            },
            status=status.HTTP_200_OK,
        )


class ProjectExternalSourceListView(APIView):
    """Handle GET /api/knowledge-base/projects/<project_id>/sources/."""

    permission_classes = [IsAuthenticated]

    def get(self, request, project_id):
        sources = list_project_external_sources(
            user=request.user,
            project_id=project_id,
            source_type=request.query_params.get("source_type"),
        )
        return Response(
            {"sources": ExternalSourceDocumentSerializer(sources, many=True).data},
            status=status.HTTP_200_OK,
        )


class ProjectExternalSourceIngestView(APIView):
    """Handle POST /api/knowledge-base/projects/<project_id>/sources/ingest/."""

    permission_classes = [IsAuthenticated]

    def post(self, request, project_id):
        serializer = ExternalSourceIngestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        if data.get("file") is not None:
            raw_bytes = data["file"].read()
        elif data.get("content_base64"):
            try:
                raw_bytes = base64.b64decode(data["content_base64"], validate=True)
            except Exception:
                return Response(
                    {"error": {"code": "invalid_base64", "message": "Invalid content_base64 payload."}},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        elif data.get("record") is not None:
            raw_bytes = json.dumps(data["record"], indent=2, default=str).encode("utf-8")
        else:
            raw_bytes = str(data.get("content") or "").encode("utf-8")

        result = ingest_external_source(
            user=request.user,
            project_id=project_id,
            source_type=data["source_type"],
            external_id=data["external_id"],
            raw_bytes=raw_bytes,
            file_path=data.get("file_path", ""),
            title=data.get("title", ""),
            source_url=data.get("source_url", ""),
            source_timestamp=data.get("source_timestamp", ""),
            version=data.get("version", "1"),
            permissions=data.get("permissions"),
            repository_id=data.get("repository_id"),
            auto_index=bool(data.get("auto_index", False)),
        )
        http_status = status.HTTP_200_OK if result["duplicate"] else status.HTTP_201_CREATED
        return Response(
            {
                "source": ExternalSourceDocumentSerializer(result["source"]).data,
                "duplicate": result["duplicate"],
                "ingestion_status": result["ingestion_status"],
                "chunks_count": result["chunks_count"],
                "indexed_count": result["indexed_count"],
                "skipped_count": result["skipped_count"],
            },
            status=http_status,
        )


class ProjectExternalSourceIndexView(APIView):
    """Handle POST /api/knowledge-base/projects/<project_id>/sources/<source_id>/index/."""

    permission_classes = [IsAuthenticated]

    def post(self, request, project_id, source_id):
        result = index_project_external_source(
            user=request.user,
            project_id=project_id,
            source_id=source_id,
        )
        return Response(result, status=status.HTTP_200_OK)


class ProjectExternalSourceDetailView(APIView):
    """Handle DELETE /api/knowledge-base/projects/<project_id>/sources/<source_id>/."""

    permission_classes = [IsAuthenticated]

    def delete(self, request, project_id, source_id):
        delete_project_external_source(
            user=request.user,
            project_id=project_id,
            source_id=source_id,
        )
        return Response({"detail": "Source deleted."}, status=status.HTTP_200_OK)


class RepositoryIndexStatusView(APIView):
    """Handle GET /api/knowledge-base/repositories/<repo_id>/index-status/."""

    permission_classes = [IsAuthenticated]

    def get(self, request, repo_id):
        result = get_repository_index_status(user=request.user, repository_id=repo_id)
        include_entries = str(
            request.query_params.get("include_entries", "")
        ).strip().lower() in {"1", "true", "yes"}
        payload = {
            "repository_id": result["repository_id"],
            "project_id": result["project_id"],
            "tenant_id": result["tenant_id"],
            "total_entries": result["total_entries"],
            "indexed_count": result["indexed_count"],
            "failed_count": result["failed_count"],
            "pending_count": result["pending_count"],
            "evicted_count": result["evicted_count"],
            "on_demand_count": result["on_demand_count"],
        }
        if include_entries:
            payload["entries"] = VectorIndexEntrySerializer(
                result["entries"], many=True
            ).data
        return Response(payload, status=status.HTTP_200_OK)


class ProjectExternalSourceListView(APIView):
    """Handle GET /api/knowledge-base/projects/<project_id>/sources/."""

    permission_classes = [IsAuthenticated]

    def get(self, request, project_id):
        sources = list_project_external_sources(
            user=request.user,
            project_id=project_id,
            source_type=request.query_params.get("source_type"),
        )
        return Response(
            {"sources": ExternalSourceDocumentSerializer(sources, many=True).data},
            status=status.HTTP_200_OK,
        )


class ProjectExternalSourceIngestView(APIView):
    """Handle POST /api/knowledge-base/projects/<project_id>/sources/ingest/."""

    permission_classes = [IsAuthenticated]

    def post(self, request, project_id):
        serializer = ExternalSourceIngestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        if data.get("file") is not None:
            raw_bytes = data["file"].read()
        elif data.get("content_base64"):
            try:
                raw_bytes = base64.b64decode(data["content_base64"], validate=True)
            except Exception:
                return Response(
                    {"error": {"code": "invalid_base64", "message": "Invalid content_base64 payload."}},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        elif data.get("record") is not None:
            raw_bytes = json.dumps(data["record"], indent=2, default=str).encode("utf-8")
        else:
            raw_bytes = str(data.get("content") or "").encode("utf-8")

        result = ingest_external_source(
            user=request.user,
            project_id=project_id,
            source_type=data["source_type"],
            external_id=data["external_id"],
            raw_bytes=raw_bytes,
            file_path=data.get("file_path", ""),
            title=data.get("title", ""),
            source_url=data.get("source_url", ""),
            source_timestamp=data.get("source_timestamp", ""),
            version=data.get("version", "1"),
            permissions=data.get("permissions"),
            repository_id=data.get("repository_id"),
            auto_index=bool(data.get("auto_index", False)),
        )
        http_status = status.HTTP_200_OK if result["duplicate"] else status.HTTP_201_CREATED
        return Response(
            {
                "source": ExternalSourceDocumentSerializer(result["source"]).data,
                "duplicate": result["duplicate"],
                "ingestion_status": result["ingestion_status"],
                "chunks_count": result["chunks_count"],
                "indexed_count": result["indexed_count"],
                "skipped_count": result["skipped_count"],
            },
            status=http_status,
        )


class ProjectExternalSourceIndexView(APIView):
    """Handle POST /api/knowledge-base/projects/<project_id>/sources/<source_id>/index/."""

    permission_classes = [IsAuthenticated]

    def post(self, request, project_id, source_id):
        result = index_project_external_source(
            user=request.user,
            project_id=project_id,
            source_id=source_id,
        )
        return Response(result, status=status.HTTP_200_OK)


class ProjectExternalSourceDetailView(APIView):
    """Handle DELETE /api/knowledge-base/projects/<project_id>/sources/<source_id>/."""

    permission_classes = [IsAuthenticated]

    def delete(self, request, project_id, source_id):
        delete_project_external_source(
            user=request.user,
            project_id=project_id,
            source_id=source_id,
        )
        return Response({"detail": "Source deleted."}, status=status.HTTP_200_OK)
