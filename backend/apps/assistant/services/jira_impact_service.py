"""On-demand Jira issue lookup, GitHub code/PR discovery, Knowledge Graph resolution, and change-impact retrieval."""

from __future__ import annotations

import json
import logging
import re
from collections import OrderedDict

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from apps.assistant.services.github_ondemand_service import _ingest_and_cache_ondemand_code_file
from apps.ingestion.models import JiraSyncSource, Repository, RepositoryProvider
from apps.ingestion.services.github_auth_service import get_user_github_token
from apps.ingestion.services.github_context_service import normalize_pr_payload
from apps.ingestion.services.jira_auth_service import resolve_jira_credentials
from apps.ingestion.services.jira_service import (
    ingest_jira_issue_payloads,
    sort_jira_docs_by_timestamp,
)
from apps.knowledge_base.models import (
    CacheTier,
    DocumentChunk,
    ExternalSourceDocument,
    ExternalSourceType,
    IndexingStatus,
    VectorIndexEntry,
)
from apps.knowledge_base.services import hybrid_search_service
from apps.knowledge_base.services.embedding_service import EmbeddingService
from apps.knowledge_base.services.indexing_service import index_chunk_collection
from apps.knowledge_base.services.multi_source_service import ingest_external_source
from apps.knowledge_base.services.qdrant_service import QdrantService
from apps.knowledge_graph.models import EntityType, GraphEntity, GraphRelationship, RelationType
from apps.knowledge_graph.services.graph_builder import (
    _tokenize_technical_terms,
    build_project_knowledge_graph,
)
from apps.knowledge_graph.services.graph_retrieval_service import fetch_authorized_chunks_by_ids
from core.ingestion.filters import UnsafeRepositoryPathError
from core.ingestion.github_client import GitHubClient, GitHubClientError
from core.ingestion.github_url import parse_github_repository_url
from core.ingestion.jira_client import JiraClient, JiraClientError
from core.ingestion.jira_url import (
    InvalidJiraUrlError,
    extract_jira_issue_keys,
    extract_jira_urls,
    parse_jira_target,
)

logger = logging.getLogger(__name__)

_CHANGE_IMPACT_RE = re.compile(
    r"\b("
    r"(?:in\s+)?wh(?:ich|uch|ch)\s+(?:files?|class(?:es)?|methods?|places?|modules?)|"
    r"what\s+(?:files?|class(?:es)?|methods?|changes?)|"
    r"files?\s+(?:i|we|you|to|that)?\s*(?:need|needs|should|must|have)?\s*(?:to\s+)?(?:do\s+(?:the\s+)?|make\s+(?:the\s+)?)?(?:change|changed|modify|modified|edit|edited|update|updated)|"
    r"(?:need|needs|should|must|have)\s+to\s+(?:do\s+(?:the\s+)?|make\s+(?:the\s+)?)?(?:change|changes|modify|edit|update|fix|implement|patch)|"
    r"what\s+(?:needs?\s+to\s+be\s+changed|to\s+change|should\s+change|changes?\s+(?:are\s+)?needed)|"
    r"where\s+(?:to|can\s+i|should\s+(?:i|we)|do\s+i)\s+(?:fix|change|do\s+the\s+change|modify|implement|update|edit)|"
    r"how\s+(?:to|can\s+i|should\s+we)\s+(?:fix|implement|resolve|patch|address)|"
    r"root\s+cause|impact(?:ed)?\s+files?|affected\s+files?|change\s+plan|implementation\s+plan|"
    r"(?:what\s+about\s+)?(?:the\s+)?test\s*files?\b|which\s+tests?"
    r")\b",
    re.IGNORECASE,
)

_CODE_CLASS_METHOD_RE = re.compile(r"\b([A-Z][A-Za-z0-9_]{2,})\.([a-zA-Z_][A-Za-z0-9_]{2,})\b")
_PASCAL_CLASS_RE = re.compile(r"\b([A-Z][a-z0-9]+(?:[A-Z][A-Za-z0-9]*)+)\b")
_EXPLICIT_CODE_FILE_RE = re.compile(
    r"\b([A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]+)*\.(?:java|py|js|jsx|ts|tsx|go|kt|kts|rb|php|cs|rs|scala|sql))\b",
    re.IGNORECASE,
)
_CODE_EXTS = ("java", "py", "kt", "ts", "tsx", "js", "jsx", "go", "cs", "rs", "scala", "sql")
_CLASS_STOPWORDS = frozenset(
    {
        "PostgreSQL",
        "MySQL",
        "JavaScript",
        "TypeScript",
        "OpenAPI",
        "GitHub",
        "Atlassian",
        "Markdown",
        "MaxValue",
    }
)

# Bounded in-memory cache of repository tree paths per (repo_id, ref) to avoid repeated tree calls.
_TREE_PATH_CACHE: OrderedDict[tuple[str, str], list[str]] = OrderedDict()
_TREE_CACHE_MAX = 12


_JIRA_RECENCY_RE = re.compile(
    r"\b(recent(?:ly)?|latest|newest|most\s+recent|top\s+recent|last|fresh)\b.{0,45}\b(jira|issues?|tickets?|bugs?)\b"
    r"|\b(jira|issues?|tickets?|bugs?)\b.{0,35}\b(recent(?:ly)?|latest|newest|created\s+last|just\s+created|today|yesterday)\b",
    re.IGNORECASE,
)
_JIRA_CREATED_SORT_RE = re.compile(
    r"\b(created|opened|filed|raised|reported|logged|new|newest)\b",
    re.IGNORECASE,
)
_JIRA_MENTION_RE = re.compile(r"\b(jira|ticket|tickets)\b", re.IGNORECASE)


def detect_jira_recency_intent(question: str) -> str | None:
    """Return 'created' or 'updated' when the user asks for the latest/recent Jira issues."""
    q = (question or "").strip()
    if not q or not _JIRA_RECENCY_RE.search(q):
        return None
    # Guard against stealing GitHub PR/issue queries unless Jira is explicitly mentioned or no GitHub cue exists
    low = q.lower()
    if ("github" in low or "pull request" in low or " pr " in f" {low} ") and not _JIRA_MENTION_RE.search(q):
        return None
    if _JIRA_CREATED_SORT_RE.search(q):
        return "created"
    return "updated"


