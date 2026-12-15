"""Vector retrieval deduplication, context construction, and citation formatting."""

import re
from dataclasses import dataclass, field

_CITATION_PATTERN = re.compile(r"[\[【]C(\d+)[\]】]")


@dataclass(frozen=True)
class RetrievedEvidence:
    """Canonical retrieved chunk metadata and snippet ready for prompt grounding."""

    citation_label: str
    chunk_id: str
    document_id: str
    repository_id: str
    file_path: str
    start_line: int
    end_line: int
    language: str
    document_type: str
    symbol_name: str
    qualified_name: str
    source_commit_sha: str
    content: str
    score: float
    source_type: str = "github"
    source_url: str = ""
    page_number: int | None = None
    api_path: str = ""
    http_method: str = ""
    issue_key: str = ""
    pr_number: str = ""
    commit_sha: str = ""
    timestamp: str = ""

    def to_citation_dict(self, *, referenced: bool = False) -> dict:
        """Return API-serializable source citation derived strictly from Qdrant metadata."""
        data = {
            "label": self.citation_label,
            "chunk_id": self.chunk_id,
            "document_id": self.document_id,
            "repository_id": self.repository_id,
            "file_path": self.file_path,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "language": self.language,
            "document_type": self.document_type,
            "symbol_name": self.symbol_name,
            "qualified_name": self.qualified_name,
            "source_commit_sha": self.source_commit_sha,
            "source_type": self.source_type,
            "source_url": self.source_url,
            "score": round(self.score, 4),
            "referenced_in_answer": referenced,
        }
        if self.page_number is not None:
            data["page_number"] = self.page_number
        if self.api_path:
            data["api_path"] = self.api_path
            data["http_method"] = self.http_method
        if self.issue_key:
            data["issue_key"] = self.issue_key
        if self.pr_number:
            data["pr_number"] = self.pr_number
        if self.commit_sha:
            data["commit_sha"] = self.commit_sha
        if self.timestamp:
            data["timestamp"] = self.timestamp
        return data


@dataclass(frozen=True)
class GroundedContext:
    """Constructed prompt context and ordered evidence citations."""

    context_text: str
    evidences: list[RetrievedEvidence] = field(default_factory=list)
    truncated_count: int = 0


def deduplicate_retrieved_chunks(
    results: list[dict],
    *,
    min_score: float = 0.0,
    max_chunks: int = 8,
) -> list[dict]:
    """Filter low-score hits and deduplicate overlapping/duplicate chunks preserving best score."""
    ordered = sorted(results, key=lambda item: float(item.get("score") or 0.0), reverse=True)
    seen_chunk_ids: set[str] = set()
    seen_spans: set[tuple[str, int, int]] = set()
    seen_hashes: set[str] = set()
    deduped: list[dict] = []

    for item in ordered:
        score = float(item.get("score") or 0.0)
        if score < min_score:
            continue

        payload = item.get("payload") or {}
        content = str(payload.get("content") or "").strip()
        if not content:
            continue

        chunk_id = str(payload.get("chunk_id") or item.get("id") or "").strip()
        file_path = str(payload.get("file_path") or "").strip()
        start_line = int(payload.get("start_line") or 0)
        end_line = int(payload.get("end_line") or 0)
        content_hash = str(payload.get("content_hash") or "").strip()
        doc_type = str(payload.get("document_type") or "").strip().lower()
        is_record_type = doc_type in {"pull_request", "commit", "jira_issue", "github_issue"}

        if chunk_id and chunk_id in seen_chunk_ids:
            continue
        if (
            not is_record_type
            and file_path
            and start_line > 0
            and (file_path, start_line, end_line) in seen_spans
        ):
            continue
        if content_hash and content_hash in seen_hashes:
            continue

        if chunk_id:
            seen_chunk_ids.add(chunk_id)
        if not is_record_type and file_path and start_line > 0:
            seen_spans.add((file_path, start_line, end_line))
        if content_hash:
            seen_hashes.add(content_hash)

        deduped.append(item)
        if len(deduped) >= max_chunks:
            break

    return deduped


