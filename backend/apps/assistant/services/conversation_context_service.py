"""Conversation working-context carryover and exact line-range slicing for multi-turn chat."""

import re

from django.db.models import Q

from apps.assistant.services.github_ondemand_service import (
    _extract_intents,
    _score_code_file_chunks,
    fetch_full_file_source_for_chat,
)
from apps.ingestion.models import Repository, RepositoryProvider
from apps.knowledge_base.models import CacheTier, DocumentChunk
from core.rag.context_builder import build_github_citation_url

_LINE_RANGE_RE = re.compile(
    r"(?:(?<![A-Za-z0-9_])#?L|\blines?\s*(?:no\.?|number|#)?\s*)(\d{1,6})"
    r"(?:\s*(?:-|–|to)\s*(?:lines?\s*(?:no\.?|number|#)?\s*|#?L)?(\d{1,6}))?\b",
    re.IGNORECASE,
)

_ANAPHORIC_FOLLOWUP_RE = re.compile(
    r"\b(this\s+file|that\s+file|the\s+file|this\s+class|that\s+class|this\s+method|that\s+method|"
    r"this\s+pr|that\s+pr|the\s+pr|this\s+pull\s+request|that\s+pull\s+request|"
    r"this\s+issue|that\s+issue|this\s+commit|that\s+commit|this\s+repo|that\s+repo|"
    r"in\s+it|of\s+it|from\s+it|about\s+it|(?:did|does|was|were|is|has|had)\s+it|it\s+change|"
    r"its\s+methods|its\s+fields|those\s+lines|these\s+lines|"
    r"rest\s+of\s+the\s+file|remaining\s+methods|more\s+methods)\b",
    re.IGNORECASE,
)


def extract_line_ranges(question: str) -> list[tuple[int, int]]:
    """Extract normalized 1-based inclusive `(start_line, end_line)` spans from a question."""
    ranges: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for m in _LINE_RANGE_RE.finditer(question or ""):
        start = max(1, int(m.group(1)))
        end = max(1, int(m.group(2))) if m.group(2) else start
        if end < start:
            start, end = end, start
        pair = (start, end)
        if pair not in seen:
            seen.add(pair)
            ranges.append(pair)
    return ranges


def has_anaphoric_or_followup_reference(question: str) -> bool:
    """Return True when a question references an active file/PR/issue/line-range from context."""
    q = (question or "").strip()
    if not q:
        return False
    if extract_line_ranges(q):
        return True
    return bool(_ANAPHORIC_FOLLOWUP_RE.search(q))


def extract_active_conversation_context(conversation) -> dict:
    """Inspect recent conversation turns, citations, and code_snippets to track active subjects."""
    empty = {
        "file_paths": [],
        "pr_numbers": [],
        "issue_numbers": [],
        "shas": [],
        "branches": [],
        "cached_snippets": {},
        "last_subject_question": "",
    }
    if conversation is None:
        return empty

    recent_msgs = list(conversation.messages.order_by("-created_at")[:8])
    file_paths: list[str] = []
    pr_numbers: list[int] = []
    issue_numbers: list[int] = []
    shas: list[str] = []
    branches: list[str] = []
    cached_snippets: dict[str, dict] = {}
    last_subject_question = ""
    primary_subject: tuple[str, str] | None = None

    for msg in recent_msgs:
        is_user_msg = getattr(msg, "role", "") == "user"
        for snip in getattr(msg, "code_snippets", None) or []:
            fpath = str((snip or {}).get("file_path") or "").strip()
            if fpath:
                if snip.get("content") and str(snip.get("source") or "") == "github":
                    snip_start = int(snip.get("start_line") or 1)
                    existing = cached_snippets.get(fpath)
                    # Prefer full-file (start_line == 1) and non-truncated cached snippets over partial slices
                    if existing is None or (
                        snip_start == 1
                        and (
                            int(existing.get("start_line") or 1) > 1
                            or (existing.get("truncated") and not snip.get("truncated"))
                            or len(str(snip.get("content") or "")) > len(str(existing.get("content") or ""))
                        )
                    ):
                        cached_snippets[fpath] = snip
                if fpath not in file_paths:
                    file_paths.append(fpath)
                if primary_subject is None:
                    primary_subject = ("file", fpath)

        for cite in getattr(msg, "citations", None) or []:
            if not isinstance(cite, dict):
                continue
            fpath = str(cite.get("file_path") or "").strip()
            doc_type = str(cite.get("document_type") or "").strip().lower()
            pr_val = str(cite.get("pr_number") or "").strip()
            issue_val = str(cite.get("issue_key") or "").strip().lstrip("#")
            sha_val = str(cite.get("commit_sha") or "").strip()
            if fpath and not fpath.startswith("github/") and fpath not in file_paths:
                file_paths.append(fpath)
                if primary_subject is None and doc_type not in {"pull_request", "commit", "github_issue", "jira_issue"}:
                    primary_subject = ("file", fpath)
            if pr_val.isdigit():
                if int(pr_val) not in pr_numbers:
                    pr_numbers.append(int(pr_val))
                if primary_subject is None:
                    primary_subject = ("pr", pr_val)
            if issue_val.isdigit():
                if int(issue_val) not in issue_numbers:
                    issue_numbers.append(int(issue_val))
                if primary_subject is None:
                    primary_subject = ("issue", issue_val)
            if sha_val:
                if sha_val not in shas:
                    shas.append(sha_val)
                if primary_subject is None and doc_type == "commit":
                    primary_subject = ("commit", sha_val)

        intents = _extract_intents(getattr(msg, "content", "") or "")
        # Only track filenames mentioned in text when the user explicitly asked about them,
        # not incidental filenames mentioned inside an assistant PR/commit summary.
        if is_user_msg:
            for p in [*intents["file_paths"], *intents["bare_filenames"]]:
                if p not in file_paths:
                    file_paths.append(p)
                if primary_subject is None:
                    primary_subject = ("file", p)
        for pr_n in intents["pr_numbers"]:
            if pr_n not in pr_numbers:
                pr_numbers.append(pr_n)
            if is_user_msg and primary_subject is None:
                primary_subject = ("pr", str(pr_n))
        for iss_n in intents["issue_numbers"]:
            if iss_n not in issue_numbers:
                issue_numbers.append(iss_n)
            if is_user_msg and primary_subject is None:
                primary_subject = ("issue", str(iss_n))
        for sha in intents["shas"]:
            if sha not in shas:
                shas.append(sha)
            if is_user_msg and primary_subject is None:
                primary_subject = ("commit", sha)
        for b in intents["branches"]:
            if b not in branches:
                branches.append(b)

        if (
            not last_subject_question
            and is_user_msg
            and (
                intents["file_paths"]
                or intents["bare_filenames"]
                or intents["pr_numbers"]
                or intents["issue_numbers"]
                or intents["shas"]
            )
        ):
            last_subject_question = (msg.content or "").strip()

    return {
        "file_paths": file_paths[:5],
        "pr_numbers": pr_numbers[:3],
        "issue_numbers": issue_numbers[:3],
        "shas": shas[:3],
        "branches": branches[:2],
        "cached_snippets": cached_snippets,
        "last_subject_question": last_subject_question,
        "primary_subject": primary_subject,
    }