def _resolve_jira_base_and_project_key(*, user, project) -> tuple[str, str]:
    """Resolve the active Jira site base URL and project key from synced sources or user config."""
    sources = list(JiraSyncSource.objects.filter(project=project).order_by("-last_synced_at", "-updated_at"))
    for src in sources:
        if src.base_url:
            proj_key = (src.project_key or "").strip().upper()
            if not proj_key and src.issue_key and "-" in src.issue_key:
                proj_key = src.issue_key.split("-", 1)[0].upper()
            if not proj_key and src.jql:
                m = re.search(r'\bproject\s*=\s*"?([A-Z][A-Z0-9_]{1,15})"?\b', src.jql, re.IGNORECASE)
                if m:
                    proj_key = m.group(1).upper()
            if proj_key:
                return src.base_url.rstrip("/"), proj_key
    if sources and sources[0].base_url:
        return sources[0].base_url.rstrip("/"), (sources[0].project_key or "").strip().upper()

    existing_jira = (
        ExternalSourceDocument.objects.filter(
            project=project,
            source_type=ExternalSourceType.JIRA_ISSUE,
        )
        .order_by("-source_timestamp", "-updated_at")
        .first()
    )
    if existing_jira is not None:
        base_url = ""
        proj_key = ""
        if existing_jira.source_url:
            try:
                parsed = parse_jira_target(existing_jira.source_url)
                base_url = parsed.base_url
                proj_key = parsed.project_key
            except InvalidJiraUrlError:
                pass
        meta = (existing_jira.parsed_payload or {}).get("source_metadata") or {}
        if not proj_key:
            proj_key = str(meta.get("jira_project_key") or "").strip().upper()
        if not proj_key:
            ikey = str(meta.get("issue_key") or existing_jira.external_id.removeprefix("jira:")).upper()
            if "-" in ikey:
                proj_key = ikey.split("-", 1)[0]
        if base_url:
            return base_url.rstrip("/"), proj_key

    creds = resolve_jira_credentials(user=user, base_url="")
    return creds.get("base_url", "").rstrip("/"), ""


def _fetch_recent_jira_issues_ondemand(
    *,
    user,
    project,
    sort_field: str = "created",
    limit: int = 5,
    embedding_service: EmbeddingService,
    qdrant_service: QdrantService,
) -> tuple[list[str], list[str], bool]:
    """Run a live Jira JQL query ordered by created/updated DESC and cache results in Tier-2."""
    base_url, project_key = _resolve_jira_base_and_project_key(user=user, project=project)
    if not base_url:
        return [], [
            "No Jira site URL is configured for this project yet. "
            "Connect a Jira source or paste a Jira URL to fetch live issues."
        ], False

    safe_sort = "created" if sort_field == "created" else "updated"
    jql = (
        f'project = "{project_key}" ORDER BY {safe_sort} DESC'
        if project_key
        else f"ORDER BY {safe_sort} DESC"
    )
    creds = resolve_jira_credentials(user=user, base_url=base_url)
    client = JiraClient(
        base_url=base_url,
        email=creds.get("email", ""),
        api_token=creds.get("api_token", ""),
        auth_type=creds.get("auth_type", "auto"),
        timeout_seconds=getattr(settings, "JIRA_REQUEST_TIMEOUT_SECONDS", 20),
    )
    try:
        raw_issues = client.search_issues(jql=jql, max_results=max(1, min(limit, 10)))
    except JiraClientError as exc:
        logger.warning("Live Jira recency lookup (%s) failed: %s", jql, exc)
        return [], [f"Live Jira lookup (`{jql}`) at {base_url} failed: {exc}"], False
    finally:
        client.close()

    if not raw_issues:
        return [], [f"Live Jira lookup (`{jql}`) at {base_url} returned no issues."], False

    ingested = ingest_jira_issue_payloads(
        user=user,
        project=project,
        issue_payloads=raw_issues,
        base_url=base_url,
        cache_tier=CacheTier.ON_DEMAND,
        auto_index=True,
        embedding_service=embedding_service,
        qdrant_service=qdrant_service,
    )
    fetched_keys = [item["issue_key"] for item in ingested if item.get("issue_key")]
    note = (
        f"Fetched live top {len(fetched_keys)} Jira issue(s) from {base_url} "
        f"using `{jql}`: {', '.join(fetched_keys)}."
    )
    return fetched_keys, [note], bool(fetched_keys)


def is_change_impact_question(question: str) -> bool:
    """Return True when the user asks which files to modify or how to implement/fix an issue."""
    return bool(_CHANGE_IMPACT_RE.search(question or ""))


def _extract_jira_code_hints(docs: list[ExternalSourceDocument]) -> dict:
    """Extract ordered file paths, filenames, Class.method pairs, class names, and method names from Jira docs."""
    exact_paths: list[str] = []
    bare_filenames: list[str] = []
    class_method_pairs: list[tuple[str, str]] = []
    class_names: list[str] = []
    method_names: list[str] = []

    seen_targets: set[str] = set()
    seen_methods: set[str] = set()

    for doc in docs:
        meta = (doc.parsed_payload or {}).get("source_metadata") or {}
        parts = [
            str(meta.get("summary") or doc.title or ""),
            str(meta.get("description") or ""),
            "\n".join(str((c or {}).get("body") or "") for c in (meta.get("comments") or [])),
        ]
        blob = "\n".join(parts)

        for fmatch in _EXPLICIT_CODE_FILE_RE.findall(blob):
            if "/" in fmatch:
                if fmatch.lower() not in seen_targets:
                    seen_targets.add(fmatch.lower())
                    exact_paths.append(fmatch)
            else:
                if fmatch.lower() not in seen_targets:
                    seen_targets.add(fmatch.lower())
                    bare_filenames.append(fmatch)

        for cls_name, meth_name in _CODE_CLASS_METHOD_RE.findall(blob):
            if cls_name in _CLASS_STOPWORDS:
                continue
            class_method_pairs.append((cls_name, meth_name))
            if cls_name.lower() not in seen_targets:
                seen_targets.add(cls_name.lower())
                class_names.append(cls_name)
            if meth_name.lower() not in seen_methods:
                seen_methods.add(meth_name.lower())
                method_names.append(meth_name)

        for cls_name in _PASCAL_CLASS_RE.findall(blob):
            if cls_name in _CLASS_STOPWORDS:
                continue
            if cls_name.lower() not in seen_targets:
                seen_targets.add(cls_name.lower())
                class_names.append(cls_name)

    return {
        "exact_paths": exact_paths[:6],
        "bare_filenames": bare_filenames[:6],
        "class_method_pairs": class_method_pairs[:8],
        "class_names": class_names[:8],
        "method_names": method_names[:10],
    }


