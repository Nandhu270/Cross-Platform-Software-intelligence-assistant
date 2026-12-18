"""On-demand GitHub lookup, parsing, chunking, and Tier-2 LRU Qdrant caching for AI assistant queries."""

import hashlib
import json
import logging
import re

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.ingestion.models import Repository, RepositoryProvider
from apps.ingestion.services.github_auth_service import get_user_github_token
from apps.ingestion.services.github_context_service import (
    normalize_commit_payload,
    normalize_issue_payload,
    normalize_pr_payload,
)
from apps.knowledge_base.models import (
    CacheTier,
    DocumentChunk,
    ExternalSourceDocument,
    ExternalSourceType,
    IndexingStatus,
    VectorIndexEntry,
)
from apps.knowledge_base.services.chunking_service import get_chunking_config
from apps.knowledge_base.services.embedding_service import EmbeddingService
from apps.knowledge_base.services.indexing_service import index_chunk_collection
from apps.knowledge_base.services.multi_source_service import ingest_external_source
from apps.knowledge_base.services.qdrant_service import QdrantService
from core.chunking.models import canonical_document_from_parse_result
from core.chunking.pipeline import build_default_chunking_router
from core.ingestion.filters import UnsafeRepositoryPathError, is_binary_content, sanitize_relative_path
from core.ingestion.github_client import (
    GitHubClient,
    GitHubClientError,
    GitHubUnauthorizedError,
)
from core.ingestion.github_url import parse_github_repository_url
from core.parsing.pipeline import build_default_parser_registry, parse_source_content
from core.rag.context_builder import build_github_citation_url

logger = logging.getLogger(__name__)

_PR_RE = re.compile(r"(?:\bpull\s+request\b|\bpr\b)\s*#?(\d{1,7})\b", re.IGNORECASE)
_ISSUE_RE = re.compile(r"(?:\bissue\b)\s*#?(\d{1,7})\b", re.IGNORECASE)
_SHA_RE = re.compile(r"\b([0-9a-f]{7,40})\b", re.IGNORECASE)
_BRANCH_RE = re.compile(
    r"(?:on|from|in)\s+branch\s+[`'\"]?([A-Za-z0-9._/\-]+)[`'\"]?|\bbranch\s+[`'\"]?([A-Za-z0-9._/\-]+)[`'\"]?",
    re.IGNORECASE,
)
_FILE_PATH_RE = re.compile(
    r"\b([A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]+)+\.[A-Za-z0-9]{1,8})\b"
)
_GITHUB_BLOB_URL_RE = re.compile(
    r"https?://github\.com/[^/\s]+/[^/\s]+/blob/[^/\s]+/([^\s#?]+)",
    re.IGNORECASE,
)
_GITHUB_PR_URL_RE = re.compile(
    r"https?://github\.com/[^/\s]+/[^/\s]+/pull/(\d{1,7})\b",
    re.IGNORECASE,
)
_GITHUB_ISSUE_URL_RE = re.compile(
    r"https?://github\.com/[^/\s]+/[^/\s]+/issues/(\d{1,7})\b",
    re.IGNORECASE,
)
_GITHUB_COMMIT_URL_RE = re.compile(
    r"https?://github\.com/[^/\s]+/[^/\s]+/commit/([0-9a-f]{7,40})\b",
    re.IGNORECASE,
)
_BARE_FILENAME_RE = re.compile(
    r"(?<![/.\w\-])([A-Za-z0-9_.\-]+\.(?:py|js|jsx|ts|tsx|java|kt|kts|cpp|cc|cxx|hpp|h|c|cs|go|rs|rb|php|swift|scala|sql|sh|bash|yaml|yml|json|xml|md|txt|html|css|scss|gradle|toml|ini|cfg|properties|proto|graphql))\b",
    re.IGNORECASE,
)
_SHOW_CODE_RE = re.compile(
    r"\b(?:show|give|get|retrieve|display|print|view|fetch|read|paste|output|return)\b[^.?]{0,45}"
    r"\b(?:full\s+|entire\s+|complete\s+|whole\s+|all\s+(?:the\s+)?)?(?:source\s+)?(?:code|file|contents?)\b"
    r"|\b(?:show|give|get|retrieve|display|print|view|fetch|paste|output|return)\b[^.?]{0,25}\blines?\s*(?:no\.?|number|#)?\s*\d+\b"
    r"|\b(?:full|entire|complete|whole|all)\s+(?:the\s+)?(?:source\s+)?code\b",
    re.IGNORECASE,
)
_FILE_HISTORY_RE = re.compile(
    r"\b(last\s+commit|latest\s+commit|recent\s+commits?|commit\s+history|commits?\s+(?:on|in|to|for)|"
    r"when\s+was\b.{0,45}\b(?:commit|modified|changed|updated|edited|touched)|"
    r"who\s+(?:last\s+)?(?:committed|modified|changed|updated|edited|touched)|"
    r"last\s+(?:modified|changed|updated|edited|touched)|git\s+log)\b",
    re.IGNORECASE,
)
_FILE_DIFF_RE = re.compile(
    r"\b(what\s+changed|what\s+was\s+changed|diff|changes\s+(?:in|made)|patch)\b",
    re.IGNORECASE,
)


def wants_full_code_display(question: str) -> bool:
    """Return True when the user explicitly requests to view/retrieve a file's full source code."""
    return bool(_SHOW_CODE_RE.search(question or ""))


def resolve_file_targets_from_conversation(question: str, conversation=None) -> list[str]:
    """Resolve explicit file paths/filenames from the question or recent conversation turns."""
    intents = _extract_intents(question)
    direct = [*intents["file_paths"], *intents["bare_filenames"]]
    if direct or conversation is None:
        return direct

    recent_msgs = list(conversation.messages.order_by("-created_at")[:6])
    for msg in recent_msgs:
        for cite in msg.citations or []:
            fpath = str((cite or {}).get("file_path") or "").strip()
            if fpath and not fpath.startswith("github/"):
                return [fpath]
        msg_intents = _extract_intents(msg.content or "")
        found = [*msg_intents["file_paths"], *msg_intents["bare_filenames"]]
        if found:
            return found[:1]
    return []


