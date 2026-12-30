"""Project-scoped Retrieval-Augmented Generation (RAG) orchestration service."""

import re

from django.conf import settings
from django.db import transaction
from django.db.models import Count
from rest_framework import status

from apps.assistant.models import ChatMessage, Conversation, EvidenceStatus, MessageRole
from apps.assistant.services.conversation_context_service import (
    _find_cached_snippet_for_target,
    contextualize_followup_query,
    extract_active_conversation_context,
    extract_line_ranges,
    has_anaphoric_or_followup_reference,
    resolve_line_range_evidence,
)
from apps.assistant.services.github_ondemand_service import (
    _extract_intents,
    expand_targeted_file_chunks,
    fetch_full_file_source_for_chat,
    lookup_and_cache_github_evidence,
    resolve_file_targets_from_conversation,
    wants_full_code_display,
)
from apps.assistant.services.jira_impact_service import (
    detect_jira_recency_intent,
    lookup_jira_and_impact_evidence,
)
from apps.ingestion.models import Repository
from apps.knowledge_base.services import hybrid_search_service
from apps.knowledge_base.services.embedding_service import EmbeddingService
from apps.knowledge_base.services.qdrant_service import QdrantService
from apps.knowledge_graph.services.graph_retrieval_service import hybrid_search_with_graph
from apps.operations.models import AuditOutcome
from apps.operations.services.audit_service import record_audit_event
from apps.projects.services.project_service import get_project_for_user
from config.exceptions import ServiceError
from core.ingestion.jira_url import extract_jira_issue_keys, extract_jira_urls
from core.rag.clarification import (
    build_followup_retrieval_query,
    is_clarification_followup,
)
from core.rag.context_builder import (
    construct_grounded_context,
    deduplicate_retrieved_chunks,
    enrich_citations_with_github_urls,
    extract_referenced_citations,
    format_graph_context_text,
)
from core.rag.groq_adapter import GroqLLMProvider, LLMEmptyLengthError
from core.rag.llm_interface import (
    LLMAPIError,
    LLMAuthError,
    LLMConfigError,
    LLMError,
    LLMMessage,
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
        reasoning_effort=getattr(settings, "GROQ_REASONING_EFFORT", "low"),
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


_CONTRIBUTOR_QUERY_RE = re.compile(
    r"\b(contributor|contributors|contributed|contributions|conti+butors?|contributers?|top\s+authors?|top\s+committers?)\b",
    re.IGNORECASE,
)
_EXCLUDE_BOTS_RE = re.compile(
    r"\b(without\s+bots?|exclude\s+bots?|excluding\s+bots?|no\s+bots?|non[\s\-]+bots?)\b",
    re.IGNORECASE,
)
_ALL_CONTRIB_RE = re.compile(
    r"\b(including\s+bots?|with\s+bots?|users?\s+and\s+bots?|bots?\s+and\s+users?|humans?\s+and\s+bots?|bots?\s+and\s+humans?|both|all|everyone|everybody|combined)\b",
    re.IGNORECASE,
)
_USER_CONTRIB_RE = re.compile(
    r"\b(user|users|human|humans|people|person|developer|developers)\b",
    re.IGNORECASE,
)
_BOT_CONTRIB_RE = re.compile(
    r"\b(bot|bots|automated|automation)\b",
    re.IGNORECASE,
)


def _is_contributor_question(text: str) -> bool:
    return bool(_CONTRIBUTOR_QUERY_RE.search(text or ""))


def _extract_contributor_type_preference(text: str) -> str | None:
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    if _EXCLUDE_BOTS_RE.search(cleaned):
        return "User"
    if _ALL_CONTRIB_RE.search(cleaned):
        return "All"
    has_user = bool(_USER_CONTRIB_RE.search(cleaned))
    has_bot = bool(_BOT_CONTRIB_RE.search(cleaned))
    if has_user and has_bot:
        return "All"
    if has_user:
        return "User"
    if has_bot:
        return "Bot"
    return None


def _is_contributor_clarification_message(text: str) -> bool:
    low = (text or "").lower()
    return (
        "contributor" in low
        and ("user" in low or "human" in low)
        and "bot" in low
        and "?" in low
    )


def _format_contributor_line(
    contributors: list,
    *,
    selected_contributor_type: str | None = None,
) -> tuple[str, list[str]]:
    valid = [c for c in contributors if isinstance(c, dict) and c.get("login")]
    if not valid:
        return "", []
    available_types = list(
        dict.fromkeys(str(c.get("type") or "User") for c in valid)
    )
    if selected_contributor_type in {"User", "Bot"}:
        filtered = [
            c
            for c in valid
            if str(c.get("type") or "User").lower() == selected_contributor_type.lower()
        ]
        if filtered:
            summary = ", ".join(
                f"{idx}. {c.get('login')} [{c.get('type') or 'User'}] ({c.get('contributions')})"
                for idx, c in enumerate(filtered[:20], start=1)
            )
        else:
            summary = (
                f"None found for type '{selected_contributor_type}' in the top {len(valid)} contributors."
            )
        return (
            f"  Top contributors (available types: {', '.join(available_types)}) "
            f"filtered for type '{selected_contributor_type}': {summary}",
            available_types,
        )

    summary = ", ".join(
        f"{idx}. {c.get('login')} [{c.get('type') or 'User'}] ({c.get('contributions')})"
        for idx, c in enumerate(valid[:20], start=1)
    )
    label = "Top contributors (All types)" if selected_contributor_type == "All" else "Top contributors"
    return (
        f"  {label} (available types: {', '.join(available_types)}): {summary}",
        available_types,
    )


def _mentions_any_repo(text: str, repos: list) -> bool:
    low = (text or "").lower()
    if not low:
        return False
    for repo in repos:
        ident = (repo.repository_identifier or "").lower()
        short_name = ident.split("/")[-1] if "/" in ident else ident
        if ident and ident in low:
            return True
        if short_name and len(short_name) >= 3 and re.search(rf"\b{re.escape(short_name)}\b", low):
            return True
    return False


def _build_repository_context_text(
    project,
    *,
    selected_contributor_type: str | None = None,
    ask_contributor_type: bool = False,
    original_contributor_question: str = "",
    followup_resolution: tuple[str, str, str] | None = None,
    question_for_scope_check: str = "",
    compact_for_targeted_file: bool = False,
) -> str:
    """Format verified GitHub repository & branch head metadata for grounded RAG prompts."""
    repos = list(
        Repository.objects.filter(project=project).order_by("-last_synced_at", "-updated_at")
    )
    if not repos and not followup_resolution:
        return ""

    blocks: list[str] = []
    observed_contrib_types: list[str] = []
    has_contributors = False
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
        if compact_for_targeted_file:
            blocks.append("\n".join(lines))
            continue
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
        languages = meta.get("languages") or []
        if languages:
            lang_str = ", ".join(
                f"{l.get('language')} ({l.get('percentage')}%)"
                for l in languages[:20]
                if l.get("language")
            )
            if lang_str:
                lines.append(f"  Languages breakdown: {lang_str}")
        releases = meta.get("releases") or []
        if releases:
            rel_summaries = [
                f"{r.get('tag_name', '')} ({r.get('published_at', '')})"
                for r in releases[:3]
            ]
            lines.append(f"  Latest releases: {', '.join(rel_summaries)}")
        contributors = meta.get("contributors") or []
        if contributors:
            contrib_line, repo_types = _format_contributor_line(
                contributors,
                selected_contributor_type=selected_contributor_type,
            )
            if contrib_line:
                has_contributors = True
                lines.append(contrib_line)
                for t in repo_types:
                    if t not in observed_contrib_types:
                        observed_contrib_types.append(t)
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
                    f"PR #{p.get('number')} (head `{p.get('head_branch') or ''}` -> base `{p.get('base_branch') or ''}`, merged_at={p.get('merged_at')}, author={p.get('author') or ''}): {str(p.get('title') or '')[:100]}"
                    for p in merged_default[:3]
                )
                lines.append(
                    f"  Merged pull requests into default branch ({default_branch_name or 'default'}): {merged_str}"
                )
            recent_pr_str = " ; ".join(
                f"PR #{p.get('number')} [{'merged' if p.get('merged_at') else p.get('state', '')}] (`{p.get('head_branch') or ''}` -> `{p.get('base_branch') or ''}`, updated={p.get('updated_at') or ''}): {str(p.get('title') or '')[:100]}"
                for p in recent_prs[:3]
            )
            lines.append(f"  Recent pull requests: {recent_pr_str}")
        recent_commits = meta.get("recent_commits") or []
        if recent_commits:
            commit_summaries = [
                f"{c.get('short_sha', '')} ({c.get('date', 'no-date')}, {c.get('author', '')}): {str(c.get('message', ''))[:100]}"
                for c in recent_commits[:3]
            ]
            lines.append(f"  Recent commits: {' ; '.join(commit_summaries)}")
        workflow_runs = meta.get("workflow_runs") or []
        if workflow_runs:
            run_str = " ; ".join(
                f"{r.get('name')} [{r.get('head_branch')}]: {r.get('conclusion') or r.get('status')} ({r.get('updated_at', '')})"
                for r in workflow_runs[:3]
            )
            lines.append(f"  Recent GitHub Actions CI: {run_str}")
        blocks.append("\n".join(lines))

    directives: list[str] = []
    if ask_contributor_type and has_contributors:
        types_label = ", ".join(observed_contrib_types) if observed_contrib_types else "User, Bot"
        directives.append(
            "Contributor Type Clarification Required:\n"
            "- The user asked about repository contributors without specifying which contributor type they want.\n"
            f"- Available contributor types in repository metadata: {types_label}.\n"
            "- Ask the user concisely in chat which contributor type they want before returning the final contributor list:\n"
            "  * `User` (human contributors only)\n"
            "  * `Bot` (bot accounts only)\n"
            "  * `All` (all contributors, humans and bots combined)\n"
            "- Do NOT output the final ranked contributor list yet; wait for the user's choice in their next message."
        )
    elif selected_contributor_type and has_contributors and original_contributor_question:
        directives.append(
            "Follow-up Contributor Filter Applied:\n"
            f"- The user selected contributor type `{selected_contributor_type}` in response to their earlier question: \"{original_contributor_question[:200]}\".\n"
            f"- Answer that earlier question directly using ONLY the contributors matching `{selected_contributor_type}` listed in Connected Repositories Metadata above.\n"
            f"- Clearly state in your response that the ranking is filtered to contributor type `{selected_contributor_type}`."
        )
    elif followup_resolution:
        orig_q, prev_a, user_choice = followup_resolution
        directives.append(
            "Follow-up Clarification Resolved:\n"
            f"- Earlier user question: \"{orig_q[:220]}\"\n"
            f"- Assistant clarification asked: \"{prev_a[:280]}\"\n"
            f"- User reply / chosen scope: \"{user_choice[:200]}\"\n"
            "- Combine the user's clarification choice with their earlier question and answer directly using the retrieved evidence and metadata with inline citations."
        )

    if (
        len(repos) >= 2
        and not followup_resolution
        and not (selected_contributor_type and original_contributor_question)
        and question_for_scope_check
        and not _mentions_any_repo(question_for_scope_check, repos)
    ):
        repo_names = ", ".join(r.repository_identifier for r in repos[:5] if r.repository_identifier)
        if repo_names:
            directives.append(
                "Multi-Repository Scope Note:\n"
                f"- This project has multiple connected repositories: {repo_names}.\n"
                "- If the user's question targets a single repository without naming which one (and does not explicitly ask across all repositories), ask which repository they mean using these exact names."
            )

    body = "\n".join(blocks)
    if directives and body:
        return f"{chr(10).join(directives)}\n\n{body}"
    if directives:
        return "\n".join(directives)
    return body