def _find_local_chunks_for_code_target(*, project, target: str) -> list[DocumentChunk]:
    """Locate locally indexed code chunks matching an exact file path, filename, or class stem."""
    clean = (target or "").strip().lstrip("/")
    if not clean:
        return []
    qs = DocumentChunk.objects.filter(project=project).exclude(document_type="jira_issue")
    if "/" in clean:
        return list(
            qs.filter(file_path__iexact=clean)
            .select_related("external_source", "repository", "parsed_document")
            .order_by("start_line")[:250]
        )
    if "." in clean:
        return list(
            qs.filter(Q(file_path__iexact=clean) | Q(file_path__iendswith=f"/{clean}"))
            .select_related("external_source", "repository", "parsed_document")
            .order_by("start_line")[:250]
        )
    # Class name without extension (e.g. DorisSqlBuilder -> DorisSqlBuilder.java; never AnalyticsTableHook for AnalyticsTable)
    q_stem = Q()
    for ext in _CODE_EXTS:
        q_stem |= Q(file_path__iexact=f"{clean}.{ext}") | Q(file_path__iendswith=f"/{clean}.{ext}")
    return list(
        qs.filter(q_stem)
        .select_related("external_source", "repository", "parsed_document")
        .order_by("start_line")[:250]
    )


def _rank_candidate_paths(paths: list[str], target: str) -> list[str]:
    """Rank production files matching target stem ahead of tests, returning production + optional test."""
    clean = (target or "").strip().lstrip("/").lower()
    stem = clean.rsplit(".", 1)[0] if "." in clean else clean
    has_ext = "." in clean
    prod_matches: list[str] = []
    test_matches: list[str] = []

    for p in paths:
        norm = (p or "").replace("\\", "/").strip()
        low = norm.lower()
        base = low.rsplit("/", 1)[-1]
        base_stem = base.rsplit(".", 1)[0] if "." in base else base
        is_exact = (
            low == clean
            or (has_ext and base == clean)
            or (not has_ext and base_stem == stem and low.rsplit(".", 1)[-1] in _CODE_EXTS)
        )
        is_test_for_stem = (
            not has_ext
            and base_stem in {f"{stem}test", f"{stem}tests", f"test_{stem}", f"{stem}_test"}
            and low.rsplit(".", 1)[-1] in _CODE_EXTS
        )
        if not is_exact and not is_test_for_stem:
            continue
        is_test_path = (
            is_test_for_stem
            or "/test/" in f"/{low}"
            or "/tests/" in f"/{low}"
            or "test" in base_stem
        )
        if is_test_path:
            test_matches.append(norm)
        else:
            prod_matches.append(norm)

    # Prefer main source paths over nested duplicates, plus 1 matching test file
    prod_matches.sort(key=lambda s: (0 if "/src/main/" in s else 1, len(s), s))
    test_matches.sort(key=lambda s: (0 if "/src/test/" in s or "/tests/" in s else 1, len(s), s))
    return [*prod_matches[:2], *test_matches[:1]]


def _get_repo_tree_paths(client: GitHubClient, owner: str, repo_name: str, repo: Repository) -> list[str]:
    ref = repo.latest_commit_sha or repo.default_branch or "HEAD"
    cache_key = (str(repo.id), ref)
    if cache_key in _TREE_PATH_CACHE:
        _TREE_PATH_CACHE.move_to_end(cache_key)
        return _TREE_PATH_CACHE[cache_key]
    paths = client.list_tree_paths_fast(owner, repo_name, ref)
    if paths:
        _TREE_PATH_CACHE[cache_key] = paths
        while len(_TREE_PATH_CACHE) > _TREE_CACHE_MAX:
            _TREE_PATH_CACHE.popitem(last=False)
    return paths


