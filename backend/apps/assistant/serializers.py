"""DRF serializers for project-scoped RAG chat and conversation history."""

from rest_framework import serializers

from apps.assistant.models import ChatMessage, Conversation


class ProjectChatRequestSerializer(serializers.Serializer):
    """Validate incoming user questions and optional retrieval filters."""

    question = serializers.CharField(min_length=1, max_length=4000, trim_whitespace=True)
    conversation_id = serializers.UUIDField(required=False, allow_null=True)
    mode = serializers.ChoiceField(
        choices=["hybrid", "dense", "sparse"],
        default="hybrid",
        required=False,
    )
    top_k = serializers.IntegerField(min_value=1, max_value=20, required=False)
    language = serializers.CharField(max_length=50, required=False, allow_blank=True)
    file_path = serializers.CharField(max_length=500, required=False, allow_blank=True)
    source_type = serializers.CharField(max_length=50, required=False, allow_blank=True)


class ChatMessageSerializer(serializers.ModelSerializer):
    """Serialize a stored user or assistant message including verified citations."""

    class Meta:
        model = ChatMessage
        fields = [
            "id",
            "role",
            "content",
            "citations",
            "evidence_status",
            "model_used",
            "provider",
            "token_usage",
            "retrieved_chunk_count",
            "created_at",
        ]


class ConversationSummarySerializer(serializers.ModelSerializer):
    """Serialize conversation metadata for project conversation history sidebars."""

    message_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Conversation
        fields = [
            "id",
            "project_id",
            "title",
            "message_count",
            "created_at",
            "updated_at",
        ]


class ConversationDetailSerializer(serializers.ModelSerializer):
    """Serialize a conversation with ordered messages."""

    messages = ChatMessageSerializer(many=True, read_only=True)

    class Meta:
        model = Conversation
        fields = [
            "id",
            "project_id",
            "title",
            "messages",
            "created_at",
            "updated_at",
        ]
