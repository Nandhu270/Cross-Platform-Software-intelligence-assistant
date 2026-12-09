"""API controllers for repository parsing and parsed document inspection."""

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.parsing.serializers import (
    ParsedDocumentDetailSerializer,
    ParsedDocumentSummarySerializer,
)
from apps.parsing.services.parsing_service import (
    get_parsed_document_detail,
    list_repository_parsed_documents,
    parse_repository_documents,
)
from core.parsing.pipeline import build_default_parser_registry


class ParserRegistryListView(APIView):
    """Handle GET /api/parsing/parsers/ returning supported parser capabilities."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        registry = build_default_parser_registry()
        return Response(
            {"parsers": registry.list_registered_parsers()},
            status=status.HTTP_200_OK,
        )


class RepositoryParseView(APIView):
    """Handle POST /api/parsing/repositories/<repo_id>/parse/."""

    permission_classes = [IsAuthenticated]

    def post(self, request, repo_id):
        documents = parse_repository_documents(
            user=request.user, repository_id=repo_id
        )
        return Response(
            {
                "parsed_count": len(documents),
                "documents": ParsedDocumentSummarySerializer(documents, many=True).data,
            },
            status=status.HTTP_200_OK,
        )


class RepositoryParsedDocumentsListView(APIView):
    """Handle GET /api/parsing/repositories/<repo_id>/documents/."""

    permission_classes = [IsAuthenticated]

    def get(self, request, repo_id):
        documents = list_repository_parsed_documents(
            user=request.user,
            repository_id=repo_id,
            status_filter=request.query_params.get("status"),
            language_filter=request.query_params.get("language"),
        )
        return Response(
            {"documents": ParsedDocumentSummarySerializer(documents, many=True).data},
            status=status.HTTP_200_OK,
        )


class ParsedDocumentDetailView(APIView):
    """Handle GET /api/parsing/documents/<doc_id>/."""

    permission_classes = [IsAuthenticated]

    def get(self, request, doc_id):
        document = get_parsed_document_detail(user=request.user, document_id=doc_id)
        return Response(
            {"document": ParsedDocumentDetailSerializer(document).data},
            status=status.HTTP_200_OK,
        )