def _fetch_missing_jira_code_files_ondemand(
    *,
    user,
    project,
    code_hints: dict,
    embedding_service: EmbeddingService,
    qdrant_service: QdrantService,
) -> tuple[list[dict], list[str], bool]:
    """Fetch source + test files named in Jira descriptions/comments on-demand from GitHub and cache in Qdrant."""
    targets = [
        *code_hints.get("exact_paths", []),
        *code_hints.get("bare_filenames", []),
        *code_hints.get("class_names", []),
    ]
    if not targets:
        return [], [], False

    method_names = [m.lower() for m in (code_hints.get("method_names") or [])]
    extra_hits: list[dict] = []
    notes: list[str] = []
    cached_paths: set[str] = set()
    missing_targets: list[str] = []

    def _score_and_append_chunks(chunks: list[DocumentChunk], *, base_score: float = 0.92) -> None:
        if not chunks:
            return
        chunk_ids = [c.chunk_id for c in chunks]
        indexed_count = VectorIndexEntry.objects.filter(
            project=project,
            chunk_id__in=chunk_ids,
            indexing_status=IndexingStatus.INDEXED,
        ).count()
        if indexed_count < len(chunks):
            index_chunk_collection(
                project=project,
                chunks=chunks,
                repository=chunks[0].repository,
                external_source=chunks[0].external_source,
                default_source_type="github_ondemand",
                embedding_service=embedding_service,
                qdrant_service=qdrant_service,
                cache_tier=CacheTier.ON_DEMAND,
            )
        VectorIndexEntry.objects.filter(
            project=project,
            chunk_id__in=chunk_ids,
            cache_tier=CacheTier.ON_DEMAND,
        ).update(last_accessed_at=timezone.now())

        # Select top 3 focused chunks per file so giant grouped class blobs never crowd out the Jira issue or peer files
        ranked: list[tuple[tuple[int, int, int, int], float, DocumentChunk]] = []
        for c in chunks:
            low_content = (c.content or "").lower()
            role = str((c.metadata or {}).get("chunk_role") or "").lower()
            line_span = max(1, int(c.end_line or 1) - int(c.start_line or 1) + 1)
            char_len = len(c.content or "")
            is_giant_blob = line_span > 80 or char_len > 2500 or role == "grouped_declarations"
            method_hits = sum(1 for m in method_names if m in low_content)
            # Prefer focused method chunks matching Jira-mentioned methods, then compact chunks, then start_line
            rank_key = (
                1 if (method_hits > 0 and not is_giant_blob) else (2 if method_hits > 0 else 0),
                1 if not is_giant_blob else 0,
                method_hits,
                -int(c.start_line or 1),
            )
            if method_hits > 0 and not is_giant_blob:
                score = min(0.975, base_score + 0.05)
            elif method_hits > 0:
                score = min(0.945, base_score + 0.02)
            elif not is_giant_blob:
                score = min(0.935, base_score + 0.01)
            else:
                score = base_score
            ranked.append((rank_key, score, c))

        ranked.sort(key=lambda item: item[0], reverse=True)
        for _, score, c in ranked[:2]:
            extra_hits.append(
                _chunk_row_to_rag_hit(c, project=project, score=score, via_graph=False)
            )

    # Check local DB first
    for target in targets:
        local_chunks = _find_local_chunks_for_code_target(project=project, target=target)
        if local_chunks:
            cached_paths.update(c.file_path for c in local_chunks)
            _score_and_append_chunks(local_chunks, base_score=0.955)
        else:
            missing_targets.append(target)

    if not missing_targets or not getattr(settings, "GITHUB_ON_DEMAND_LOOKUP_ENABLED", True):
        return extra_hits, notes, False

    repos = list(
        Repository.objects.filter(
            project=project, provider=RepositoryProvider.GITHUB
        ).order_by("-last_synced_at", "-updated_at")[:2]
    )
    if not repos:
        return extra_hits, notes, False

    client = GitHubClient(
        access_token=get_user_github_token(user),
        base_url=getattr(settings, "GITHUB_API_BASE_URL", "https://api.github.com"),
        timeout_seconds=getattr(settings, "GITHUB_REQUEST_TIMEOUT_SECONDS", 20),
    )
    mutated = False
    max_files = max(2, int(getattr(settings, "JIRA_ON_DEMAND_MAX_LOOKUPS", 4) or 4) + 2)
    files_fetched = 0

    try:
        for repo in repos:
            if files_fetched >= max_files:
                break
            try:
                repo_ref = parse_github_repository_url(repo.repository_url)
                owner, repo_name = repo_ref.owner, repo_ref.repo
            except Exception:
                continue

            branch = repo.default_branch or "HEAD"
            ref = repo.latest_commit_sha or branch
            tree_paths: list[str] = []
            try:
                tree_paths = _get_repo_tree_paths(client, owner, repo_name, repo)
            except GitHubClientError as exc:
                logger.warning("GitHub tree lookup failed for %s: %s", repo.repository_identifier, exc)

            for target in missing_targets:
                if files_fetched >= max_files:
                    break
                matched_paths = _rank_candidate_paths(tree_paths, target) if tree_paths else []

                # Fallback to GitHub Code Search API when tree didn't include the file (or tree API unavailable)
                if not matched_paths:
                    search_q = (
                        target if ("/" in target or "." in target) else f"filename:{target}"
                    )
                    try:
                        search_hits = client.search_repository_code(owner, repo_name, search_q, max_items=4)
                        candidate_list = [str(m.get("path") or "") for m in search_hits if m.get("path")]
                        matched_paths = _rank_candidate_paths(candidate_list, target) or candidate_list[:1]
                    except GitHubClientError:
                        matched_paths = []

                if not matched_paths and "/" in target:
                    matched_paths = [target]

                for matched_path in matched_paths:
                    if files_fetched >= max_files:
                        break
                    if matched_path in cached_paths:
                        continue
                    # Also check if already stored locally under this exact path
                    existing_local = list(
                        DocumentChunk.objects.filter(
                            project=project, repository=repo, file_path=matched_path
                        )
                        .select_related("external_source", "repository", "parsed_document")
                        .order_by("start_line")[:250]
                    )
                    if existing_local:
                        cached_paths.add(matched_path)
                        _score_and_append_chunks(existing_local, base_score=0.92)
                        continue

                    try:
                        fetched = client.get_file_content_at_ref(
                            owner, repo_name, matched_path, ref=ref
                        )
                        if fetched is None:
                            continue
                        raw_bytes, html_url = fetched
                        chunks = _ingest_and_cache_ondemand_code_file(
                            user=user,
                            repository=repo,
                            file_path=matched_path,
                            branch=branch,
                            commit_sha=repo.latest_commit_sha or "",
                            raw_bytes=raw_bytes,
                            html_url=html_url,
                            embedding_service=embedding_service,
                            qdrant_service=qdrant_service,
                        )
                        if chunks:
                            files_fetched += 1
                            mutated = True
                            cached_paths.add(matched_path)
                            _score_and_append_chunks(chunks[:250], base_score=0.92)
                            notes.append(
                                f"Fetched `{matched_path}` live from GitHub (`{repo.repository_identifier}`) "
                                f"for Jira reference `{target}` and cached in Qdrant."
                            )
                    except (GitHubClientError, UnsafeRepositoryPathError):
                        continue
    finally:
        client.close()

    return extra_hits, notes, mutated