def _default_github_client(access_token: str | None) -> GitHubClient:
    return GitHubClient(
        access_token=access_token,
        base_url=settings.GITHUB_API_BASE_URL,
        timeout_seconds=settings.GITHUB_REQUEST_TIMEOUT_SECONDS,
    )


def _extract_intents(question: str) -> dict:
    q = question or ""
    pr_numbers = [int(m) for m in _PR_RE.findall(q)] + [int(m) for m in _GITHUB_PR_URL_RE.findall(q)]
    issue_numbers = [int(m) for m in _ISSUE_RE.findall(q)] + [int(m) for m in _GITHUB_ISSUE_URL_RE.findall(q)]
    shas = [
        m for m in _SHA_RE.findall(q)
        if not m.isdigit()  # Avoid treating ordinary integers as commit SHAs
    ] + list(_GITHUB_COMMIT_URL_RE.findall(q))
    branches: list[str] = []
    for g1, g2 in _BRANCH_RE.findall(q):
        val = (g1 or g2 or "").strip()
        if val and val.lower() not in {"is", "the", "a", "an", "for", "of", "and"}:
            branches.append(val)

    blob_paths = [p.strip("/") for p in _GITHUB_BLOB_URL_RE.findall(q) if p.strip("/")]
    q_without_urls = re.sub(r"https?://\S+", " ", q)
    raw_paths = [
        p for p in _FILE_PATH_RE.findall(q_without_urls)
        if not p.startswith("http") and "://" not in p
    ]
    file_paths = list(dict.fromkeys([*blob_paths, *raw_paths]))
    path_basenames = {p.rsplit("/", 1)[-1].lower() for p in file_paths}
    bare_filenames = [
        fn for fn in dict.fromkeys(_BARE_FILENAME_RE.findall(q_without_urls))
        if fn.lower() not in path_basenames
    ]
    q_lower = q.lower()
    wants_ci = any(k in q_lower for k in ("workflow", "github actions", "ci ", "ci/", "build status", "action run"))
    wants_security = any(k in q_lower for k in ("dependabot", "security alert", "vulnerability", "advisory", "cve"))
    wants_collaborators = any(k in q_lower for k in ("collaborator", "maintainer", "admin access"))
    wants_contributors = any(
        k in q_lower
        for k in (
            "contributor",
            "contributors",
            "contiibutor",
            "contiibutors",
            "contributer",
            "contributers",
            "contributed",
            "contributions",
            "top authors",
            "top committers",
        )
    )
    wants_file_commits = bool(_FILE_HISTORY_RE.search(q) and (file_paths or bare_filenames))
    wants_file_diff = bool(_FILE_DIFF_RE.search(q))
    return {
        "pr_numbers": list(dict.fromkeys(pr_numbers)),
        "issue_numbers": list(dict.fromkeys(issue_numbers)),
        "shas": list(dict.fromkeys(shas)),
        "branches": list(dict.fromkeys(branches)),
        "file_paths": file_paths,
        "bare_filenames": bare_filenames,
        "wants_ci": wants_ci,
        "wants_security": wants_security,
        "wants_collaborators": wants_collaborators,
        "wants_contributors": wants_contributors,
        "wants_file_commits": wants_file_commits,
        "wants_file_diff": wants_file_diff,
    }


def _classify_changed_file_priority(file_path: str) -> float:
    """Rank production code diffs ahead of unit tests, and unit tests ahead of E2E/fixture files."""
    normalized = "/" + (file_path or "").replace("\\", "/").strip().lstrip("/").lower()
    basename = normalized.rsplit("/", 1)[-1]
    if (
        "autotest" in basename
        or any(seg in normalized for seg in ("/e2e/", "-e2e/", "/scenarios/", "/fixtures/", "/snapshots/", "/mocks/", "/generator/"))
        or basename.endswith((".json", ".snap"))
    ):
        return 0.945
    if (
        any(seg in normalized for seg in ("/test/", "/tests/", "/__tests__/", "/spec/"))
        or basename.startswith("test_")
        or any(
            token in basename
            for token in ("test.", "_test.", ".test.", ".spec.")
        )
    ):
        return 0.968
    return 0.985


def _score_ondemand_chunk(chunk: DocumentChunk, default_score: float | None = None) -> float:
    """Rank record overview > production diffs > unit test diffs > E2E/fixtures > comments."""
    meta = chunk.metadata or {}
    role = str(meta.get("chunk_role") or "").strip().lower()
    if role.endswith("_overview"):
        return 0.995
    if role.endswith("_diff") or role.endswith("_detail"):
        changed_file = str(meta.get("changed_file") or chunk.file_path or "")
        base = _classify_changed_file_priority(changed_file)
        part_index = int(meta.get("part_index") or 1)
        part_penalty = min(0.008, max(0, part_index - 1) * 0.001)
        tiny_penalty = 0.01 if len((chunk.content or "").strip()) < 100 else 0.0
        return round(base - part_penalty - tiny_penalty, 4)
    if "comment" in role:
        if "[bot]" in (chunk.content or "").lower():
            return 0.89
        return 0.92
    return float(default_score if default_score is not None else 0.94)


