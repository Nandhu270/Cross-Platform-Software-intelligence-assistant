"""Vector retrieval deduplication, context construction, and citation formatting."""

import re
from dataclasses import dataclass, field

_CITATION_PATTERN = re.compile(r"\[C(\d+)\]")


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

        if chunk_id and chunk_id in seen_chunk_ids:
            continue
        if file_path and start_line > 0 and (file_path, start_line, end_line) in seen_spans:
            continue
        if content_hash and content_hash in seen_hashes:
            continue

        if chunk_id:
            seen_chunk_ids.add(chunk_id)
        if file_path and start_line > 0:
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
    max_context_chars: int = 24000,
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
        if blocks and used_chars + len(block) > max_context_chars:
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