def _estimate_prompt_tokens(messages: list[LLMMessage]) -> int:
    """Conservative token estimate (~3 chars/token for code & JSON plus per-message overhead)."""
    return sum(max(1, len(m.content or "") // 3) + 12 for m in messages)


def _trim_history_for_budget(
    history_turns: list[dict],
    *,
    max_history_chars: int = 3200,
    max_turn_chars: int = 750,
) -> list[dict]:
    """Keep most recent conversation turns while bounding individual turn and total size."""
    bounded: list[dict] = []
    for turn in history_turns:
        content = (turn.get("content") or "").strip()
        if not content:
            continue
        if len(content) > max_turn_chars:
            content = f"{content[:max_turn_chars - 16]}... [trimmed]"
        bounded.append({"role": turn.get("role", ""), "content": content})

    total = sum(len(t["content"]) for t in bounded)
    while len(bounded) > 0 and total > max_history_chars:
        removed = bounded.pop(0)
        total -= len(removed["content"])
    return bounded


def _is_groq_payload_too_large_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "(413)" in msg or "request too large" in msg or "reduce your message size" in msg


def _trim_graph_context(graph_context_text: str, *, max_chars: int) -> str:
    """Bound graph context length while preserving both [VERIFIED] and [INFERRED] sections."""
    if not graph_context_text or len(graph_context_text) <= max_chars:
        return graph_context_text

    inferred_marker = "Inferred Relationships ("
    if inferred_marker in graph_context_text:
        verified_part, inferred_part = graph_context_text.split(inferred_marker, 1)
        inferred_part = f"{inferred_marker}{inferred_part}"
        inferred_budget = min(len(inferred_part), max(400, max_chars // 2))
        verified_budget = max(200, max_chars - inferred_budget - 4)
        return f"{verified_part[:verified_budget].rstrip()}\n\n{inferred_part[:inferred_budget].rstrip()}".strip()

    return graph_context_text[:max_chars]


def _build_budgeted_rag_request(
    *,
    question: str,
    project_name: str,
    deduped_chunks: list[dict],
    history_turns: list[dict],
    graph_context_text: str,
    repository_context_text: str,
    max_context_chars: int,
    max_prompt_tokens: int,
    configured_max_tokens: int,
    tpm_limit: int,
) -> tuple[object, list[LLMMessage], int]:
    """Assemble grounded context and LLM messages fitting safely inside the model's TPM budget."""
    trimmed_history = _trim_history_for_budget(history_turns)
    repo_text = (
        repository_context_text[:3200]
        if len(repository_context_text) > 3200
        else repository_context_text
    )
    graph_text = _trim_graph_context(graph_context_text, max_chars=3200)

    total_char_cap = max(2200, max_prompt_tokens * 3)
    desired_context_chars = min(max_context_chars, max(1000, (total_char_cap * 45) // 100))

    def _compute_non_context() -> int:
        return (
            len(question)
            + len(repo_text)
            + len(graph_text)
            + sum(len(t["content"]) for t in trimmed_history)
            + 2700
        )

    # Prefer trimming older chat turns over starving retrieved code/Jira evidence chunks
    while trimmed_history and (total_char_cap - _compute_non_context()) < desired_context_chars:
        trimmed_history.pop(0)

    non_context_chars = _compute_non_context()
    context_floor = min(800, max_context_chars)
    context_budget = min(
        max_context_chars,
        max(context_floor, total_char_cap - non_context_chars),
    )

    grounded = construct_grounded_context(
        deduped_chunks, max_context_chars=context_budget
    )
    messages = build_rag_messages(
        question=question,
        context_text=grounded.context_text,
        project_name=project_name,
        history=trimmed_history,
        graph_context_text=graph_text,
        repository_context_text=repo_text,
    )

    while trimmed_history and _estimate_prompt_tokens(messages) > max_prompt_tokens:
        trimmed_history.pop(0)
        messages = build_rag_messages(
            question=question,
            context_text=grounded.context_text,
            project_name=project_name,
            history=trimmed_history,
            graph_context_text=graph_text,
            repository_context_text=repo_text,
        )

    est_after_history = _estimate_prompt_tokens(messages)
    if est_after_history > max_prompt_tokens:
        graph_text = _trim_graph_context(graph_text, max_chars=900)
        excess_chars = (est_after_history - max_prompt_tokens) * 3 + 180
        tighter_floor = min(600, max_context_chars)
        tighter_budget = min(max_context_chars, max(tighter_floor, len(grounded.context_text) - excess_chars))
        grounded = construct_grounded_context(
            deduped_chunks, max_context_chars=tighter_budget
        )
        messages = build_rag_messages(
            question=question,
            context_text=grounded.context_text,
            project_name=project_name,
            history=trimmed_history,
            graph_context_text=graph_text,
            repository_context_text=repo_text,
        )

    est_tokens = _estimate_prompt_tokens(messages)
    safe_max_tokens = configured_max_tokens
    if tpm_limit > 0:
        safe_max_tokens = max(
            1024,
            min(configured_max_tokens, tpm_limit - est_tokens - 256),
        )
    return grounded, messages, safe_max_tokens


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

    last_assistant_turn = next(
        (t["content"] for t in reversed(history_turns) if t["role"] == MessageRole.ASSISTANT),
        "",
    )
    prev_user_question = next(
        (t["content"] for t in reversed(history_turns) if t["role"] == MessageRole.USER),
        "",
    )
    asked_contrib_type = _is_contributor_clarification_message(last_assistant_turn)
    requested_contrib_type = _extract_contributor_type_preference(normalized_question)
    is_direct_contrib_q = _is_contributor_question(normalized_question)
    is_contrib_followup = asked_contrib_type and (
        requested_contrib_type is not None or len(normalized_question.split()) <= 5
    )
    ask_contributor_type = (
        (is_direct_contrib_q and requested_contrib_type is None)
        or (is_contrib_followup and requested_contrib_type is None)
    )

    is_general_followup = False
    followup_prev_q = ""
    followup_prev_a = ""
    if not is_contrib_followup and not is_direct_contrib_q:
        is_general_followup, followup_prev_q, followup_prev_a = is_clarification_followup(
            normalized_question,
            history_turns,
        )

    if is_contrib_followup and prev_user_question:
        retrieval_query = (
            f"{prev_user_question} contributor type {requested_contrib_type or normalized_question}".strip()
        )
    elif is_general_followup:
        retrieval_query = build_followup_retrieval_query(
            normalized_question,
            followup_prev_q,
            followup_prev_a,
        )
    else:
        retrieval_query = normalized_question

    is_code_view_request = wants_full_code_display(normalized_question)
    active_ctx = extract_active_conversation_context(conversation)
    line_ranges = extract_line_ranges(normalized_question)
    q_intents = _extract_intents(normalized_question)
    q_jira_keys = extract_jira_issue_keys(normalized_question)
    q_jira_urls = extract_jira_urls(normalized_question)
    explicit_file_targets = [*q_intents["file_paths"], *q_intents["bare_filenames"]]
    has_explicit_entity = bool(
        explicit_file_targets
        or q_intents["pr_numbers"]
        or q_intents["issue_numbers"]
        or q_jira_keys
        or q_jira_urls
        or q_intents["shas"]
        or q_intents["branches"]
    )
    is_jira_recency_q = bool(
        not q_jira_keys
        and not q_jira_urls
        and detect_jira_recency_intent(normalized_question)
    )
    is_repo_wide_query = bool(
        is_direct_contrib_q
        or is_contrib_followup
        or is_jira_recency_q
        or q_intents["wants_ci"]
        or q_intents["wants_security"]
        or q_intents["wants_collaborators"]
        or re.search(
            r"\b(languages?|latest\s+commit|last\s+commit|recent\s+prs?|recent\s+pull\s+requests?|"
            r"branches|releases|contributors?|top\s+authors?)\b",
            normalized_question,
            re.IGNORECASE,
        )
    )
    is_anaphoric = has_anaphoric_or_followup_reference(normalized_question)
    ctx_plan = contextualize_followup_query(
        question=retrieval_query,
        active_ctx=active_ctx,
        project=project,
        history_turns=history_turns,
        has_explicit_entity=has_explicit_entity,
        is_repo_wide=is_repo_wide_query,
        is_general_followup=is_general_followup,
    )
    carry_active_context = bool(
        is_anaphoric or is_code_view_request or ctx_plan["carry_active_context"]
    )
    retrieval_query = ctx_plan["retrieval_query"]
    carried_subject_notes: list[str] = list(ctx_plan["carried_notes"])

    primary_subject = active_ctx.get("primary_subject")
    prefer_non_file_subject = (
        isinstance(primary_subject, tuple)
        and primary_subject[0] in {"pr", "issue", "jira", "commit"}
        and not line_ranges
    )

    if explicit_file_targets:
        resolved_file_targets = explicit_file_targets
    elif ctx_plan["active_file_targets"] and not prefer_non_file_subject:
        resolved_file_targets = ctx_plan["active_file_targets"][:1]
    elif (
        carry_active_context
        and active_ctx["file_paths"]
        and not has_explicit_entity
        and not prefer_non_file_subject
    ):
        resolved_file_targets = active_ctx["file_paths"][:1]
        if f"Active file in conversation: {resolved_file_targets[0]}" not in carried_subject_notes:
            carried_subject_notes.append(f"Active file in conversation: {resolved_file_targets[0]}")
    else:
        resolved_file_targets = (
            resolve_file_targets_from_conversation(retrieval_query, conversation=conversation)
            if is_code_view_request
            else []
        )

    if resolved_file_targets and carry_active_context:
        for tgt in resolved_file_targets:
            if tgt.lower() not in retrieval_query.lower():
                retrieval_query = f"{retrieval_query} {tgt}".strip()

    code_targets = resolved_file_targets if is_code_view_request else []

    effective_top_k = top_k or getattr(settings, "RAG_TOP_K", 8)
    min_score = getattr(settings, "RAG_MIN_SCORE", 0.0)
    candidate_limit = min(max(effective_top_k * 2, effective_top_k), 40)

    hybrid_result = hybrid_search_with_graph(
        user=user,
        project_id=project.id,
        query=retrieval_query,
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

    line_hits: list[dict] = []
    line_code_snippets: list[dict] = []
    if line_ranges and resolved_file_targets:
        line_hits, line_code_snippets = resolve_line_range_evidence(
            user=user,
            project=project,
            file_targets=resolved_file_targets,
            line_ranges=line_ranges,
            active_ctx=active_ctx,
            wants_code_viewer=is_code_view_request,
        )
        if line_hits:
            raw_results.extend(line_hits)

    file_hits, file_notes, matched_file_targets = expand_targeted_file_chunks(
        project=project,
        question=retrieval_query,
    )
    if file_hits:
        raw_results.extend(file_hits)

    resolved_embedder = embedding_service or hybrid_search_service.get_embedding_service()
    resolved_qdrant = qdrant_service or hybrid_search_service.get_qdrant_service()
    on_demand_hits, on_demand_notes = lookup_and_cache_github_evidence(
        user=user,
        project=project,
        question=retrieval_query,
        existing_vector_hits=raw_results,
        embedding_service=resolved_embedder,
        qdrant_service=resolved_qdrant,
        force_contributors=bool(is_direct_contrib_q or is_contrib_followup),
        already_matched_file_targets=matched_file_targets,
    )
    if on_demand_hits:
        raw_results.extend(on_demand_hits)

    jira_impact = lookup_jira_and_impact_evidence(
        user=user,
        project=project,
        question=retrieval_query,
        active_jira_keys=ctx_plan["active_jira_keys"],
        carried_from_context=carry_active_context,
        existing_hits=raw_results,
        embedding_service=resolved_embedder,
        qdrant_service=resolved_qdrant,
        candidate_limit=candidate_limit,
    )
    jira_hits = jira_impact["extra_hits"]
    if jira_hits:
        raw_results.extend(jira_hits)

    code_snippets: list[dict] = []
    if is_code_view_request and line_code_snippets:
        code_snippets = line_code_snippets
    elif is_code_view_request and code_targets:
        reused_full: list[dict] = []
        missing_targets: list[str] = []
        for tgt in code_targets[:2]:
            cached = _find_cached_snippet_for_target(tgt, active_ctx.get("cached_snippets") or {})
            if cached and int(cached.get("start_line") or 1) == 1 and not cached.get("truncated"):
                reused_full.append(cached)
            else:
                missing_targets.append(tgt)
        fetched_full = (
            fetch_full_file_source_for_chat(
                user=user,
                project=project,
                targets=missing_targets,
            )
            if missing_targets
            else []
        )
        code_snippets = [*reused_full, *fetched_full][:2]

    has_jira_focus = bool(jira_impact["active_jira_keys"]) and not is_repo_wide_query
    is_file_focused = bool(
        (matched_file_targets or line_hits or (is_code_view_request and code_snippets))
        and not is_direct_contrib_q
        and not is_contrib_followup
    )

    combined_notes = [*carried_subject_notes, *file_notes, *on_demand_notes, *jira_impact["notes"]]
    extra_hits_count = len(line_hits) + len(file_hits) + len(on_demand_hits) + len(jira_hits)
    dedup_max_chunks = (
        max(effective_top_k, min(40, extra_hits_count + 6))
        if extra_hits_count > 0
        else effective_top_k
    )
    deduped_chunks = deduplicate_retrieved_chunks(
        raw_results,
        min_score=min_score,
        max_chunks=dedup_max_chunks,
    )
    graph_context = hybrid_result["graph_context"]
    graph_context_text = format_graph_context_text(graph_context)
    if jira_impact["jira_context_text"]:
        graph_context_text = (
            f"{jira_impact['jira_context_text']}\n\n{graph_context_text}".strip()
            if graph_context_text
            else jira_impact["jira_context_text"]
        )
    if is_file_focused:
        graph_context_text = _trim_graph_context(graph_context_text, max_chars=900)
    elif has_jira_focus:
        graph_context_text = _trim_graph_context(graph_context_text, max_chars=1500)
    repository_context_text = _build_repository_context_text(
        project,
        selected_contributor_type=requested_contrib_type if (is_direct_contrib_q or is_contrib_followup) else None,
        ask_contributor_type=ask_contributor_type,
        original_contributor_question=prev_user_question if is_contrib_followup else "",
        followup_resolution=(
            (followup_prev_q, followup_prev_a, normalized_question)
            if is_general_followup
            else None
        ),
        question_for_scope_check=retrieval_query,
        compact_for_targeted_file=bool(is_file_focused or has_jira_focus),
    )
    if code_snippets:
        attached_desc = ", ".join(
            f"{s['file_path']} ({s['shown_line_count']}/{s['line_count']} lines)"
            for s in code_snippets
        )
        repository_context_text = (
            f"{repository_context_text}\n\n"
            "Full Source Code Viewer Attached:\n"
            f"- The complete source code for {attached_desc} is attached directly in the scrollable code viewer below your answer.\n"
            "- Provide a concise, grounded summary and highlight key parts with inline [C#] citations; do NOT manually re-type or omit lines with '...'."
        ).strip()
    if combined_notes:
        notes_block = "\n".join(f"- {note}" for note in combined_notes)
        repository_context_text = (
            f"{repository_context_text}\n\nOn-Demand GitHub Lookup Notes:\n{notes_block}".strip()
        )

    max_context_chars = int(getattr(settings, "RAG_MAX_CONTEXT_CHARS", 11000) or 11000)
    max_prompt_tokens = int(getattr(settings, "RAG_MAX_PROMPT_TOKENS", 4500) or 4500)
    configured_max_tokens = int(getattr(settings, "GROQ_MAX_TOKENS", 2048) or 2048)
    tpm_limit = int(getattr(settings, "GROQ_TPM_LIMIT", 8000) or 0)

    grounded, messages, safe_max_tokens = _build_budgeted_rag_request(
        question=normalized_question,
        project_name=project.name,
        deduped_chunks=deduped_chunks,
        history_turns=history_turns,
        graph_context_text=graph_context_text,
        repository_context_text=repository_context_text,
        max_context_chars=max_context_chars,
        max_prompt_tokens=max_prompt_tokens,
        configured_max_tokens=configured_max_tokens,
        tpm_limit=tpm_limit,
    )

    try:
        llm_response = provider.generate(
            messages=messages,
            max_tokens=safe_max_tokens,
        )
    except LLMAPIError as exc:
        is_413 = _is_groq_payload_too_large_error(exc)
        is_empty_len = isinstance(exc, LLMEmptyLengthError) or (
            "reaching max_tokens limit" in str(exc).lower()
        )
        if not is_413 and not is_empty_len:
            raise _map_llm_error(exc) from exc

        if is_413:
            # Automatic fallback retry if actual provider tokenizer exceeded our conservative budget
            retry_context_chars = max(450, min(max_context_chars // 2, len(grounded.context_text) // 2))
            retry_prompt_tokens = max(700, min(max_prompt_tokens // 2, _estimate_prompt_tokens(messages) // 2))
            retry_configured_max = min(configured_max_tokens, 1536)
        else:
            # Reasoning model hit max_tokens before emitting text: trim prompt to free completion tokens
            retry_context_chars = max(1200, (len(grounded.context_text) * 2) // 3)
            retry_prompt_tokens = max(1400, min(max_prompt_tokens, 2800))
            retry_configured_max = max(configured_max_tokens, 4096)

        grounded, messages, retry_max_tokens = _build_budgeted_rag_request(
            question=normalized_question,
            project_name=project.name,
            deduped_chunks=deduped_chunks,
            history_turns=[],
            graph_context_text=_trim_graph_context(graph_context_text, max_chars=800),
            repository_context_text=repository_context_text[:1400],
            max_context_chars=retry_context_chars,
            max_prompt_tokens=retry_prompt_tokens,
            configured_max_tokens=retry_configured_max,
            tpm_limit=tpm_limit,
        )
        final_retry_max = min(retry_max_tokens, 1536) if is_413 else retry_max_tokens
        try:
            if not is_413 and isinstance(provider, GroqLLMProvider):
                llm_response = provider.generate(
                    messages=messages,
                    max_tokens=final_retry_max,
                    reasoning_effort="low",
                )
            else:
                llm_response = provider.generate(
                    messages=messages,
                    max_tokens=final_retry_max,
                )
        except LLMError as retry_exc:
            raise _map_llm_error(retry_exc) from retry_exc
    except LLMError as exc:
        raise _map_llm_error(exc) from exc

    citations = extract_referenced_citations(llm_response.content, grounded.evidences)
    repo_map = {
        str(repo.id): (repo.repository_url, repo.default_branch)
        for repo in Repository.objects.filter(project=project).only("id", "repository_url", "default_branch")
    }
    citations = enrich_citations_with_github_urls(citations, repo_map)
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
            code_snippets=code_snippets,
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