def _chunks_to_rag_hits(
    chunks: list[DocumentChunk],
    *,
    project,
    score: float | None = None,
) -> list[dict]:
    """Serialize persisted DocumentChunk records into RAG-compatible hit dicts and update LRU telemetry."""
    if not chunks:
        return []
    now = timezone.now()
    chunk_ids = [c.chunk_id for c in chunks]
    VectorIndexEntry.objects.filter(
        project=project, chunk_id__in=chunk_ids
    ).update(last_accessed_at=now)

    out: list[dict] = []
    for c in chunks:
        meta = c.metadata or {}
        loc = c.source_location or {}
        doc_id = (
            str(c.external_source_id)
            if c.external_source_id
            else (str(c.parsed_document.source_file_id) if c.parsed_document_id else c.chunk_id)
        )
        hit_score = _score_ondemand_chunk(c, default_score=score)
        out.append(
            {
                "id": c.chunk_id,
                "score": hit_score,
                "via_on_demand_github": True,
                "payload": {
                    "tenant_id": str(project.organization_id),
                    "project_id": str(project.id),
                    "chunk_id": c.chunk_id,
                    "document_id": doc_id,
                    "repository_id": str(c.repository_id) if c.repository_id else "",
                    "external_source_id": str(c.external_source_id) if c.external_source_id else "",
                    "document_type": c.document_type,
                    "source_type": meta.get("source_type", "github"),
                    "source_url": meta.get("source_url") or loc.get("source_url") or "",
                    "language": c.language,
                    "file_path": c.file_path,
                    "start_line": c.start_line,
                    "end_line": c.end_line,
                    "symbol_name": meta.get("symbol_name", ""),
                    "qualified_name": meta.get("qualified_name", ""),
                    "source_commit_sha": str(loc.get("source_commit_sha") or meta.get("commit_sha") or ""),
                    "commit_sha": str(meta.get("commit_sha") or ""),
                    "branch": str(meta.get("branch") or ""),
                    "timestamp": str(meta.get("timestamp") or meta.get("updated_at") or meta.get("created_at") or ""),
                    "pr_number": str(meta.get("pr_number") or ""),
                    "issue_key": str(meta.get("issue_key") or ""),
                    "content_hash": c.content_hash,
                    "cache_tier": meta.get("cache_tier") or (CacheTier.ON_DEMAND if c.external_source_id else CacheTier.CORE),
                    "content": c.content,
                },
            }
        )
    return out


def _score_code_file_chunks(
    chunks: list[DocumentChunk],
    *,
    project,
) -> list[dict]:
    """Convert ordered chunks of a targeted source file into scored RAG hits (class/module overview first)."""
    if not chunks:
        return []
    hits = _chunks_to_rag_hits(chunks, project=project, score=0.985)
    for idx, (chunk, hit) in enumerate(zip(chunks, hits)):
        role = str((chunk.metadata or {}).get("chunk_role") or "").strip().lower()
        if role in {"parent_context", "module_overview", "class_overview"}:
            hit["score"] = round(0.996 - min(0.002, idx * 0.0002), 5)
        elif role == "grouped_declarations":
            hit["score"] = round(0.992 - min(0.002, idx * 0.0002), 5)
        else:
            hit["score"] = round(0.988 - min(0.03, idx * 0.0004), 5)
    return hits


def expand_targeted_file_chunks(project, question: str) -> tuple[list[dict], list[str], set[str]]:
    """Expand indexed MySQL DocumentChunks when a query explicitly references a file path or filename.

    Returns `(rag_hits, status_notes, matched_targets_lower)`.
    """
    intents = _extract_intents(question)
    targets = [*intents["file_paths"], *intents["bare_filenames"]]
    if not targets:
        return [], [], set()

    collected_hits: list[dict] = []
    notes: list[str] = []
    matched_targets: set[str] = set()

    for target in targets[:4]:
        clean_target = target.strip().lstrip("/")
        if not clean_target:
            continue
        qs = (
            DocumentChunk.objects.filter(project=project)
            .filter(Q(file_path=clean_target) | Q(file_path__endswith=f"/{clean_target}"))
            .select_related("parsed_document")
        )
        # Order solely by file_path before DISTINCT so SQL does not add start_line to DISTINCT columns.
        distinct_paths = list(
            dict.fromkeys(
                qs.order_by("file_path").values_list("file_path", flat=True).distinct()[:8]
            )
        )
        if not distinct_paths:
            continue

        matched_targets.add(clean_target.lower())
        if len(distinct_paths) == 1:
            chunks = list(qs.filter(file_path=distinct_paths[0]).order_by("start_line")[:40])
            collected_hits.extend(_score_code_file_chunks(chunks, project=project))
        else:
            for matched_path in distinct_paths[:4]:
                path_chunks = list(qs.filter(file_path=matched_path).order_by("start_line")[:4])
                collected_hits.extend(_score_code_file_chunks(path_chunks, project=project))
            notes.append(
                f"Multiple files matched `{clean_target}` in this project: {', '.join(distinct_paths[:5])}. "
                "If the user's question applies to one specific file, ask which path they mean."
            )

    return collected_hits, notes, matched_targets