def _chunk_row_to_rag_hit(c: DocumentChunk, *, project, score: float, via_graph: bool = False) -> dict:
    meta = c.metadata or {}
    doc_id = (
        str(c.external_source_id)
        if c.external_source_id
        else (str(c.parsed_document.source_file_id) if c.parsed_document_id else c.chunk_id)
    )
    source_url = str(meta.get("source_url") or "")
    if not source_url and c.external_source_id and getattr(c, "external_source", None):
        source_url = str(c.external_source.source_url or "")
    return {
        "id": c.chunk_id,
        "score": score,
        "via_graph": via_graph,
        "payload": {
            "tenant_id": str(project.organization_id),
            "project_id": str(project.id),
            "chunk_id": c.chunk_id,
            "document_id": doc_id,
            "repository_id": str(c.repository_id) if c.repository_id else "",
            "external_source_id": str(c.external_source_id) if c.external_source_id else "",
            "document_type": c.document_type,
            "source_type": meta.get("source_type", "github"),
            "source_url": source_url,
            "language": c.language,
            "file_path": c.file_path,
            "start_line": c.start_line,
            "end_line": c.end_line,
            "symbol_name": meta.get("symbol_name", ""),
            "qualified_name": meta.get("qualified_name", ""),
            "source_commit_sha": (c.source_location or {}).get("source_commit_sha", ""),
            "page_number": meta.get("page_number"),
            "api_path": meta.get("api_path", ""),
            "http_method": meta.get("http_method", ""),
            "issue_key": meta.get("issue_key", ""),
            "pr_number": meta.get("pr_number", ""),
            "commit_sha": meta.get("commit_sha", ""),
            "timestamp": str(
                meta.get("timestamp")
                or meta.get("jira_updated_at")
                or meta.get("jira_created_at")
                or ""
            ),
            "content": c.content,
        },
    }


def _resolve_base_url_for_issue_key(
    *,
    user,
    project,
    issue_key: str,
    explicit_url: str = "",
) -> str:
    if explicit_url:
        try:
            return parse_jira_target(explicit_url).base_url
        except InvalidJiraUrlError:
            pass

    prefix = issue_key.split("-", 1)[0].upper() if "-" in issue_key else ""
    sources = list(JiraSyncSource.objects.filter(project=project).order_by("-updated_at"))
    for src in sources:
        if prefix and src.project_key.upper() == prefix:
            return src.base_url
    if sources:
        return sources[0].base_url

    existing_jira = (
        ExternalSourceDocument.objects.filter(
            project=project,
            source_type=ExternalSourceType.JIRA_ISSUE,
        )
        .exclude(source_url="")
        .order_by("-updated_at")
    )
    for ext in existing_jira[:20]:
        try:
            parsed = parse_jira_target(ext.source_url)
            if parsed.project_key == prefix:
                return parsed.base_url
        except InvalidJiraUrlError:
            continue

    creds = resolve_jira_credentials(user=user, base_url="")
    return creds.get("base_url", "")


def _fetch_missing_jira_issues_ondemand(
    *,
    user,
    project,
    key_to_url: dict[str, str],
    embedding_service: EmbeddingService,
    qdrant_service: QdrantService,
) -> tuple[list[str], list[str], bool]:
    """Fetch any requested Jira keys not yet stored locally; returns (fetched_keys, notes, mutated_graph)."""
    fetched_keys: list[str] = []
    notes: list[str] = []
    mutated = False
    max_lookups = max(1, int(getattr(settings, "JIRA_ON_DEMAND_MAX_LOOKUPS", 4) or 4))
    lookups = 0

    for issue_key, explicit_url in key_to_url.items():
        if lookups >= max_lookups:
            break

        ext = ExternalSourceDocument.objects.filter(
            project=project,
            source_type=ExternalSourceType.JIRA_ISSUE,
            external_id=f"jira:{issue_key}",
        ).first()
        if ext is not None and DocumentChunk.objects.filter(
            project=project, external_source=ext
        ).exists():
            continue

        base_url = _resolve_base_url_for_issue_key(
            user=user,
            project=project,
            issue_key=issue_key,
            explicit_url=explicit_url,
        )
        if not base_url:
            notes.append(
                f"Jira issue {issue_key} is not synced yet and no Jira base URL could be determined. "
                "Paste the full Jira issue URL (e.g. https://your-domain.atlassian.net/browse/"
                f"{issue_key}) or connect Jira in Project Repositories."
            )
            continue

        creds = resolve_jira_credentials(user=user, base_url=base_url)
        client = JiraClient(
            base_url=base_url,
            email=creds.get("email", ""),
            api_token=creds.get("api_token", ""),
            auth_type=creds.get("auth_type", "auto"),
            timeout_seconds=getattr(settings, "JIRA_REQUEST_TIMEOUT_SECONDS", 20),
        )
        lookups += 1
        try:
            raw_issue = client.get_issue(issue_key)
            ingest_jira_issue_payloads(
                user=user,
                project=project,
                issue_payloads=[raw_issue],
                base_url=base_url,
                cache_tier=CacheTier.ON_DEMAND,
                auto_index=True,
                embedding_service=embedding_service,
                qdrant_service=qdrant_service,
            )
            fetched_keys.append(issue_key)
            mutated = True
            notes.append(f"Fetched Jira issue {issue_key} live from {base_url} and indexed into Qdrant.")
        except JiraClientError as exc:
            notes.append(f"Live Jira lookup for {issue_key} at {base_url} failed: {exc}")
        finally:
            client.close()

    return fetched_keys, notes, mutated


