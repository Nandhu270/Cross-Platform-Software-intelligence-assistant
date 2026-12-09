"""Project-scoped Retrieval-Augmented Generation (RAG) orchestration service."""

from django.conf import settings
from django.db import transaction
from django.db.models import Count
from rest_framework import status

from apps.assistant.models import ChatMessage, Conversation, EvidenceStatus, MessageRole
from apps.knowledge_base.services.embedding_service import EmbeddingService
from apps.knowledge_base.services.qdrant_service import QdrantService
from apps.knowledge_graph.services.graph_retrieval_service import hybrid_search_with_graph
from apps.operations.models import AuditOutcome
from apps.operations.services.audit_service import record_audit_event
from apps.projects.services.project_service import get_project_for_user
from config.exceptions import ServiceError
from core.rag.context_builder import (
    construct_grounded_context,
    deduplicate_retrieved_chunks,
    extract_referenced_citations,
    format_graph_context_text,
)
from core.rag.groq_adapter import GroqLLMProvider
from core.rag.llm_interface import (
    LLMAPIError,
    LLMAuthError,
    LLMConfigError,
    LLMError,
    LLMProvider,
    LLMRateLimitError,
    LLMUnsupportedModelError,
)
from core.rag.prompts import PROMPT_VERSION, build_rag_messages


def get_configured_llm_provider() -> LLMProvider:
    """Instantiate the configured LLM provider from Django settings (no hardcoded models)."""
    return GroqLLMProvider(
        api_key=getattr(settings, "GROQ_API_KEY", ""),
        base_url=getattr(settings, "GROQ_BASE_URL", ""),
        model=getattr(settings, "GROQ_MODEL", ""),
        temperature=getattr(settings, "GROQ_TEMPERATURE", 0.2),
        max_tokens=getattr(settings, "GROQ_MAX_TOKENS", 2048),
        timeout_seconds=getattr(settings, "GROQ_TIMEOUT_SECONDS", 30),
    )


