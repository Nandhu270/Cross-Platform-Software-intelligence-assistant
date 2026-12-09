"""Shared chunk assembly helper to keep metadata and provenance consistent across strategies."""

from core.chunking.config import ChunkingConfig
from core.chunking.models import (
    CanonicalChunk,
    CanonicalDocument,
    compute_content_hash,
    generate_stable_chunk_id,
)
from core.chunking.tokenizer import TokenCounter


def build_canonical_chunk(
    *,
    document: CanonicalDocument,
    config: ChunkingConfig,
    token_counter: TokenCounter,
    content: str,
    symbol_key: str,
    start_line: int,
    end_line: int,
    chunker_name: str,
    parent_chunk_id: str | None = None,
    metadata: dict | None = None,
    extra_location: dict | None = None,
) -> CanonicalChunk:
    """Assemble a CanonicalChunk preserving org/project scope, provenance, and version."""
    clean_content = content.strip()
    content_hash = compute_content_hash(clean_content)
    safe_start = max(1, int(start_line))
    safe_end = max(safe_start, int(end_line))

    chunk_id = generate_stable_chunk_id(
        document_id=document.document_id,
        symbol_key=symbol_key,
        start_line=safe_start,
        end_line=safe_end,
        content_hash=content_hash,
        chunk_version=config.chunk_version,
    )

    source_meta = document.source_metadata or {}
    source_location = {
        "file_path": document.file_path,
        "start_line": safe_start,
        "end_line": safe_end,
        "source_commit_sha": document.source_commit_sha,
    }
    if source_meta.get("source_url"):
        source_location["source_url"] = str(source_meta["source_url"])
    if extra_location:
        source_location.update(extra_location)

    merged_meta = {
        "organization_id": document.organization_id,
        "project_id": document.project_id,
        "repository_id": document.repository_id,
        "file_path": document.file_path,
        "language": document.language,
        "source_commit_sha": document.source_commit_sha,
        "start_line": safe_start,
        "end_line": safe_end,
        "token_count": token_counter.count_tokens(clean_content),
        "chunker": chunker_name,
        "chunk_version": config.chunk_version,
    }
    if source_meta.get("source_type"):
        merged_meta["source_type"] = source_meta["source_type"]
    if source_meta.get("source_url"):
        merged_meta["source_url"] = str(source_meta["source_url"])
    if source_meta.get("permissions"):
        merged_meta["permissions"] = source_meta["permissions"]
    if source_meta.get("created_at") or source_meta.get("timestamp"):
        merged_meta["timestamp"] = str(
            source_meta.get("updated_at")
            or source_meta.get("created_at")
            or source_meta.get("timestamp")
            or ""
        )
    if metadata:
        merged_meta.update(metadata)

    return CanonicalChunk(
        chunk_id=chunk_id,
        document_id=document.document_id,
        project_id=document.project_id,
        content=clean_content,
        document_type=document.document_type,
        metadata=merged_meta,
        parent_chunk_id=parent_chunk_id,
        source_location=source_location,
        content_hash=content_hash,
        chunk_version=config.chunk_version,
    )
