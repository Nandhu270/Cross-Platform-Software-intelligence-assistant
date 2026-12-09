"""DRF views for building, inspecting, traversing, and searching the knowledge graph."""

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.knowledge_graph.serializers import GraphSearchSerializer
from apps.knowledge_graph.services.graph_builder import build_project_knowledge_graph
from apps.knowledge_graph.services.graph_retrieval_service import (
    hybrid_search_with_graph,
    list_project_entities,
    list_project_relationships,
    traverse_graph,
)


class ProjectGraphBuildView(APIView):
    """Handle POST /api/graph/projects/<project_id>/build/."""

    permission_classes = [IsAuthenticated]

    def post(self, request, project_id):
        summary = build_project_knowledge_graph(
            user=request.user,
            project_id=project_id,
        )
        return Response(summary, status=status.HTTP_200_OK)


class ProjectGraphEntityListView(APIView):
    """Handle GET /api/graph/projects/<project_id>/entities/."""

    permission_classes = [IsAuthenticated]

    def get(self, request, project_id):
        entities = list_project_entities(
            user=request.user,
            project_id=project_id,
            entity_type=request.query_params.get("entity_type"),
            query=request.query_params.get("q"),
        )
        return Response(
            {"count": len(entities), "entities": entities},
            status=status.HTTP_200_OK,
        )


class ProjectGraphEntityTraverseView(APIView):
    """Handle GET /api/graph/projects/<project_id>/entities/<entity_id>/traverse/."""

    permission_classes = [IsAuthenticated]

    def get(self, request, project_id, entity_id):
        raw_depth = request.query_params.get("depth", "2")
        try:
            depth = int(raw_depth)
        except ValueError:
            depth = 2
        raw_rels = request.query_params.get("relation_types", "")
        rel_types = [r.strip() for r in raw_rels.split(",") if r.strip()] if raw_rels else None
        include_inferred = (
            request.query_params.get("include_inferred", "true").strip().lower()
            not in {"0", "false", "no"}
        )

        result = traverse_graph(
            user=request.user,
            project_id=project_id,
            entity_id=entity_id,
            depth=depth,
            relation_types=rel_types,
            include_inferred=include_inferred,
        )
        return Response(result, status=status.HTTP_200_OK)


class ProjectGraphRelationshipListView(APIView):
    """Handle GET /api/graph/projects/<project_id>/relationships/."""

    permission_classes = [IsAuthenticated]

    def get(self, request, project_id):
        include_inferred = (
            request.query_params.get("include_inferred", "true").strip().lower()
            not in {"0", "false", "no"}
        )
        relationships = list_project_relationships(
            user=request.user,
            project_id=project_id,
            relation_type=request.query_params.get("relation_type"),
            include_inferred=include_inferred,
        )
        return Response(
            {"count": len(relationships), "relationships": relationships},
            status=status.HTTP_200_OK,
        )


class ProjectGraphHybridSearchView(APIView):
    """Handle POST /api/graph/projects/<project_id>/search/."""

    permission_classes = [IsAuthenticated]

    def post(self, request, project_id):
        serializer = GraphSearchSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        metadata_filters = {
            k: data[k]
            for k in ("source_type", "document_type", "language", "file_path")
            if data.get(k)
        }
        result = hybrid_search_with_graph(
            user=request.user,
            project_id=project_id,
            query=data["query"],
            mode=data["mode"],
            limit=data["limit"],
            include_inferred=bool(data.get("include_inferred", True)),
            metadata_filters=metadata_filters or None,
        )
        return Response(result, status=status.HTTP_200_OK)