def _ingest_and_cache_ondemand_code_file(
    *,
    user,
    repository: Repository,
    file_path: str,
    branch: str,
    raw_bytes: bytes,
    html_url: str = "",
    commit_sha: str = "",
    embedding_service: EmbeddingService | None = None,
    qdrant_service: QdrantService | None = None,
) -> list[DocumentChunk]:
    """Parse, chunk, persist (MySQL), and Tier-2 LRU-index an on-demand GitHub source file."""
    project = repository.project
    max_file_size = getattr(settings, "INGESTION_MAX_FILE_SIZE_BYTES", 512 * 1024)
    if len(raw_bytes) > max_file_size or is_binary_content(raw_bytes):
        return []

    clean_path = sanitize_relative_path(file_path)
    external_id = f"ondemand:file:{branch}:{clean_path}"[:255]
    content_hash = hashlib.sha256(raw_bytes).hexdigest()

    existing = ExternalSourceDocument.objects.filter(
        project=project,
        source_type=ExternalSourceType.MARKDOWN,  # fallback check across project
        external_id=external_id,
    ).first()
    if existing is None:
        existing = ExternalSourceDocument.objects.filter(
            project=project,
            external_id=external_id,
        ).first()

    if existing is not None and existing.content_hash == content_hash:
        chunks = list(DocumentChunk.objects.filter(external_source=existing).order_by("start_line"))
        if chunks:
            has_unindexed = (
                VectorIndexEntry.objects.filter(
                    project=project,
                    external_source=existing,
                    indexing_status=IndexingStatus.INDEXED,
                ).count()
                < len(chunks)
            )
            if has_unindexed:
                index_chunk_collection(
                    project=project,
                    chunks=chunks,
                    repository=repository,
                    external_source=existing,
                    default_source_type="github_ondemand",
                    embedding_service=embedding_service,
                    qdrant_service=qdrant_service,
                    cache_tier=CacheTier.ON_DEMAND,
                )
            return chunks

    registry = build_default_parser_registry()
    parse_result = parse_source_content(
        document_id=hashlib.md5(f"{project.id}:{external_id}".encode()).hexdigest(),
        file_path=clean_path,
        raw_bytes=raw_bytes,
        max_file_size_bytes=max_file_size,
        source_metadata={
            "repository_id": str(repository.id),
            "project_id": str(project.id),
            "organization_id": str(project.organization_id),
            "source_commit_sha": commit_sha,
            "branch": branch,
            "source_url": html_url,
            "cache_tier": CacheTier.ON_DEMAND,
        },
        registry=registry,
    )

    with transaction.atomic():
        source_obj, _ = ExternalSourceDocument.objects.update_or_create(
            project=project,
            source_type=ExternalSourceType.JSON
            if parse_result.language == "json"
            else ExternalSourceType.MARKDOWN,
            external_id=external_id,
            defaults={
                "repository": repository,
                "created_by": user,
                "title": f"[{branch}] {clean_path}"[:300],
                "file_path": f"{branch}:{clean_path}"[:500],
                "language": parse_result.language,
                "document_type": parse_result.document_type,
                "source_url": html_url[:1000],
                "source_timestamp": timezone.now(),
                "version": (commit_sha[:12] or branch)[:128],
                "content_hash": content_hash,
                "permissions": {"visibility": "project", "allowed_roles": ["owner", "admin", "member", "viewer"]},
                "storage_key": "",
                "parse_status": parse_result.status,
                "parsed_payload": parse_result.to_dict(),
            },
        )
        parse_result.document_id = str(source_obj.id)
        text_for_chunking = raw_bytes.decode("utf-8", errors="replace")
        chunk_config = get_chunking_config()
        router = build_default_chunking_router(config=chunk_config)
        canonical_doc = canonical_document_from_parse_result(
            parse_result,
            project_id=str(project.id),
            organization_id=str(project.organization_id),
            repository_id=str(repository.id),
            content=text_for_chunking,
            source_commit_sha=commit_sha,
        )
        canonical_chunks = router.chunk_document(canonical_doc, config=chunk_config)
        new_chunk_ids = [c.chunk_id for c in canonical_chunks]
        DocumentChunk.objects.filter(external_source=source_obj).exclude(
            chunk_id__in=new_chunk_ids
        ).delete()

        persisted_chunks: list[DocumentChunk] = []
        for c in canonical_chunks:
            loc = c.source_location
            enriched_meta = {
                **(c.metadata or {}),
                "branch": branch,
                "source_url": html_url,
                "source_type": "github_ondemand",
                "cache_tier": CacheTier.ON_DEMAND,
            }
            persisted, _ = DocumentChunk.objects.update_or_create(
                project=project,
                chunk_id=c.chunk_id,
                defaults={
                    "repository": repository,
                    "parsed_document": None,
                    "external_source": source_obj,
                    "parent_chunk_id": c.parent_chunk_id,
                    "document_type": c.document_type,
                    "language": str(enriched_meta.get("language", parse_result.language)),
                    "file_path": str(loc["file_path"]),
                    "start_line": int(loc["start_line"]),
                    "end_line": int(loc["end_line"]),
                    "token_count": int(enriched_meta.get("token_count", 0)),
                    "content": c.content,
                    "content_hash": c.content_hash,
                    "chunk_version": c.chunk_version,
                    "metadata": enriched_meta,
                    "source_location": loc,
                },
            )
            persisted_chunks.append(persisted)

    if persisted_chunks:
        index_chunk_collection(
            project=project,
            chunks=persisted_chunks,
            repository=repository,
            external_source=source_obj,
            default_source_type="github_ondemand",
            embedding_service=embedding_service,
            qdrant_service=qdrant_service,
            cache_tier=CacheTier.ON_DEMAND,
        )
    return persisted_chunks


