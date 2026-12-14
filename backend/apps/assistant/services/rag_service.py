"""Project-scoped Retrieval-Augmented Generation (RAG) orchestration service."""

from django.conf import settings
from django.db import transaction
from django.db.models import Count
from rest_framework import status

from apps.assistant.models import ChatMessage, Conversation, EvidenceStatus, MessageRole
from apps.assistant.services.github_ondemand_service import lookup_and_cache_github_evidence
from apps.ingestion.models import Repository
from apps.knowledge_base.services import hybrid_search_service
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


def _build_repository_context_text(project) -> str:
    """Format verified GitHub repository & branch head metadata for grounded RAG prompts."""
    repos = list(
        Repository.objects.filter(project=project).order_by("-last_synced_at", "-updated_at")
    )
    if not repos:
        return ""

    blocks: list[str] = []
    for repo in repos[:10]:
        meta = repo.github_metadata or {}
        lines = [
            f"- Repository: {repo.repository_identifier} ({repo.repository_url})",
            f"  Default branch: {repo.default_branch or 'unknown'} | Status: {repo.connection_status}",
            f"  Latest commit SHA on {repo.default_branch or 'default'}: {repo.latest_commit_sha or 'unknown'}",
        ]
        if repo.latest_commit_date:
            lines.append(f"  Latest commit date (UTC): {repo.latest_commit_date.isoformat()}")
        elif meta.get("latest_commit_date_iso"):
            lines.append(f"  Latest commit date (UTC): {meta['latest_commit_date_iso']}")
        if repo.latest_commit_author:
            lines.append(f"  Latest commit author: {repo.latest_commit_author}")
        if repo.latest_commit_message:
            first_msg = repo.latest_commit_message.splitlines()[0][:200]
            lines.append(f"  Latest commit message: {first_msg}")
        if repo.last_synced_at:
            lines.append(f"  Last synced at (UTC): {repo.last_synced_at.isoformat()}")
        if meta.get("description"):
            lines.append(f"  Description: {meta['description'][:300]}")
        stat_parts = []
        if meta.get("primary_language"):
            stat_parts.append(f"language={meta['primary_language']}")
        if "stargazers_count" in meta:
            stat_parts.append(f"stars={meta['stargazers_count']}")
        if "forks_count" in meta:
            stat_parts.append(f"forks={meta['forks_count']}")
        if "open_issues_count" in meta:
            stat_parts.append(f"open_issues={meta['open_issues_count']}")
        if meta.get("license_name"):
            stat_parts.append(f"license={meta['license_name']}")
        if stat_parts:
            lines.append(f"  GitHub stats: {', '.join(stat_parts)}")
        recent_commits = meta.get("recent_commits") or []
        if recent_commits:
            commit_summaries = [
                f"{c.get('short_sha', '')} ({c.get('date', 'no-date')}, {c.get('author', '')}): {c.get('message', '')}"
                for c in recent_commits[:5]
            ]
            lines.append(f"  Recent commits: {' ; '.join(commit_summaries)}")
        recent_prs = meta.get("recent_pull_requests") or []
        if recent_prs:
            default_branch_name = (repo.default_branch or "").strip()
            merged_prs = [p for p in recent_prs if p.get("merged_at")]
            merged_default = sorted(
                [
                    p
                    for p in merged_prs
                    if not default_branch_name
                    or str(p.get("base_branch") or "").strip() == default_branch_name
                ],
                key=lambda p: str(p.get("merged_at") or ""),
                reverse=True,
            )
            if merged_default:
                merged_str = " ; ".join(
                    f"PR #{p.get('number')} (head `{p.get('head_branch') or ''}` -> base `{p.get('base_branch') or ''}`, merged_at={p.get('merged_at')}, author={p.get('author') or ''}): {p.get('title') or ''}"
                    for p in merged_default[:5]
                )
                lines.append(
                    f"  Merged pull requests into default branch ({default_branch_name or 'default'}): {merged_str}"
                )
            recent_pr_str = " ; ".join(
                f"PR #{p.get('number')} [{ 'merged' if p.get('merged_at') else p.get('state', '') }] (`{p.get('head_branch') or ''}` -> `{p.get('base_branch') or ''}`, updated={p.get('updated_at') or ''}): {p.get('title') or ''}"
                for p in recent_prs[:5]
            )
            lines.append(f"  Recent pull requests: {recent_pr_str}")
        languages = meta.get("languages") or []
        if languages:
            lang_str = ", ".join(f"{l.get('language')} ({l.get('percentage')}%)" for l in languages[:8])
            lines.append(f"  Languages breakdown: {lang_str}")
        contributors = meta.get("contributors") or []
        if contributors:
            contrib_str = ", ".join(f"{c.get('login')} ({c.get('contributions')})" for c in contributors[:8])
            lines.append(f"  Top contributors: {contrib_str}")
        workflow_runs = meta.get("workflow_runs") or []
        if workflow_runs:
            run_str = " ; ".join(
                f"{r.get('name')} [{r.get('head_branch')}]: {r.get('conclusion') or r.get('status')} ({r.get('updated_at', '')})"
                for r in workflow_runs[:3]
            )
            lines.append(f"  Recent GitHub Actions CI: {run_str}")
        releases = meta.get("releases") or []
        if releases:
            rel_summaries = [
                f"{r.get('tag_name', '')} ({r.get('published_at', '')})"
                for r in releases[:3]
            ]
            lines.append(f"  Latest releases: {', '.join(rel_summaries)}")
        blocks.append("\n".join(lines))

    return "\n".join(blocks)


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

    resolved_embedder = embedding_service or hybrid_search_service.get_embedding_service()
    resolved_qdrant = qdrant_service or hybrid_search_service.get_qdrant_service()
    on_demand_hits, on_demand_notes = lookup_and_cache_github_evidence(
        user=user,
        project=project,
        question=normalized_question,
        existing_vector_hits=raw_results,
        embedding_service=resolved_embedder,
        qdrant_service=resolved_qdrant,
    )
    if on_demand_hits:
        raw_results.extend(on_demand_hits)

    deduped_chunks = deduplicate_retrieved_chunks(
        raw_results,
        min_score=min_score,
        max_chunks=effective_top_k,
    )
    grounded = construct_grounded_context(deduped_chunks)
    graph_context = hybrid_result["graph_context"]
    graph_context_text = format_graph_context_text(graph_context)
    repository_context_text = _build_repository_context_text(project)
    if on_demand_notes:
        notes_block = "\n".join(f"- {note}" for note in on_demand_notes)
        repository_context_text = (
            f"{repository_context_text}\n\nOn-Demand GitHub Lookup Notes:\n{notes_block}".strip()
        )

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
        repository_context_text=repository_context_text,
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
