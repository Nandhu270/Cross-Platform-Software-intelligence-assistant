"""API controllers for Qdrant health verification, chunk indexing, and hybrid search."""

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.knowledge_base.serializers import (
    ChunkDeleteSerializer,
    ChunkUpsertBatchSerializer,
    HybridSearchSerializer,
)
from apps.knowledge_base.services.hybrid_search_service import (
    check_knowledge_base_health,
    delete_project_chunks,
    index_project_chunks,
    search_project_knowledge,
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
            for k in ("source_type", "language", "file_path")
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