def lookup_and_cache_github_evidence(
    *,
    user,
    project,
    question: str,
    existing_vector_hits: list[dict],
    embedding_service: EmbeddingService | None = None,
    qdrant_service: QdrantService | None = None,
    force_contributors: bool = False,
    already_matched_file_targets: set[str] | None = None,
) -> tuple[list[dict], list[str]]:
    """Fetch unindexed PRs, issues, commits, branches, CI runs, or files on demand from GitHub.

    Any newly fetched items are chunked, persisted in MySQL, and indexed into Tier-2
    (`cache_tier="on_demand"`) Qdrant storage with automatic LRU/TTL eviction.
    Returns `(new_rag_hits, status_notes)`.
    """
    if not getattr(settings, "GITHUB_ON_DEMAND_LOOKUP_ENABLED", True):
        return [], []
    repos = list(
        Repository.objects.filter(
            project=project, provider=RepositoryProvider.GITHUB
        ).order_by("-last_synced_at", "-updated_at")[:3]
    )
    if not repos:
        return [], []

    intents = _extract_intents(question)
    wants_contributors = bool(intents["wants_contributors"] or force_contributors)
    matched_targets = {t.lower() for t in (already_matched_file_targets or set())}
    missing_file_paths = [
        p for p in intents["file_paths"] if p.strip().lstrip("/").lower() not in matched_targets
    ]
    missing_bare_filenames = [
        fn for fn in intents["bare_filenames"] if fn.strip().lstrip("/").lower() not in matched_targets
    ]
    has_targeted_intent = any(
        (
            intents["pr_numbers"],
            intents["issue_numbers"],
            intents["shas"],
            intents["branches"],
            missing_file_paths,
            missing_bare_filenames,
            intents["wants_ci"],
            intents["wants_security"],
            intents["wants_collaborators"],
            wants_contributors,
            intents["wants_file_commits"],
        )
    )
    low_evidence = len(existing_vector_hits) < 2
    if not has_targeted_intent and not low_evidence:
        return [], []

    max_lookups = max(1, int(getattr(settings, "GITHUB_ON_DEMAND_MAX_LOOKUPS", 4) or 4))
    lookups_done = 0
    collected_hits: list[dict] = []
    notes: list[str] = []

    user_token = get_user_github_token(user)
    client = _default_github_client(user_token)
    try:
        for repo in repos:
            if lookups_done >= max_lookups:
                break
            try:
                repo_ref = parse_github_repository_url(repo.repository_url)
            except Exception:
                continue
            owner, repo_name = repo_ref.owner, repo_ref.repo

            # 1. Explicit PR lookups (#N beyond initial synced window)
            for pr_num in intents["pr_numbers"]:
                if lookups_done >= max_lookups:
                    break
                ext_id_candidates = [f"pr-{pr_num}", f"ondemand:pr-{pr_num}"]
                cached_doc = ExternalSourceDocument.objects.filter(
                    project=project,
                    source_type=ExternalSourceType.PULL_REQUEST,
                    external_id__in=ext_id_candidates,
                ).first()
                stale_truncated_cache = False
                if cached_doc is not None and cached_doc.external_id.startswith("ondemand:pr-"):
                    cached_meta = (cached_doc.parsed_payload or {}).get("source_metadata") or {}
                    cached_files = cached_meta.get("changed_files") or []
                    stale_truncated_cache = any(
                        isinstance(f, dict) and len(str(f.get("patch") or "")) == 1500
                        for f in cached_files
                    )
                if cached_doc is not None and not stale_truncated_cache:
                    chunks = list(DocumentChunk.objects.filter(external_source=cached_doc).order_by("start_line"))
                    collected_hits.extend(_chunks_to_rag_hits(chunks, project=project))
                    continue

                lookups_done += 1
                try:
                    pr_item = client.get_pull_request(owner, repo_name, pr_num)
                    if not pr_item:
                        continue
                    pr_files = client.list_pull_request_files(owner, repo_name, pr_num, max_items=25)
                    pr_rev_comments = client.list_pull_request_review_comments(owner, repo_name, pr_num, max_items=15)
                    pr_iss_comments = client.list_issue_comments(owner, repo_name, pr_num, max_items=15)
                    payload = normalize_pr_payload(
                        pr_item=pr_item,
                        files=pr_files,
                        review_comments=pr_rev_comments,
                        issue_comments=pr_iss_comments,
                    )
                    res = ingest_external_source(
                        user=user,
                        project_id=project.id,
                        repository_id=repo.id,
                        source_type=ExternalSourceType.PULL_REQUEST,
                        external_id=f"ondemand:pr-{pr_num}",
                        file_path=f"github/pulls/PR-{pr_num}.json",
                        title=f"PR #{pr_num}: {str(pr_item.get('title') or '').strip()}"[:300],
                        source_url=str(pr_item.get("html_url") or ""),
                        source_timestamp=str(pr_item.get("merged_at") or pr_item.get("updated_at") or pr_item.get("created_at") or "") or None,
                        version=str(pr_item.get("updated_at") or "1")[:64],
                        raw_bytes=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                        auto_index=True,
                        cache_tier=CacheTier.ON_DEMAND,
                        embedding_service=embedding_service,
                        qdrant_service=qdrant_service,
                    )
                    chunks = list(DocumentChunk.objects.filter(external_source=res["source"]).order_by("start_line"))
                    collected_hits.extend(_chunks_to_rag_hits(chunks, project=project))
                except GitHubUnauthorizedError:
                    notes.append(f"GitHub authorization denied reading PR #{pr_num} on {repo.repository_identifier}.")
                except GitHubClientError:
                    continue

            # 2. Explicit Issue lookups
            for iss_num in intents["issue_numbers"]:
                if lookups_done >= max_lookups:
                    break
                cached_doc = ExternalSourceDocument.objects.filter(
                    project=project,
                    source_type=ExternalSourceType.GITHUB_ISSUE,
                    external_id__in=[f"issue-{iss_num}", f"ondemand:issue-{iss_num}"],
                ).first()
                if cached_doc is not None:
                    chunks = list(DocumentChunk.objects.filter(external_source=cached_doc).order_by("start_line"))
                    collected_hits.extend(_chunks_to_rag_hits(chunks, project=project))
                    continue

                lookups_done += 1
                try:
                    iss_item = client.get_issue(owner, repo_name, iss_num)
                    if not iss_item:
                        continue
                    iss_comments = client.list_issue_comments(owner, repo_name, iss_num, max_items=20)
                    payload = normalize_issue_payload(issue_item=iss_item, comments=iss_comments)
                    res = ingest_external_source(
                        user=user,
                        project_id=project.id,
                        repository_id=repo.id,
                        source_type=ExternalSourceType.GITHUB_ISSUE,
                        external_id=f"ondemand:issue-{iss_num}",
                        file_path=f"github/issues/ISSUE-{iss_num}.json",
                        title=f"#{iss_num}: {str(iss_item.get('title') or '').strip()}"[:300],
                        source_url=str(iss_item.get("html_url") or ""),
                        source_timestamp=str(iss_item.get("updated_at") or iss_item.get("created_at") or "") or None,
                        version=str(iss_item.get("updated_at") or "1")[:64],
                        raw_bytes=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                        auto_index=True,
                        cache_tier=CacheTier.ON_DEMAND,
                        embedding_service=embedding_service,
                        qdrant_service=qdrant_service,
                    )
                    chunks = list(DocumentChunk.objects.filter(external_source=res["source"]).order_by("start_line"))
                    collected_hits.extend(_chunks_to_rag_hits(chunks, project=project))
                except GitHubUnauthorizedError:
                    notes.append(f"GitHub authorization denied reading Issue #{iss_num} on {repo.repository_identifier}.")
                except GitHubClientError:
                    continue

            # 3. Explicit Commit SHA lookups
            for sha in intents["shas"]:
                if lookups_done >= max_lookups:
                    break
                cached_doc = ExternalSourceDocument.objects.filter(
                    project=project,
                    source_type=ExternalSourceType.COMMIT,
                    external_id__istartswith=sha,
                ).first() or ExternalSourceDocument.objects.filter(
                    project=project,
                    source_type=ExternalSourceType.COMMIT,
                    external_id__istartswith=f"ondemand:commit-{sha}",
                ).first()
                if cached_doc is not None:
                    chunks = list(DocumentChunk.objects.filter(external_source=cached_doc).order_by("start_line"))
                    collected_hits.extend(_chunks_to_rag_hits(chunks, project=project))
                    continue

                lookups_done += 1
                try:
                    detail = client.get_commit_detail(owner, repo_name, sha)
                    if not detail or not detail.get("sha"):
                        continue
                    full_sha = str(detail["sha"])
                    payload = normalize_commit_payload(
                        commit_item=detail,
                        branch=repo.default_branch,
                        detail_item=detail,
                    )
                    commit_obj = payload.get("commit") if isinstance(payload.get("commit"), dict) else {}
                    committer = commit_obj.get("committer") if isinstance(commit_obj.get("committer"), dict) else {}
                    author = commit_obj.get("author") if isinstance(commit_obj.get("author"), dict) else {}
                    ts = str(committer.get("date") or author.get("date") or "")
                    res = ingest_external_source(
                        user=user,
                        project_id=project.id,
                        repository_id=repo.id,
                        source_type=ExternalSourceType.COMMIT,
                        external_id=f"ondemand:commit-{full_sha}",
                        file_path=f"github/commits/{full_sha[:12]}.json",
                        source_url=str(detail.get("html_url") or ""),
                        source_timestamp=ts or None,
                        version=full_sha[:12],
                        raw_bytes=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                        auto_index=True,
                        cache_tier=CacheTier.ON_DEMAND,
                        extra_metadata={"branch": repo.default_branch},
                        embedding_service=embedding_service,
                        qdrant_service=qdrant_service,
                    )
                    chunks = list(DocumentChunk.objects.filter(external_source=res["source"]).order_by("start_line"))
                    collected_hits.extend(_chunks_to_rag_hits(chunks, project=project))
                except GitHubClientError:
                    continue

            # 4. Non-default branch head lookup + explicit file lookup on branch/default
            target_branch = intents["branches"][0] if intents["branches"] else repo.default_branch
            if intents["branches"] and lookups_done < max_lookups:
                lookups_done += 1
                try:
                    branch_meta = client.get_branch_details(owner, repo_name, target_branch)
                    notes.append(
                        f"Live branch `{branch_meta.name}` on {repo.repository_identifier}: "
                        f"commit={branch_meta.sha}, date={branch_meta.commit_date or 'unknown'}, "
                        f"author={branch_meta.author_name or 'unknown'}, message={branch_meta.message.splitlines()[0][:160] if branch_meta.message else ''}"
                    )
                except GitHubClientError:
                    notes.append(f"Branch `{target_branch}` was not found on {repo.repository_identifier}.")

            resolved_history_paths: list[str] = []
            for hit in existing_vector_hits:
                h_path = str(((hit.get("payload") or {}).get("file_path")) or "").strip()
                if not h_path or h_path.startswith("github/"):
                    continue
                for tgt in [*intents["file_paths"], *intents["bare_filenames"]]:
                    clean_tgt = tgt.strip().lstrip("/").lower()
                    if h_path.lower() == clean_tgt or h_path.lower().endswith(f"/{clean_tgt}"):
                        if h_path not in resolved_history_paths:
                            resolved_history_paths.append(h_path)

            for fpath in missing_file_paths:
                if lookups_done >= max_lookups:
                    break
                lookups_done += 1
                try:
                    fetched = client.get_file_content_at_ref(
                        owner, repo_name, fpath, ref=target_branch or ""
                    )
                    if fetched is not None:
                        raw_bytes, html_url = fetched
                        chunks = _ingest_and_cache_ondemand_code_file(
                            user=user,
                            repository=repo,
                            file_path=fpath,
                            branch=target_branch or repo.default_branch or "HEAD",
                            raw_bytes=raw_bytes,
                            html_url=html_url,
                            embedding_service=embedding_service,
                            qdrant_service=qdrant_service,
                        )
                        collected_hits.extend(_score_code_file_chunks(chunks[:40], project=project))
                        if fpath not in resolved_history_paths:
                            resolved_history_paths.append(fpath)
                except (GitHubClientError, UnsafeRepositoryPathError):
                    continue

            for fname in missing_bare_filenames:
                if lookups_done >= max_lookups:
                    break
                lookups_done += 1
                try:
                    matches = client.search_repository_code(
                        owner, repo_name, f"filename:{fname}", max_items=3
                    )
                    exact_matches = [
                        m for m in matches
                        if str(m.get("path") or "").rsplit("/", 1)[-1].lower() == fname.lower()
                    ]
                    if not exact_matches:
                        continue
                    for match in exact_matches[: 1 if len(exact_matches) == 1 else 2]:
                        if lookups_done >= max_lookups:
                            break
                        lookups_done += 1
                        fetched = client.get_file_content_at_ref(
                            owner, repo_name, match["path"], ref=target_branch or ""
                        )
                        if fetched is not None:
                            raw_bytes, html_url = fetched
                            chunks = _ingest_and_cache_ondemand_code_file(
                                user=user,
                                repository=repo,
                                file_path=match["path"],
                                branch=target_branch or repo.default_branch or "HEAD",
                                raw_bytes=raw_bytes,
                                html_url=html_url or match.get("html_url", ""),
                                embedding_service=embedding_service,
                                qdrant_service=qdrant_service,
                            )
                            slice_cap = 40 if len(exact_matches) == 1 else 4
                            collected_hits.extend(_score_code_file_chunks(chunks[:slice_cap], project=project))
                            if match["path"] not in resolved_history_paths:
                                resolved_history_paths.append(match["path"])
                    if len(exact_matches) > 1:
                        notes.append(
                            f"Multiple files named `{fname}` matched on GitHub: {', '.join(m['path'] for m in exact_matches)}. "
                            "Ask the user which file path they mean if the question targets only one."
                        )
                except (GitHubClientError, UnsafeRepositoryPathError):
                    continue

            # 4b. On-demand per-file commit history (+ optional latest commit diff)
            file_commits_found = False
            if intents["wants_file_commits"] and lookups_done < max_lookups:
                for tgt in [*intents["file_paths"], *intents["bare_filenames"]]:
                    if not resolved_history_paths and "/" in tgt:
                        resolved_history_paths.append(tgt.strip().lstrip("/"))
                for h_path in resolved_history_paths[:1]:
                    if lookups_done >= max_lookups:
                        break
                    lookups_done += 1
                    try:
                        file_commits = client.list_commits(
                            owner,
                            repo_name,
                            branch=target_branch or "",
                            path=h_path,
                            max_items=5,
                        )
                        if file_commits:
                            file_commits_found = True
                            commit_lines = []
                            for c_item in file_commits[:5]:
                                c_sha = str(c_item.get("sha") or "")
                                c_obj = c_item.get("commit") if isinstance(c_item.get("commit"), dict) else {}
                                c_author = c_obj.get("author") if isinstance(c_obj.get("author"), dict) else {}
                                c_comm = c_obj.get("committer") if isinstance(c_obj.get("committer"), dict) else {}
                                gh_author = c_item.get("author") if isinstance(c_item.get("author"), dict) else {}
                                author_name = str(
                                    c_author.get("name") or gh_author.get("login") or "unknown"
                                )
                                c_date = str(c_author.get("date") or c_comm.get("date") or "unknown")
                                c_msg = str(c_obj.get("message") or "").splitlines()[0][:180]
                                c_url = str(c_item.get("html_url") or "")
                                commit_lines.append(
                                    f"  - {c_sha[:12]} | date={c_date} | author={author_name} | message=\"{c_msg}\" | url={c_url}"
                                )
                            notes.append(
                                f"Latest GitHub commits modifying `{h_path}` on branch `{target_branch or repo.default_branch}` (newest first):\n"
                                + "\n".join(commit_lines)
                            )

                            latest_sha = str(file_commits[0].get("sha") or "")
                            if intents["wants_file_diff"] and latest_sha and lookups_done < max_lookups:
                                cached_commit = ExternalSourceDocument.objects.filter(
                                    project=project,
                                    source_type=ExternalSourceType.COMMIT,
                                    external_id__istartswith=latest_sha,
                                ).first() or ExternalSourceDocument.objects.filter(
                                    project=project,
                                    source_type=ExternalSourceType.COMMIT,
                                    external_id__istartswith=f"ondemand:commit-{latest_sha}",
                                ).first()
                                if cached_commit is not None:
                                    c_chunks = list(
                                        DocumentChunk.objects.filter(external_source=cached_commit).order_by("start_line")
                                    )
                                    collected_hits.extend(_chunks_to_rag_hits(c_chunks, project=project))
                                else:
                                    lookups_done += 1
                                    detail = client.get_commit_detail(owner, repo_name, latest_sha)
                                    if detail and detail.get("sha"):
                                        c_payload = normalize_commit_payload(
                                            commit_item=detail,
                                            branch=target_branch or repo.default_branch,
                                            detail_item=detail,
                                        )
                                        c_meta = c_payload.get("commit") if isinstance(c_payload.get("commit"), dict) else {}
                                        c_comm = c_meta.get("committer") if isinstance(c_meta.get("committer"), dict) else {}
                                        c_auth = c_meta.get("author") if isinstance(c_meta.get("author"), dict) else {}
                                        ts = str(c_comm.get("date") or c_auth.get("date") or "")
                                        res = ingest_external_source(
                                            user=user,
                                            project_id=project.id,
                                            repository_id=repo.id,
                                            source_type=ExternalSourceType.COMMIT,
                                            external_id=f"ondemand:commit-{latest_sha}",
                                            file_path=f"github/commits/{latest_sha[:12]}.json",
                                            source_url=str(detail.get("html_url") or ""),
                                            source_timestamp=ts or None,
                                            version=latest_sha[:12],
                                            raw_bytes=json.dumps(c_payload, ensure_ascii=False).encode("utf-8"),
                                            auto_index=True,
                                            cache_tier=CacheTier.ON_DEMAND,
                                            extra_metadata={"branch": target_branch or repo.default_branch},
                                            embedding_service=embedding_service,
                                            qdrant_service=qdrant_service,
                                        )
                                        c_chunks = list(
                                            DocumentChunk.objects.filter(external_source=res["source"]).order_by("start_line")
                                        )
                                        collected_hits.extend(_chunks_to_rag_hits(c_chunks, project=project))
                    except GitHubClientError:
                        continue

            # 5. Optional Security Alerts / Collaborators if specifically asked
            if intents["wants_security"] and lookups_done < max_lookups:
                lookups_done += 1
                try:
                    alerts = client.list_dependabot_alerts(owner, repo_name, max_items=10)
                    if alerts:
                        notes.append(
                            f"GitHub Dependabot alerts on {repo.repository_identifier}: "
                            + "; ".join(
                                f"#{a['number']} [{a['severity']}/{a['state']}] {a['package']}: {a['summary']}"
                                for a in alerts[:5]
                            )
                        )
                    else:
                        notes.append(f"No open Dependabot security alerts returned for {repo.repository_identifier}.")
                except GitHubUnauthorizedError:
                    notes.append(
                        f"Security/Dependabot alerts on {repo.repository_identifier} require an authorized PAT with security-events read permission (HTTP 403)."
                    )
                except GitHubClientError:
                    pass

            if wants_contributors and lookups_done < max_lookups:
                meta = dict(repo.github_metadata or {})
                existing_contribs = meta.get("contributors") or []
                needs_contrib_refresh = (
                    not existing_contribs
                    or any(
                        isinstance(c, dict) and not str(c.get("type") or "").strip()
                        for c in existing_contribs
                    )
                )
                if needs_contrib_refresh:
                    lookups_done += 1
                    try:
                        fresh_contribs = client.list_contributors(owner, repo_name, max_items=30)
                        if fresh_contribs:
                            meta["contributors"] = fresh_contribs
                            counts = dict(meta.get("counts") or {})
                            counts["contributors"] = len(fresh_contribs)
                            meta["counts"] = counts
                            repo.github_metadata = meta
                            repo.save(update_fields=["github_metadata", "updated_at"])
                    except GitHubClientError as exc:
                        logger.debug("On-demand contributor refresh failed for %s: %s", repo.repository_identifier, exc)

            if intents["wants_collaborators"] and lookups_done < max_lookups:
                lookups_done += 1
                try:
                    collabs = client.list_collaborators(owner, repo_name, max_items=15)
                    if collabs:
                        notes.append(
                            f"Collaborators on {repo.repository_identifier}: "
                            + ", ".join(f"{c['login']} ({c['role_name'] or 'collaborator'})" for c in collabs[:10])
                        )
                except GitHubUnauthorizedError:
                    notes.append(
                        f"Collaborators endpoint on {repo.repository_identifier} requires push/admin PAT permission (HTTP 403)."
                    )
                except GitHubClientError:
                    pass

            # 6. Low-evidence GitHub code search fallback (finds files past 1000-file initial cap)
            if (
                low_evidence
                and not wants_contributors
                and not file_commits_found
                and not matched_targets
                and not collected_hits
                and lookups_done < max_lookups
            ):
                lookups_done += 1
                try:
                    matches = client.search_repository_code(owner, repo_name, question, max_items=2)
                    for match in matches:
                        if lookups_done >= max_lookups:
                            break
                        lookups_done += 1
                        fetched = client.get_file_content_at_ref(
                            owner, repo_name, match["path"], ref=target_branch or ""
                        )
                        if fetched is not None:
                            raw_bytes, html_url = fetched
                            chunks = _ingest_and_cache_ondemand_code_file(
                                user=user,
                                repository=repo,
                                file_path=match["path"],
                                branch=target_branch or repo.default_branch or "HEAD",
                                raw_bytes=raw_bytes,
                                html_url=html_url or match.get("html_url", ""),
                                embedding_service=embedding_service,
                                qdrant_service=qdrant_service,
                            )
                            collected_hits.extend(_chunks_to_rag_hits(chunks, project=project, score=0.86))
                except GitHubClientError:
                    pass
    finally:
        client.close()

    return collected_hits, notes