def _fetch_pr_mentions_for_issue_ondemand(
    *,
    user,
    project,
    issue_key: str,
    embedding_service: EmbeddingService,
    qdrant_service: QdrantService,
) -> tuple[bool, list[str]]:
    """Search GitHub PRs mentioning issue_key if no local PR/commit chunk mentions it yet."""
    if DocumentChunk.objects.filter(
        project=project,
        document_type__in=["pull_request", "commit"],
        content__icontains=issue_key,
    ).exists():
        return False, []

    if not getattr(settings, "GITHUB_ON_DEMAND_LOOKUP_ENABLED", True):
        return False, []

    repos = list(
        Repository.objects.filter(
            project=project, provider=RepositoryProvider.GITHUB
        ).order_by("-last_synced_at", "-updated_at")[:2]
    )
    if not repos:
        return False, []

    client = GitHubClient(
        access_token=get_user_github_token(user),
        base_url=getattr(settings, "GITHUB_API_BASE_URL", "https://api.github.com"),
        timeout_seconds=getattr(settings, "GITHUB_REQUEST_TIMEOUT_SECONDS", 20),
    )
    ingested_any = False
    notes: list[str] = []
    try:
        for repo in repos:
            try:
                repo_ref = parse_github_repository_url(repo.repository_url)
                owner, repo_name = repo_ref.owner, repo_ref.repo
                matches = client.search_issues_and_prs(owner, repo_name, issue_key, max_items=3)
                for item in matches[:2]:
                    num = item.get("number")
                    if not num or not item.get("is_pull_request"):
                        continue
                    pr_detail = client.get_pull_request(owner, repo_name, int(num))
                    pr_files = client.list_pull_request_files(owner, repo_name, int(num), max_items=15)
                    pr_rev_comments = client.list_pull_request_review_comments(
                        owner, repo_name, int(num), max_items=15
                    )
                    pr_iss_comments = client.list_issue_comments(
                        owner, repo_name, int(num), max_items=15
                    )
                    payload = normalize_pr_payload(
                        pr_item=pr_detail,
                        files=pr_files,
                        review_comments=pr_rev_comments,
                        issue_comments=pr_iss_comments,
                    )
                    ingest_external_source(
                        user=user,
                        project_id=project.id,
                        source_type=ExternalSourceType.PULL_REQUEST,
                        external_id=f"ondemand:pr-{num}",
                        raw_bytes=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                        file_path=f"github/pulls/PR-{num}.json",
                        title=f"PR #{num}: {str(pr_detail.get('title') or '').strip()}"[:300],
                        source_url=str(pr_detail.get("html_url") or ""),
                        source_timestamp=str(
                            pr_detail.get("merged_at")
                            or pr_detail.get("updated_at")
                            or pr_detail.get("created_at")
                            or ""
                        )
                        or None,
                        version=str(pr_detail.get("updated_at") or "1")[:64],
                        repository_id=repo.id,
                        auto_index=True,
                        cache_tier=CacheTier.ON_DEMAND,
                        extra_metadata={
                            "pr_number": str(num),
                            "head_branch": str((pr_detail.get("head") or {}).get("ref") or ""),
                        },
                        embedding_service=embedding_service,
                        qdrant_service=qdrant_service,
                    )
                    ingested_any = True
                    notes.append(f"Discovered and cached PR #{num} mentioning {issue_key} from {repo.repository_identifier}.")
            except GitHubClientError as exc:
                logger.warning("On-demand GitHub PR search for %s failed: %s", issue_key, exc)
                continue
    finally:
        client.close()

    return ingested_any, notes