def _map_llm_error(exc: Exception) -> ServiceError:
    if isinstance(exc, LLMConfigError):
        return ServiceError(
            message=str(exc),
            code="llm_not_configured",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    if isinstance(exc, LLMAuthError):
        return ServiceError(
            message=str(exc),
            code="llm_auth_failed",
            status_code=status.HTTP_502_BAD_GATEWAY,
        )
    if isinstance(exc, LLMUnsupportedModelError):
        return ServiceError(
            message=str(exc),
            code="llm_unsupported_model",
            status_code=status.HTTP_502_BAD_GATEWAY,
        )
    if isinstance(exc, LLMRateLimitError):
        return ServiceError(
            message=str(exc),
            code="llm_rate_limited",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
    if isinstance(exc, LLMAPIError):
        return ServiceError(
            message=str(exc),
            code="llm_provider_error",
            status_code=status.HTTP_502_BAD_GATEWAY,
        )
    if isinstance(exc, LLMError):
        return ServiceError(
            message=str(exc),
            code="llm_provider_error",
            status_code=status.HTTP_502_BAD_GATEWAY,
        )
    return ServiceError(
        message="Unexpected LLM assistant error.",
        code="assistant_error",
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


def check_llm_health(*, llm_provider: LLMProvider | None = None) -> dict:
    """Validate LLM configuration without exposing secret API credentials."""
    provider = llm_provider or get_configured_llm_provider()
    try:
        provider.validate_config()
    except LLMError as exc:
        raise _map_llm_error(exc) from exc

    return {
        "provider": provider.provider_name,
        "model": getattr(provider, "model", ""),
        "base_url": getattr(provider, "base_url", ""),
        "prompt_version": PROMPT_VERSION,
        "configured": True,
    }


def normalize_user_query(question: str) -> str:
    """Validate and normalize a developer question before retrieval."""
    cleaned = (question or "").strip()
    if not cleaned:
        raise ServiceError(
            message="Question cannot be empty.",
            code="invalid_query",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    if len(cleaned) > 4000:
        raise ServiceError(
            message="Question exceeds maximum length of 4000 characters.",
            code="query_too_long",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    return cleaned


def _build_conversation_title(question: str) -> str:
    collapsed = " ".join(question.split())
    if len(collapsed) <= 90:
        return collapsed
    return f"{collapsed[:87]}..."


def _resolve_user_conversation(*, user, project, conversation_id) -> Conversation | None:
    if not conversation_id:
        return None
    conversation = Conversation.objects.filter(
        id=conversation_id,
        project=project,
        user=user,
    ).first()
    if conversation is None:
        raise ServiceError(
            message="Conversation not found for this project.",
            code="conversation_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    return conversation


def list_project_conversations(*, user, project_id):
    """List conversations belonging to the authenticated user inside an authorized project."""
    project = get_project_for_user(user=user, project_id=project_id)
    return (
        Conversation.objects.filter(project=project, user=user)
        .annotate(message_count=Count("messages"))
        .order_by("-updated_at", "-created_at")
    )


def get_conversation_detail(*, user, project_id, conversation_id) -> Conversation:
    """Return a single conversation and its ordered messages for the owning project member."""
    project = get_project_for_user(user=user, project_id=project_id)
    conversation = (
        Conversation.objects.filter(id=conversation_id, project=project, user=user)
        .prefetch_related("messages")
        .first()
    )
    if conversation is None:
        raise ServiceError(
            message="Conversation not found for this project.",
            code="conversation_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    return conversation


def delete_conversation(*, user, project_id, conversation_id) -> None:
    """Delete a conversation owned by the user within an authorized project."""
    project = get_project_for_user(user=user, project_id=project_id)
    deleted, _ = Conversation.objects.filter(
        id=conversation_id,
        project=project,
        user=user,
    ).delete()
    if deleted == 0:
        raise ServiceError(
            message="Conversation not found for this project.",
            code="conversation_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        )


def process_project_query(
    *,
    user,
    project_id,
    question: str,
    conversation_id=None,
    mode: str = "hybrid",
    top_k: int | None = None,
    metadata_filters: dict | None = None,
    llm_provider: LLMProvider | None = None,
    embedding_service: EmbeddingService | None = None,
    qdrant_service: QdrantService | None = None,
) -> dict:
    """Run tenant-isolated retrieval, context grounding, Groq LLM completion, and persistence."""
    project = get_project_for_user(user=user, project_id=project_id)
    normalized_question = normalize_user_query(question)
    conversation = _resolve_user_conversation(
        user=user,
        project=project,
        conversation_id=conversation_id,
    )

    provider = llm_provider or get_configured_llm_provider()
    try:
        provider.validate_config()
    except LLMError as exc:
        raise _map_llm_error(exc) from exc

    effective_top_k = top_k or getattr(settings, "RAG_TOP_K", 8)
    min_score = getattr(settings, "RAG_MIN_SCORE", 0.0)
    candidate_limit = min(max(effective_top_k * 2, effective_top_k), 40)

    hybrid_result = hybrid_search_with_graph(
        user=user,
        project_id=project.id,
        query=normalized_question,
        mode=mode,
        limit=candidate_limit,
        include_inferred=True,
        metadata_filters=metadata_filters or None,
        embedding_service=embedding_service,
        qdrant_service=qdrant_service,
    )
    raw_results = list(hybrid_result["vector_results"])
    if not metadata_filters:
        raw_results.extend(hybrid_result["graph_neighbor_chunks"])

    deduped_chunks = deduplicate_retrieved_chunks(
        raw_results,
        min_score=min_score,
        max_chunks=effective_top_k,
    )
    grounded = construct_grounded_context(deduped_chunks)
    graph_context = hybrid_result["graph_context"]
    graph_context_text = format_graph_context_text(graph_context)

    history_turns: list[dict] = []
    if conversation is not None:
        history_limit = getattr(settings, "RAG_HISTORY_MESSAGES", 6)
        recent = list(
            conversation.messages.order_by("-created_at")[:history_limit]
        )
        recent.reverse()
        history_turns = [
            {"role": msg.role, "content": msg.content}
            for msg in recent
        ]

    messages = build_rag_messages(
        question=normalized_question,
        context_text=grounded.context_text,
        project_name=project.name,
        history=history_turns,
        graph_context_text=graph_context_text,
    )

    try:
        llm_response = provider.generate(messages=messages)
    except LLMError as exc:
        raise _map_llm_error(exc) from exc

    citations = extract_referenced_citations(llm_response.content, grounded.evidences)
    evidence_status = (
        EvidenceStatus.GROUNDED
        if grounded.evidences
        else EvidenceStatus.INSUFFICIENT_CONTEXT
    )

    with transaction.atomic():
        if conversation is None:
            conversation = Conversation.objects.create(
                project=project,
                user=user,
                title=_build_conversation_title(normalized_question),
            )
        else:
            conversation.save(update_fields=["updated_at"])

        user_message = ChatMessage.objects.create(
            conversation=conversation,
            role=MessageRole.USER,
            content=normalized_question,
            citations=[],
            evidence_status=EvidenceStatus.USER_QUERY,
            retrieved_chunk_count=0,
        )
        assistant_message = ChatMessage.objects.create(
            conversation=conversation,
            role=MessageRole.ASSISTANT,
            content=llm_response.content,
            citations=citations,
            evidence_status=evidence_status,
            model_used=llm_response.model,
            provider=llm_response.provider,
            token_usage=llm_response.usage.to_dict(),
            retrieved_chunk_count=len(grounded.evidences),
        )

    record_audit_event(
        action="assistant.queried",
        outcome=AuditOutcome.SUCCESS,
        actor=user,
        organization=project.organization,
        project=project,
        resource_type="conversation",
        resource_id=str(conversation.id),
        details={
            "model_used": llm_response.model,
            "evidence_status": evidence_status,
            "retrieved_chunk_count": len(grounded.evidences),
        },
    )

    return {
        "conversation": conversation,
        "user_message": user_message,
        "assistant_message": assistant_message,
        "retrieved_count": len(grounded.evidences),
        "graph_context": graph_context,
    }
