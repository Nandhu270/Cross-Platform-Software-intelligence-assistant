"""DRF views for project-scoped AI assistant chat and conversation history."""

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.assistant.serializers import (
    ChatMessageSerializer,
    ConversationDetailSerializer,
    ConversationSummarySerializer,
    ProjectChatRequestSerializer,
)
from apps.assistant.services.rag_service import (
    check_llm_health,
    delete_conversation,
    get_conversation_detail,
    list_project_conversations,
    process_project_query,
)


class AssistantHealthView(APIView):
    """Handle GET /api/assistant/health/."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        health = check_llm_health()
        return Response(health, status=status.HTTP_200_OK)


class ProjectConversationListView(APIView):
    """Handle GET /api/assistant/projects/<project_id>/conversations/."""

    permission_classes = [IsAuthenticated]

    def get(self, request, project_id):
        conversations = list_project_conversations(user=request.user, project_id=project_id)
        serializer = ConversationSummarySerializer(conversations, many=True)
        return Response({"conversations": serializer.data}, status=status.HTTP_200_OK)


class ProjectConversationDetailView(APIView):
    """Handle GET and DELETE /api/assistant/projects/<project_id>/conversations/<conversation_id>/."""

    permission_classes = [IsAuthenticated]

    def get(self, request, project_id, conversation_id):
        conversation = get_conversation_detail(
            user=request.user,
            project_id=project_id,
            conversation_id=conversation_id,
        )
        serializer = ConversationDetailSerializer(conversation)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def delete(self, request, project_id, conversation_id):
        delete_conversation(
            user=request.user,
            project_id=project_id,
            conversation_id=conversation_id,
        )
        return Response(
            {"detail": "Conversation deleted."},
            status=status.HTTP_200_OK,
        )


class ProjectChatView(APIView):
    """Handle POST /api/assistant/projects/<project_id>/chat/."""

    permission_classes = [IsAuthenticated]

    def post(self, request, project_id):
        serializer = ProjectChatRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        metadata_filters = {
            k: data[k]
            for k in ("source_type", "language", "file_path")
            if data.get(k)
        }

        result = process_project_query(
            user=request.user,
            project_id=project_id,
            question=data["question"],
            conversation_id=data.get("conversation_id"),
            mode=data.get("mode", "hybrid"),
            top_k=data.get("top_k"),
            metadata_filters=metadata_filters or None,
        )

        conversation = result["conversation"]
        return Response(
            {
                "conversation": {
                    "id": str(conversation.id),
                    "project_id": str(conversation.project_id),
                    "title": conversation.title,
                    "created_at": conversation.created_at,
                    "updated_at": conversation.updated_at,
                },
                "user_message": ChatMessageSerializer(result["user_message"]).data,
                "assistant_message": ChatMessageSerializer(result["assistant_message"]).data,
                "retrieved_count": result["retrieved_count"],
                "graph_context": result.get("graph_context", {}),
            },
            status=status.HTTP_201_CREATED,
        )