def lookup_jira_and_impact_evidence(
    *,
    user,
    project,
    question: str,
    active_jira_keys: list[str] | None = None,
    carried_from_context: bool = False,
    existing_hits: list[dict] | None = None,
    embedding_service: EmbeddingService,
    qdrant_service: QdrantService,
    candidate_limit: int = 12,
) -> dict:
    """Resolve Jira issue context, fetch missing Jira/PR/code records on demand, and find candidate files/tests."""
    notes: list[str] = []
    extra_hits: list[dict] = []
    urls = extract_jira_urls(question)
    key_to_url: dict[str, str] = {}

    for u in urls:
        try:
            parsed = parse_jira_target(u)
            if parsed.target_type == "issue" and parsed.issue_key:
                key_to_url[parsed.issue_key] = u
        except InvalidJiraUrlError:
            continue

    explicit_keys = extract_jira_issue_keys(question)
    for k in explicit_keys:
        key_to_url.setdefault(k, "")

    impact_requested = is_change_impact_question(question)
    recency_sort = (
        detect_jira_recency_intent(question)
        if not key_to_url
        else None
    )
    # Activate active conversation Jira key whenever carried_from_context OR change-impact/issue phrasing matches
    # (never override a fresh "latest/recently created Jira issue" query with an older conversation issue!)
    if not key_to_url and not recency_sort and active_jira_keys and (
        carried_from_context
        or impact_requested
        or "issue" in (question or "").lower()
        or "jira" in (question or "").lower()
        or "ticket" in (question or "").lower()
    ):
        for k in active_jira_keys[:2]:
            key_to_url.setdefault(k.upper(), "")

    graph_mutated = False
    live_recency_keys: list[str] = []
    if recency_sort:
        live_recency_keys, recency_notes, recency_mutated = _fetch_recent_jira_issues_ondemand(
            user=user,
            project=project,
            sort_field=recency_sort,
            limit=5,
            embedding_service=embedding_service,
            qdrant_service=qdrant_service,
        )
        notes.extend(recency_notes)
        graph_mutated = graph_mutated or recency_mutated

    all_jira_docs = list(
        ExternalSourceDocument.objects.filter(
            project=project,
            source_type=ExternalSourceType.JIRA_ISSUE,
        )
    )
    sort_field_for_docs = recency_sort or "updated"
    synced_jira_docs = sort_jira_docs_by_timestamp(
        all_jira_docs,
        field=sort_field_for_docs,
    )[:20]

    if recency_sort and synced_jira_docs:
        top_keys = [
            str(((d.parsed_payload or {}).get("source_metadata") or {}).get("issue_key") or d.external_id.removeprefix("jira:")).upper()
            for d in synced_jira_docs[:5]
        ]
        # Guarantee the newest Jira issues (by real created/updated timestamp) are ranked first in extra_hits
        for rank_idx, doc in enumerate(synced_jira_docs[:3]):
            doc_chunks = list(
                DocumentChunk.objects.filter(
                    project=project,
                    external_source=doc,
                )
                .select_related("external_source", "repository", "parsed_document")
                .order_by("start_line")[:4]
            )
            # Use >1.0 priority so deterministic created/updated recency always outranks RRF (<=1.0)
            base_score = 1.05 - (rank_idx * 0.01)
            for c in doc_chunks:
                role = str((c.metadata or {}).get("chunk_role") or "").lower()
                score = base_score if role == "jira_issue_overview" else (base_score - 0.002)
                extra_hits.append(_chunk_row_to_rag_hit(c, project=project, score=round(score, 5)))
        if live_recency_keys:
            key_to_url_display = live_recency_keys[:5]
        else:
            key_to_url_display = top_keys
        # Ensure we cite the ordered recency summary clearly in prompt context
        notes.append(
            f"Jira issues sorted deterministically by `{sort_field_for_docs}` DESC: {', '.join(key_to_url_display)}."
        )

    if not key_to_url and not recency_sort and impact_requested and len(synced_jira_docs) == 1:
        only_meta = (synced_jira_docs[0].parsed_payload or {}).get("source_metadata") or {}
        only_key = str(only_meta.get("issue_key") or synced_jira_docs[0].external_id.removeprefix("jira:")).upper()
        if only_key:
            key_to_url[only_key] = ""

    if key_to_url:
        _, jira_notes, jira_mutated = _fetch_missing_jira_issues_ondemand(
            user=user,
            project=project,
            key_to_url=key_to_url,
            embedding_service=embedding_service,
            qdrant_service=qdrant_service,
        )
        notes.extend(jira_notes)
        graph_mutated = graph_mutated or jira_mutated

        for issue_key in list(key_to_url.keys())[:2]:
            pr_mutated, pr_notes = _fetch_pr_mentions_for_issue_ondemand(
                user=user,
                project=project,
                issue_key=issue_key,
                embedding_service=embedding_service,
                qdrant_service=qdrant_service,
            )
            notes.extend(pr_notes)
            graph_mutated = graph_mutated or pr_mutated

    active_keys = list(key_to_url.keys())
    target_docs: list[ExternalSourceDocument] = []
    if active_keys:
        ext_ids = [f"jira:{k}" for k in active_keys]
        target_docs = list(
            ExternalSourceDocument.objects.filter(
                project=project,
                source_type=ExternalSourceType.JIRA_ISSUE,
                external_id__in=ext_ids,
            )
        )
        jira_chunks = list(
            DocumentChunk.objects.filter(
                project=project,
                external_source__in=target_docs,
            )
            .select_related("external_source", "repository", "parsed_document")
            .order_by("start_line")[:25]
        )
        for c in jira_chunks:
            role = str((c.metadata or {}).get("chunk_role") or "").lower()
            jira_score = 0.999 if role == "jira_issue_overview" else (0.997 if role == "jira_issue_segment" else 0.995)
            extra_hits.append(_chunk_row_to_rag_hit(c, project=project, score=jira_score))

    # Jira-driven On-Demand GitHub Code Fetch & Tier-2 Qdrant Cache (e.g. DorisSqlBuilder, AnalyticsTable)
    q_low = (question or "").lower()
    wants_code_or_fix = (not recency_sort) and (
        impact_requested or carried_from_context or bool(
            re.search(r"\b(change|changes|fix|file|files|code|class|method|implement|modify|update|pr|commit|test|tests|root\s+cause)\b", q_low)
        )
    )
    if target_docs and wants_code_or_fix:
        code_hints = _extract_jira_code_hints(target_docs)
        code_hits, code_notes, code_mutated = _fetch_missing_jira_code_files_ondemand(
            user=user,
            project=project,
            code_hints=code_hints,
            embedding_service=embedding_service,
            qdrant_service=qdrant_service,
        )
        if code_hits:
            extra_hits.extend(code_hits)
        notes.extend(code_notes)
        graph_mutated = graph_mutated or code_mutated

    if graph_mutated:
        try:
            build_project_knowledge_graph(user=user, project_id=project.id)
        except Exception as exc:  # pragma: no cover
            logger.warning("On-demand graph rebuild failed: %s", exc)

    jira_context_lines: list[str] = []
    if synced_jira_docs:
        target_ids = {d.id for d in target_docs}
        ordered_synced = [*target_docs, *[d for d in synced_jira_docs if d.id not in target_ids]]
        total_synced_count = len(all_jira_docs)
        if recency_sort:
            header_label = "created" if recency_sort == "created" else "updated"
            ranked_lines = []
            for idx, d in enumerate(ordered_synced[:5], start=1):
                meta = (d.parsed_payload or {}).get("source_metadata") or {}
                ikey = str(meta.get("issue_key") or d.external_id.removeprefix("jira:")).upper()
                ranked_lines.append(
                    f"  {idx}. {ikey} | created={meta.get('created_at') or 'unknown'} | "
                    f"updated={meta.get('updated_at') or 'unknown'} | "
                    f"status={meta.get('issue_status') or 'synced'} | "
                    f"priority={meta.get('priority') or 'unknown'} | "
                    f"{d.title[:100]}"
                )
            jira_context_lines.append(
                f"Latest Jira Issues Ordered by `{header_label}` DESC (live+synced pool={total_synced_count}):\n"
                + "\n".join(ranked_lines)
            )
        else:
            jira_list_str = "; ".join(
                f"{str(((d.parsed_payload or {}).get('source_metadata') or {}).get('issue_key') or d.external_id.removeprefix('jira:')).upper()} "
                f"({((d.parsed_payload or {}).get('source_metadata') or {}).get('issue_status') or 'synced'}): {d.title[:90]}"
                for d in ordered_synced[:10]
            )
            jira_context_lines.append(f"Synced Jira Issues in Project ({total_synced_count}): {jira_list_str}")

    if active_keys and (impact_requested or carried_from_context or target_docs):
        existing_hit_ids = {
            str((h.get("payload") or {}).get("chunk_id") or h.get("id") or "")
            for h in (existing_hits or [])
        }
        issue_graph_entities = list(
            GraphEntity.objects.filter(
                project=project,
                entity_type=EntityType.ISSUE,
            ).filter(
                Q(canonical_key__in=[f"ext:jira_issue:jira:{k}" for k in active_keys])
                | Q(name__in=active_keys)
            )
        )

        verified_links_desc: list[str] = []
        inferred_links_desc: list[str] = []
        graph_file_chunk_ids: list[str] = []
        linked_file_entities: list[GraphEntity] = []
        has_pr_or_commit = False

        if issue_graph_entities:
            ent_ids = [e.id for e in issue_graph_entities]
            rels = list(
                GraphRelationship.objects.filter(project=project)
                .filter(Q(source_entity_id__in=ent_ids) | Q(target_entity_id__in=ent_ids))
                .select_related("source_entity", "target_entity")
            )
            for rel in rels:
                if rel.source_entity.entity_type in {EntityType.PROJECT, EntityType.REPOSITORY, EntityType.ORGANIZATION}:
                    continue
                other = rel.target_entity if rel.source_entity_id in ent_ids else rel.source_entity
                if other.entity_type in {EntityType.PULL_REQUEST, EntityType.COMMIT}:
                    has_pr_or_commit = True
                if other.entity_type == EntityType.FILE:
                    linked_file_entities.append(other)
                for cid in (other.chunk_ids or [])[:4]:
                    if cid not in existing_hit_ids:
                        graph_file_chunk_ids.append(cid)
                line = f"{rel.source_entity.name} -[{rel.relation_type}]-> {rel.target_entity.name} (conf={rel.confidence:.2f}, via={rel.inference_source})"
                if rel.is_inferred:
                    inferred_links_desc.append(line)
                else:
                    verified_links_desc.append(line)

            if linked_file_entities:
                f_ids = [fe.id for fe in linked_file_entities[:6]]
                sec_rels = list(
                    GraphRelationship.objects.filter(
                        project=project,
                        relation_type__in=[
                            RelationType.TESTS,
                            RelationType.CALLS,
                            RelationType.IMPORTS,
                            RelationType.USES_SCHEMA,
                        ],
                    )
                    .filter(Q(source_entity_id__in=f_ids) | Q(target_entity_id__in=f_ids))
                    .select_related("source_entity", "target_entity")[:15]
                )
                for sr in sec_rels:
                    other_s = sr.target_entity if sr.source_entity_id in f_ids else sr.source_entity
                    for cid in (other_s.chunk_ids or [])[:2]:
                        if cid not in existing_hit_ids:
                            graph_file_chunk_ids.append(cid)
                    line = f"{sr.source_entity.name} -[{sr.relation_type}]-> {sr.target_entity.name}"
                    if sr.is_inferred:
                        inferred_links_desc.append(f"{line} (conf={sr.confidence:.2f})")
                    else:
                        verified_links_desc.append(line)

        if graph_file_chunk_ids:
            extra_hits.extend(
                fetch_authorized_chunks_by_ids(
                    user=user,
                    project_id=project.id,
                    chunk_ids=list(dict.fromkeys(graph_file_chunk_ids))[:12],
                )
            )

        if target_docs and (impact_requested or carried_from_context or not has_pr_or_commit):
            issue_search_parts: list[str] = []
            for d in target_docs[:2]:
                meta = (d.parsed_payload or {}).get("source_metadata") or {}
                issue_search_parts.append(str(meta.get("summary") or d.title or ""))
                issue_search_parts.append(" ".join(str(c) for c in (meta.get("components") or [])))
                issue_search_parts.append(str(meta.get("description") or "")[:900])
            code_query = f"{question} {' '.join(issue_search_parts)}".strip()[:1400]

            try:
                code_hits = hybrid_search_service.search_project_knowledge(
                    user=user,
                    project_id=project.id,
                    query=code_query,
                    mode="hybrid",
                    limit=max(10, candidate_limit),
                    embedding_service=embedding_service,
                    qdrant_service=qdrant_service,
                )
                for h in code_hits:
                    p = h.get("payload") or {}
                    if p.get("document_type") != "jira_issue":
                        extra_hits.append(h)
            except Exception as exc:  # pragma: no cover
                logger.warning("Targeted Jira code impact vector search failed: %s", exc)

            terms = list(_tokenize_technical_terms(" ".join(issue_search_parts)))[:10]
            if terms:
                q_obj = Q()
                for term in terms[:6]:
                    q_obj |= Q(file_path__icontains=term) | Q(content__icontains=term)
                lex_chunks = list(
                    DocumentChunk.objects.filter(project=project)
                    .exclude(document_type="jira_issue")
                    .filter(q_obj)
                    .select_related("external_source", "repository", "parsed_document")[:10]
                )
                seen_ids = {
                    str((h.get("payload") or {}).get("chunk_id") or h.get("id") or "")
                    for h in extra_hits
                }
                for lc in lex_chunks:
                    if lc.chunk_id not in seen_ids:
                        extra_hits.append(
                            _chunk_row_to_rag_hit(lc, project=project, score=0.72, via_graph=True)
                        )
                        seen_ids.add(lc.chunk_id)

        if target_docs:
            jira_context_lines.append(
                "Active Jira Issue(s): "
                + ", ".join(
                    f"{k} ({next((d.source_url for d in target_docs if k in d.external_id.upper()), '')})".strip(" ()")
                    for k in active_keys
                )
            )
        if not has_pr_or_commit and active_keys:
            jira_context_lines.append(
                f"Existing Fix Status: No PR or commit fixing {', '.join(active_keys)} was found in synced GitHub data. "
                "Identify candidate source files, symbols, and tests from the retrieved codebase chunks and clearly label inferred change recommendations."
            )
        if verified_links_desc:
            jira_context_lines.append("Verified Jira Graph Links:\n  - " + "\n  - ".join(verified_links_desc[:10]))
        if inferred_links_desc:
            jira_context_lines.append("Inferred Candidate Graph Links:\n  - " + "\n  - ".join(inferred_links_desc[:10]))

    return {
        "extra_hits": extra_hits,
        "notes": notes,
        "jira_context_text": "\n".join(jira_context_lines).strip(),
        "active_jira_keys": active_keys,
        "is_change_impact": impact_requested,
    }
