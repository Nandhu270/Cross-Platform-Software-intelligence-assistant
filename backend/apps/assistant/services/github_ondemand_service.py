"""On-demand GitHub lookup, parsing, chunking, and Tier-2 LRU Qdrant caching for AI assistant queries."""

import hashlib
import json
import logging
import re

from django.conf import settings
from django.db import transaction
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


def _default_github_client(access_token: str | None) -> GitHubClient:
    return GitHubClient(
        access_token=access_token,
        base_url=settings.GITHUB_API_BASE_URL,
        timeout_seconds=settings.GITHUB_REQUEST_TIMEOUT_SECONDS,
    )


def _extract_intents(question: str) -> dict:
    q = question or ""
    pr_numbers = [int(m) for m in _PR_RE.findall(q)]
    issue_numbers = [int(m) for m in _ISSUE_RE.findall(q)]
    shas = [
        m for m in _SHA_RE.findall(q)
        if not m.isdigit()  # Avoid treating ordinary integers as commit SHAs
    ]
    branches: list[str] = []
    for g1, g2 in _BRANCH_RE.findall(q):
        val = (g1 or g2 or "").strip()
        if val and val.lower() not in {"is", "the", "a", "an", "for", "of", "and"}:
            branches.append(val)

    file_paths = [
        p for p in _FILE_PATH_RE.findall(q)
        if not p.startswith("http") and "://" not in p
    ]
    q_lower = q.lower()
    wants_ci = any(k in q_lower for k in ("workflow", "github actions", "ci ", "ci/", "build status", "action run"))
    wants_security = any(k in q_lower for k in ("dependabot", "security alert", "vulnerability", "advisory", "cve"))
    wants_collaborators = any(k in q_lower for k in ("collaborator", "maintainer", "admin access"))
    return {
        "pr_numbers": list(dict.fromkeys(pr_numbers)),
        "issue_numbers": list(dict.fromkeys(issue_numbers)),
        "shas": list(dict.fromkeys(shas)),
        "branches": list(dict.fromkeys(branches)),
        "file_paths": list(dict.fromkeys(file_paths)),
        "wants_ci": wants_ci,
        "wants_security": wants_security,
        "wants_collaborators": wants_collaborators,
    }


def _chunks_to_rag_hits(
    chunks: list[DocumentChunk],
    *,
    project,
    score: float = 0.88,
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
        out.append(
            {
                "id": c.chunk_id,
                "score": score,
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
                    "cache_tier": CacheTier.ON_DEMAND,
                    "content": c.content,
                },
            }
        )
    return out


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
    has_targeted_intent = any(
        (
            intents["pr_numbers"],
            intents["issue_numbers"],
            intents["shas"],
            intents["branches"],
            intents["file_paths"],
            intents["wants_ci"],
            intents["wants_security"],
            intents["wants_collaborators"],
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
                if cached_doc is not None:
                    chunks = list(DocumentChunk.objects.filter(external_source=cached_doc).order_by("start_line"))
                    collected_hits.extend(_chunks_to_rag_hits(chunks, project=project, score=0.95))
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
                    collected_hits.extend(_chunks_to_rag_hits(chunks, project=project, score=0.95))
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
                    collected_hits.extend(_chunks_to_rag_hits(chunks, project=project, score=0.94))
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
                    collected_hits.extend(_chunks_to_rag_hits(chunks, project=project, score=0.94))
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
                    collected_hits.extend(_chunks_to_rag_hits(chunks, project=project, score=0.95))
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
                    collected_hits.extend(_chunks_to_rag_hits(chunks, project=project, score=0.95))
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

            for fpath in intents["file_paths"]:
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
                        collected_hits.extend(_chunks_to_rag_hits(chunks, project=project, score=0.92))
                except (GitHubClientError, UnsafeRepositoryPathError):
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
            if low_evidence and not collected_hits and lookups_done < max_lookups:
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