def construct_grounded_context(
    chunks: list[dict],
    *,
    max_context_chars: int = 11000,
) -> GroundedContext:
    """Format retrieved chunks with explicit [C1] tags and source provenance."""
    if not chunks:
        return GroundedContext(
            context_text="No matching code or document chunks were retrieved for this project.",
            evidences=[],
            truncated_count=0,
        )

    blocks: list[str] = []
    evidences: list[RetrievedEvidence] = []
    used_chars = 0
    truncated = 0

    for idx, item in enumerate(chunks, start=1):
        payload = item.get("payload") or {}
        file_path = str(payload.get("file_path") or "").strip()
        if not file_path:
            continue

        label = f"C{len(evidences) + 1}"
        start_line = int(payload.get("start_line") or 1)
        end_line = int(payload.get("end_line") or start_line)
        language = str(payload.get("language") or "text")
        document_type = str(payload.get("document_type") or "code")
        symbol_name = str(payload.get("symbol_name") or "")
        qualified_name = str(payload.get("qualified_name") or "")
        source_commit_sha = str(payload.get("source_commit_sha") or payload.get("commit_sha") or "")
        source_type = str(payload.get("source_type") or "github")
        source_url = str(payload.get("source_url") or "")
        page_number = payload.get("page_number")
        api_path = str(payload.get("api_path") or "")
        http_method = str(payload.get("http_method") or "")
        issue_key = str(payload.get("issue_key") or "")
        pr_number = str(payload.get("pr_number") or "")
        commit_sha = str(payload.get("commit_sha") or "")
        branch = str(payload.get("branch") or "")
        timestamp = str(
            payload.get("timestamp")
            or payload.get("updated_at")
            or payload.get("created_at")
            or ""
        )
        content = str(payload.get("content") or "").strip()

        header_parts = [f"[{label}] {file_path}:{start_line}-{end_line}"]
        if page_number is not None:
            header_parts.append(f"page={page_number}")
        if api_path:
            header_parts.append(f"endpoint={http_method} {api_path}".strip())
        if issue_key:
            header_parts.append(f"issue={issue_key}")
        if pr_number:
            header_parts.append(f"pr=#{pr_number}")
        if qualified_name or symbol_name:
            header_parts.append(f"symbol={qualified_name or symbol_name}")
        if language:
            header_parts.append(f"language={language}")
        if branch:
            header_parts.append(f"branch={branch}")
        if source_commit_sha:
            header_parts.append(f"commit={source_commit_sha[:12]}")
        if timestamp:
            header_parts.append(f"timestamp={timestamp}")
        if source_url:
            header_parts.append(f"url={source_url}")

        block = f"{' | '.join(header_parts)}\n```{language}\n{content}\n```"
        if not blocks and len(block) > max_context_chars:
            allowed_content = max(200, max_context_chars - (len(block) - len(content)) - 20)
            content = f"{content[:allowed_content]}\n... [truncated]"
            block = f"{' | '.join(header_parts)}\n```{language}\n{content}\n```"
        elif blocks and used_chars + len(block) > max_context_chars:
            truncated = len(chunks) - (idx - 1)
            break

        blocks.append(block)
        used_chars += len(block) + 2
        evidences.append(
            RetrievedEvidence(
                citation_label=label,
                chunk_id=str(payload.get("chunk_id") or item.get("id") or label),
                document_id=str(payload.get("document_id") or ""),
                repository_id=str(payload.get("repository_id") or ""),
                file_path=file_path,
                start_line=start_line,
                end_line=end_line,
                language=language,
                document_type=document_type,
                symbol_name=symbol_name,
                qualified_name=qualified_name,
                source_commit_sha=source_commit_sha,
                content=content,
                score=float(item.get("score") or 0.0),
                source_type=source_type,
                source_url=source_url,
                page_number=int(page_number) if page_number is not None else None,
                api_path=api_path,
                http_method=http_method,
                issue_key=issue_key,
                pr_number=pr_number,
                commit_sha=commit_sha,
                timestamp=timestamp,
            )
        )

    if not blocks:
        return GroundedContext(
            context_text="No valid source chunks with provenance metadata were retrieved.",
            evidences=[],
            truncated_count=0,
        )

    return GroundedContext(
        context_text="\n\n".join(blocks),
        evidences=evidences,
        truncated_count=truncated,
    )