def fetch_full_file_source_for_chat(
    *,
    user,
    project,
    targets: list[str],
    max_chars: int = 150000,
) -> list[dict]:
    """Retrieve complete source code for explicitly requested file(s) without truncating code lines."""
    if not targets:
        return []

    repos = list(
        Repository.objects.filter(
            project=project, provider=RepositoryProvider.GITHUB
        ).order_by("-last_synced_at", "-updated_at")[:3]
    )
    snippets: list[dict] = []
    seen_paths: set[str] = set()
    allow_github = bool(getattr(settings, "GITHUB_ON_DEMAND_LOOKUP_ENABLED", True))

    client = _default_github_client(get_user_github_token(user)) if (allow_github and repos) else None
    try:
        for target in targets[:2]:
            clean_target = (target or "").strip().lstrip("/")
            if not clean_target:
                continue

            qs = (
                DocumentChunk.objects.filter(project=project)
                .filter(Q(file_path=clean_target) | Q(file_path__endswith=f"/{clean_target}"))
                .select_related("repository")
            )
            distinct_paths = list(
                dict.fromkeys(
                    qs.order_by("file_path").values_list("file_path", flat=True).distinct()[:4]
                )
            )
            # Only resolve unambiguously when 1 file matches (or exact match exists)
            if len(distinct_paths) > 1:
                continue

            exact_path = distinct_paths[0] if distinct_paths else ""
            target_repo = None
            commit_sha = ""
            language = ""
            chunk_rows: list[DocumentChunk] = []

            if exact_path:
                chunk_rows = list(qs.filter(file_path=exact_path).order_by("start_line")[:60])
                if chunk_rows:
                    target_repo = chunk_rows[0].repository
                    language = chunk_rows[0].language
                    commit_sha = str(
                        (chunk_rows[0].source_location or {}).get("source_commit_sha")
                        or (chunk_rows[0].metadata or {}).get("source_commit_sha")
                        or ""
                    )

            target_repo = target_repo or (repos[0] if repos else None)
            raw_text = ""
            html_url = ""
            source_kind = "chunks"

            if client is not None and target_repo is not None:
                try:
                    repo_ref = parse_github_repository_url(target_repo.repository_url)
                    owner, repo_name = repo_ref.owner, repo_ref.repo
                    ref = commit_sha or target_repo.latest_commit_sha or target_repo.default_branch or ""
                    resolved_path = exact_path or (clean_target if "/" in clean_target else "")

                    if not resolved_path:
                        matches = client.search_repository_code(
                            owner, repo_name, f"filename:{clean_target}", max_items=3
                        )
                        exact_matches = [
                            m for m in matches
                            if str(m.get("path") or "").rsplit("/", 1)[-1].lower() == clean_target.lower()
                        ]
                        if len(exact_matches) == 1:
                            resolved_path = str(exact_matches[0]["path"])

                    if resolved_path:
                        fetched = client.get_file_content_at_ref(
                            owner, repo_name, resolved_path, ref=ref
                        )
                        if fetched is not None:
                            raw_bytes, fetched_url = fetched
                            if not is_binary_content(raw_bytes):
                                raw_text = raw_bytes.decode("utf-8", errors="replace").replace("\r\n", "\n")
                                exact_path = resolved_path
                                html_url = fetched_url or build_github_citation_url(
                                    {"file_path": exact_path, "source_commit_sha": ref},
                                    target_repo.repository_url,
                                    default_branch=target_repo.default_branch,
                                )
                                source_kind = "github"
                except (GitHubClientError, UnsafeRepositoryPathError, Exception):
                    pass

            if not raw_text and chunk_rows:
                raw_text = "\n\n".join(c.content for c in chunk_rows if c.content).strip()
                source_kind = "chunks"

            if not raw_text or not exact_path or exact_path in seen_paths:
                continue

            seen_paths.add(exact_path)
            lines = raw_text.splitlines()
            total_lines = len(lines)
            was_truncated = False
            display_text = raw_text
            if len(display_text) > max_chars:
                display_text = display_text[:max_chars].rsplit("\n", 1)[0]
                was_truncated = True
            shown_lines = len(display_text.splitlines())

            if not html_url and target_repo is not None:
                html_url = build_github_citation_url(
                    {"file_path": exact_path, "source_commit_sha": commit_sha},
                    target_repo.repository_url,
                    default_branch=target_repo.default_branch,
                )

            snippets.append(
                {
                    "file_path": exact_path,
                    "repository_identifier": target_repo.repository_identifier if target_repo else "",
                    "language": language or exact_path.rsplit(".", 1)[-1].lower() if "." in exact_path else "text",
                    "commit_sha": (commit_sha or (target_repo.latest_commit_sha if target_repo else ""))[:12],
                    "branch": target_repo.default_branch if target_repo else "",
                    "line_count": total_lines,
                    "shown_line_count": shown_lines,
                    "truncated": was_truncated,
                    "source": source_kind,
                    "github_url": html_url,
                    "content": display_text,
                }
            )
    finally:
        if client is not None:
            client.close()

    return snippets
