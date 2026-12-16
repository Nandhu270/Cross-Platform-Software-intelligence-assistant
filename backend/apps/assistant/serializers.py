"""DRF serializers for project-scoped RAG chat and conversation history."""

from rest_framework import serializers

from apps.assistant.models import ChatMessage, Conversation
from apps.ingestion.models import Repository
from core.rag.clarification import extract_suggested_replies
from core.rag.context_builder import enrich_citations_with_github_urls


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

    suggested_replies = serializers.SerializerMethodField()

    def get_suggested_replies(self, obj: ChatMessage) -> list[str]:
        if getattr(obj, "role", "") != "assistant":
            return []
        return extract_suggested_replies(getattr(obj, "content", ""))

    def _resolve_repo_map(self, obj: ChatMessage) -> dict[str, tuple[str, str]]:
        cache = self.context.setdefault("_repo_map_cache", {})
        project_id = getattr(obj.conversation, "project_id", None)
        if not project_id:
            return {}
        key = str(project_id)
        if key not in cache:
            cache[key] = {
                str(repo.id): (repo.repository_url, repo.default_branch)
                for repo in Repository.objects.filter(project_id=project_id).only(
                    "id", "repository_url", "default_branch"
                )
            }
        return cache[key]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        citations = data.get("citations") or []
        if citations and getattr(instance, "role", "") == "assistant":
            repo_map = self._resolve_repo_map(instance)
            if repo_map:
                data["citations"] = enrich_citations_with_github_urls(citations, repo_map)
        return data

    class Meta:
        model = ChatMessage
        fields = [
            "id",
            "role",
            "content",
            "citations",
            "code_snippets",
            "evidence_status",
            "suggested_replies",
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