def _find_cached_snippet_for_target(target: str, cached_snippets: dict[str, dict]) -> dict | None:
    clean = (target or "").strip().lstrip("/")
    if not clean:
        return None
    if clean in cached_snippets:
        return cached_snippets[clean]
    for fpath, snip in cached_snippets.items():
        if fpath.lower() == clean.lower() or fpath.lower().endswith(f"/{clean.lower()}"):
            return snip
    return None


def resolve_line_range_evidence(
    *,
    user,
    project,
    file_targets: list[str],
    line_ranges: list[tuple[int, int]],
    active_ctx: dict,
    wants_code_viewer: bool,
) -> tuple[list[dict], list[dict]]:
    """Slice exact requested line spans from cached snippets, GitHub raw source, or overlapping chunks.

    Returns `(priority_rag_hits, ui_code_snippets)`.
    """
    if not file_targets or not line_ranges:
        return [], []

    primary_target = file_targets[0]
    cached_snip = _find_cached_snippet_for_target(
        primary_target,
        active_ctx.get("cached_snippets") or {},
    )

    repos = list(
        Repository.objects.filter(
            project=project, provider=RepositoryProvider.GITHUB
        ).order_by("-last_synced_at", "-updated_at")[:2]
    )
    repo = repos[0] if repos else None

    rag_hits: list[dict] = []
    ui_snippets: list[dict] = []
    max_requested_end = max(end for _, end in line_ranges)

    # Check if cached_snip holds verified GitHub lines covering every requested [start, end]
    source_snip = None
    if cached_snip and cached_snip.get("content") and str(cached_snip.get("source") or "") == "github":
        cached_lines = str(cached_snip["content"]).splitlines()
        snip_start = int(cached_snip.get("start_line") or 1)
        snip_end = snip_start + len(cached_lines) - 1
        min_requested_start = min(start for start, _ in line_ranges)
        if min_requested_start >= snip_start and max_requested_end <= snip_end:
            source_snip = cached_snip

    # Otherwise fetch raw source on-demand from GitHub
    if source_snip is None:
        fetched = fetch_full_file_source_for_chat(
            user=user,
            project=project,
            targets=[primary_target],
        )
        if fetched:
            cand = fetched[0]
            if cand.get("source") == "github":
                source_snip = cand

    if source_snip and source_snip.get("content") and str(source_snip.get("source") or "") == "github":
        all_lines = str(source_snip["content"]).splitlines()
        snip_start = int(source_snip.get("start_line") or 1)
        snip_end = snip_start + len(all_lines) - 1
        exact_path = str(source_snip.get("file_path") or primary_target)
        language = str(source_snip.get("language") or "text")
        commit_sha = str(source_snip.get("commit_sha") or "")
        repo_url = repo.repository_url if repo else ""
        default_branch = repo.default_branch if repo else ""

        for idx, (req_start, req_end) in enumerate(line_ranges[:3]):
            if req_start > snip_end or req_end < snip_start:
                continue
            clamped_start = max(snip_start, req_start)
            clamped_end = min(snip_end, req_end)
            sliced_lines = all_lines[clamped_start - snip_start : clamped_end - snip_start + 1]
            raw_slice = "\n".join(sliced_lines)
            numbered_slice = "\n".join(
                f"{clamped_start + offset}: {line}"
                for offset, line in enumerate(sliced_lines)
            )
            github_url = (
                build_github_citation_url(
                    {
                        "file_path": exact_path,
                        "start_line": clamped_start,
                        "end_line": clamped_end,
                        "source_commit_sha": commit_sha,
                    },
                    repo_url,
                    default_branch=default_branch,
                )
                if repo_url
                else str(source_snip.get("github_url") or "")
            )
            rag_hits.append(
                {
                    "id": f"linerange:{exact_path}:{clamped_start}:{clamped_end}",
                    "score": round(0.9995 - idx * 0.0002, 5),
                    "via_on_demand_github": True,
                    "payload": {
                        "tenant_id": str(project.organization_id),
                        "project_id": str(project.id),
                        "chunk_id": f"linerange:{exact_path}:{clamped_start}-{clamped_end}",
                        "document_id": exact_path,
                        "repository_id": str(repo.id) if repo else "",
                        "document_type": "code",
                        "source_type": "github",
                        "source_url": github_url,
                        "language": language,
                        "file_path": exact_path,
                        "start_line": clamped_start,
                        "end_line": clamped_end,
                        "symbol_name": f"lines {clamped_start}-{clamped_end}",
                        "qualified_name": f"{exact_path} (L{clamped_start}-L{clamped_end})",
                        "source_commit_sha": commit_sha,
                        "commit_sha": commit_sha,
                        "cache_tier": CacheTier.ON_DEMAND,
                        "content": numbered_slice,
                    },
                }
            )
            if wants_code_viewer:
                ui_snippets.append(
                    {
                        "file_path": exact_path,
                        "repository_identifier": str(source_snip.get("repository_identifier") or ""),
                        "language": language,
                        "commit_sha": commit_sha,
                        "branch": str(source_snip.get("branch") or ""),
                        "start_line": clamped_start,
                        "end_line": clamped_end,
                        "line_count": len(sliced_lines),
                        "shown_line_count": len(sliced_lines),
                        "truncated": False,
                        "source": str(source_snip.get("source") or "github"),
                        "github_url": github_url,
                        "content": raw_slice,
                    }
                )
        if rag_hits:
            return rag_hits, ui_snippets

    # Fallback: query overlapping MySQL DocumentChunk rows directly for the requested line span
    clean_target = primary_target.strip().lstrip("/")
    for req_start, req_end in line_ranges[:3]:
        overlapping = list(
            DocumentChunk.objects.filter(
                project=project,
                start_line__lte=req_end,
                end_line__gte=req_start,
            )
            .filter(Q(file_path=clean_target) | Q(file_path__endswith=f"/{clean_target}"))
            .order_by("start_line")[:8]
        )
        if overlapping:
            hits = _score_code_file_chunks(overlapping, project=project)
            for idx, h in enumerate(hits):
                h["score"] = round(0.9995 - idx * 0.0002, 5)
            rag_hits.extend(hits)
            if wants_code_viewer:
                exact_path = overlapping[0].file_path
                combined_text = "\n\n".join(c.content for c in overlapping if c.content)
                commit_sha = str(
                    (overlapping[0].source_location or {}).get("source_commit_sha")
                    or (overlapping[0].metadata or {}).get("source_commit_sha")
                    or ""
                )
                repo_obj = overlapping[0].repository or repo
                github_url = (
                    build_github_citation_url(
                        {
                            "file_path": exact_path,
                            "start_line": overlapping[0].start_line,
                            "end_line": overlapping[-1].end_line,
                            "source_commit_sha": commit_sha,
                        },
                        repo_obj.repository_url,
                        default_branch=repo_obj.default_branch,
                    )
                    if repo_obj
                    else ""
                )
                ui_snippets.append(
                    {
                        "file_path": exact_path,
                        "repository_identifier": repo_obj.repository_identifier if repo_obj else "",
                        "language": overlapping[0].language,
                        "commit_sha": commit_sha[:12],
                        "branch": repo_obj.default_branch if repo_obj else "",
                        "start_line": overlapping[0].start_line,
                        "end_line": overlapping[-1].end_line,
                        "line_count": len(combined_text.splitlines()),
                        "shown_line_count": len(combined_text.splitlines()),
                        "truncated": False,
                        "source": "chunks",
                        "github_url": github_url,
                        "content": combined_text,
                    }
                )
    return rag_hits, ui_snippets
