"""Canonical document and chunk models, hashing, IDs, and validation."""

import hashlib
import uuid
from dataclasses import dataclass, field

from core.parsing.models import ParseResult, VALID_DOCUMENT_TYPES

EXTENDED_DOCUMENT_TYPES = VALID_DOCUMENT_TYPES | frozenset(
    {"jira_issue", "github_issue", "pull_request", "commit"}
)


class ChunkValidationError(ValueError):
    """Raised when a CanonicalChunk fails structural or provenance validation."""


def compute_content_hash(content: str) -> str:
    """Return deterministic SHA-256 hex digest for chunk or document text."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def generate_stable_chunk_id(
    *,
    document_id: str,
    symbol_key: str,
    start_line: int,
    end_line: int,
    content_hash: str,
    chunk_version: str,
) -> str:
    """Generate a deterministic, collision-resistant chunk identifier."""
    seed = (
        f"{chunk_version}|{document_id}|{symbol_key}|"
        f"{start_line}:{end_line}|{content_hash}"
    )
    uid = uuid.uuid5(uuid.NAMESPACE_URL, seed)
    return f"chk_{uid.hex[:24]}"


@dataclass
class CanonicalDocument:
    """Normalized source document fed into chunking strategies."""

    document_id: str
    project_id: str
    organization_id: str
    repository_id: str
    file_path: str
    language: str
    document_type: str
    content: str
    source_commit_sha: str = ""
    content_hash: str = ""
    parse_result: ParseResult | None = None
    source_metadata: dict = field(default_factory=dict)

    def __post_init__(self):
        if not self.content_hash and self.content is not None:
            self.content_hash = compute_content_hash(self.content)


def canonical_document_from_parse_result(
    parse_result: ParseResult,
    *,
    project_id: str,
    organization_id: str,
    repository_id: str,
    content: str,
    source_commit_sha: str = "",
) -> CanonicalDocument:
    """Construct a CanonicalDocument from a Phase 4 ParseResult and decoded source text."""
    commit = source_commit_sha or str(
        parse_result.source_metadata.get("source_commit_sha", "")
    )
    return CanonicalDocument(
        document_id=parse_result.document_id,
        project_id=project_id,
        organization_id=organization_id,
        repository_id=repository_id,
        file_path=parse_result.file_path,
        language=parse_result.language,
        document_type=parse_result.document_type,
        content=content,
        source_commit_sha=commit,
        parse_result=parse_result,
        source_metadata=dict(parse_result.source_metadata),
    )


@dataclass
class CanonicalChunk:
    """Common chunk schema produced by all chunking strategies."""

    chunk_id: str
    document_id: str
    project_id: str
    content: str
    document_type: str
    metadata: dict
    parent_chunk_id: str | None
    source_location: dict
    content_hash: str
    chunk_version: str

    def to_dict(self) -> dict:
        """Serialize chunk to the canonical dictionary contract."""
        return {
            "chunk_id": self.chunk_id,
            "document_id": self.document_id,
            "project_id": self.project_id,
            "content": self.content,
            "document_type": self.document_type,
            "metadata": dict(self.metadata),
            "parent_chunk_id": self.parent_chunk_id,
            "source_location": dict(self.source_location),
            "content_hash": self.content_hash,
            "chunk_version": self.chunk_version,
        }


def validate_chunk(chunk: CanonicalChunk) -> CanonicalChunk:
    """Validate required fields, source line bounds, and content hash integrity."""
    if not isinstance(chunk, CanonicalChunk):
        raise ChunkValidationError("Chunk must be a CanonicalChunk instance.")
    if not chunk.chunk_id or not str(chunk.chunk_id).strip():
        raise ChunkValidationError("chunk_id is required.")
    if not chunk.document_id or not str(chunk.document_id).strip():
        raise ChunkValidationError("document_id is required.")
    if not chunk.project_id or not str(chunk.project_id).strip():
        raise ChunkValidationError("project_id is required.")
    if not chunk.content or not chunk.content.strip():
        raise ChunkValidationError("Chunk content must not be empty.")
    if chunk.document_type not in EXTENDED_DOCUMENT_TYPES:
        raise ChunkValidationError(f"Invalid document_type: '{chunk.document_type}'.")
    if not chunk.chunk_version or not str(chunk.chunk_version).strip():
        raise ChunkValidationError("chunk_version is required.")

    expected_hash = compute_content_hash(chunk.content)
    if chunk.content_hash != expected_hash:
        raise ChunkValidationError("content_hash does not match SHA-256 of content.")

    loc = chunk.source_location
    if not isinstance(loc, dict):
        raise ChunkValidationError("source_location must be a dict.")
    if not loc.get("file_path"):
        raise ChunkValidationError("source_location.file_path is required.")
    start_line = loc.get("start_line")
    end_line = loc.get("end_line")
    if not isinstance(start_line, int) or not isinstance(end_line, int):
        raise ChunkValidationError("source_location start_line and end_line must be integers.")
    if start_line < 1 or end_line < start_line:
        raise ChunkValidationError(
            f"Invalid source_location line range [{start_line}, {end_line}]."
        )

    if chunk.parent_chunk_id is not None and chunk.parent_chunk_id == chunk.chunk_id:
        raise ChunkValidationError("parent_chunk_id cannot reference itself.")

    return chunk


def validate_chunks(chunks: list[CanonicalChunk]) -> list[CanonicalChunk]:
    """Validate every chunk and check uniqueness and parent-child link integrity."""
    seen_ids: set[str] = set()
    for chunk in chunks:
        validate_chunk(chunk)
        if chunk.chunk_id in seen_ids:
            raise ChunkValidationError(f"Duplicate chunk_id detected: '{chunk.chunk_id}'.")
        seen_ids.add(chunk.chunk_id)

    for chunk in chunks:
        if chunk.parent_chunk_id is not None and chunk.parent_chunk_id not in seen_ids:
            raise ChunkValidationError(
                f"Chunk '{chunk.chunk_id}' references missing parent_chunk_id '{chunk.parent_chunk_id}'."
            )

    return chunks