def build_github_citation_url(
    citation: dict,
    repository_url: str,
    *,
    default_branch: str = "",
) -> str:
    """Resolve a direct GitHub link for a code file span, PR, issue, commit, or repo doc."""
    existing = str(citation.get("source_url") or citation.get("github_url") or "").strip()
    if existing.startswith(("http://", "https://")):
        return existing

    base_url = (repository_url or "").strip().rstrip("/")
    if not base_url.startswith(("http://", "https://")) or "github.com" not in base_url.lower():
        return ""

    file_path = str(citation.get("file_path") or "").strip().lstrip("/")
    if not file_path:
        return base_url

    if file_path.startswith("github/"):
        if pr_match := re.search(r"PR-(\d+)", file_path, re.IGNORECASE):
            return f"{base_url}/pull/{pr_match.group(1)}"
        if issue_match := re.search(r"ISSUE-(\d+)", file_path, re.IGNORECASE):
            return f"{base_url}/issues/{issue_match.group(1)}"
        sha = str(citation.get("commit_sha") or citation.get("source_commit_sha") or "").strip()
        if "commits/" in file_path and sha:
            return f"{base_url}/commit/{sha}"
        return base_url

    ref = (
        str(citation.get("source_commit_sha") or "").strip()
        or str(default_branch or "").strip()
        or "HEAD"
    )
    start_line = int(citation.get("start_line") or 0)
    end_line = int(citation.get("end_line") or 0)
    anchor = ""
    if start_line > 0 and end_line > start_line:
        anchor = f"#L{start_line}-L{end_line}"
    elif start_line > 0:
        anchor = f"#L{start_line}"

    return f"{base_url}/blob/{ref}/{file_path}{anchor}"


def enrich_citations_with_github_urls(
    citations: list[dict],
    repo_map: dict[str, tuple[str, str]],
) -> list[dict]:
    """Attach `github_url` (and backfill `source_url` if empty) to citation dicts."""
    if not citations:
        return []
    fallback_repo = next(iter(repo_map.values())) if len(repo_map) == 1 else None
    enriched: list[dict] = []
    for item in citations:
        if not isinstance(item, dict):
            continue
        copy_item = dict(item)
        repo_id = str(copy_item.get("repository_id") or "").strip()
        repo_info = repo_map.get(repo_id) or fallback_repo
        if repo_info:
            resolved_url = build_github_citation_url(
                copy_item,
                repo_info[0],
                default_branch=repo_info[1],
            )
            if resolved_url:
                copy_item["github_url"] = resolved_url
                if not copy_item.get("source_url"):
                    copy_item["source_url"] = resolved_url
        elif copy_item.get("source_url"):
            copy_item["github_url"] = copy_item["source_url"]
        enriched.append(copy_item)
    return enriched


def extract_referenced_citations(
    answer_text: str,
    evidences: list[RetrievedEvidence],
) -> list[dict]:
    """Return structured verified citations, flagging which ones were explicitly referenced."""
    referenced_labels = {f"C{match}" for match in _CITATION_PATTERN.findall(answer_text or "")}
    return [
        evidence.to_citation_dict(referenced=evidence.citation_label in referenced_labels)
        for evidence in evidences
    ]


def format_graph_context_text(graph_context: dict | None) -> str:
    """Format verified vs inferred knowledge graph edges cleanly without blurring certainty."""
    if not graph_context:
        return ""
    verified = graph_context.get("verified_relationships") or []
    inferred = graph_context.get("inferred_relationships") or []
    sections: list[str] = []

    if verified:
        lines = ["Verified Knowledge Graph Relationships (deterministic source evidence):"]
        for rel in verified:
            ev_summary = ""
            if rel.get("evidence"):
                first = rel["evidence"][0]
                ev_summary = f" | evidence={first.get('file_path', '')} {first.get('excerpt', '')}".strip()
            lines.append(
                f"- [VERIFIED] {rel['source_name']} ({rel['source_type']}) "
                f"--[{rel['relation_type']}]--> {rel['target_name']} ({rel['target_type']})"
                f" | source={rel.get('inference_source', '')}{ev_summary}"
            )
        sections.append("\n".join(lines))

    if inferred:
        lines = [
            "Inferred Relationships (HEURISTIC HYPOTHESES ONLY — NOT VERIFIED FACTS; "
            "label explicitly as Inferred with confidence if referenced):"
        ]
        for rel in inferred:
            ev_summary = ""
            if rel.get("evidence"):
                first = rel["evidence"][0]
                ev_summary = f" | evidence={first.get('file_path', '')} {first.get('excerpt', '')}".strip()
            lines.append(
                f"- [INFERRED confidence={rel.get('confidence', 0.0)} "
                f"source={rel.get('inference_source', '')}] "
                f"{rel['source_name']} ({rel['source_type']}) "
                f"--[{rel['relation_type']}]--> {rel['target_name']} ({rel['target_type']}){ev_summary}"
            )
        sections.append("\n".join(lines))

    return "\n\n".join(sections)
