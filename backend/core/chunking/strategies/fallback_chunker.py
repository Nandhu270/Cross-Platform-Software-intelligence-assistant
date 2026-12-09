"""Generic structural fallback chunker for unsupported languages and documents."""

import re

from core.chunking.config import ChunkingConfig
from core.chunking.interfaces import BaseChunkingStrategy
from core.chunking.models import (
    CanonicalChunk,
    CanonicalDocument,
    compute_content_hash,
    generate_stable_chunk_id,
)
from core.chunking.strategies.splitting import (
    pack_structural_blocks,
    split_lines_into_structural_blocks,
)
from core.chunking.tokenizer import TokenCounter

_HEADING_LINE_RE = re.compile(r"^#{1,6}\s+.+")


class GenericFallbackChunker(BaseChunkingStrategy):
    """Chunks unsupported languages, docs, specs, and text using line/paragraph boundaries."""

    name = "generic_fallback_chunker"
    supported_document_types = ()

    def _split_blocks(
        self, document: CanonicalDocument, lines: list[str]
    ) -> list[tuple[int, int, list[str]]]:
        if document.document_type == "documentation" or document.language == "markdown":
            blocks: list[tuple[int, int, list[str]]] = []
            current: list[str] = []
            start_line = 1
            for idx, line in enumerate(lines, start=1):
                if _HEADING_LINE_RE.match(line) and current:
                    blocks.append((start_line, idx - 1, current))
                    current = [line]
                    start_line = idx
                elif line.strip() == "":
                    if current:
                        blocks.append((start_line, idx - 1, current))
                        current = []
                    start_line = idx + 1
                else:
                    if not current:
                        start_line = idx
                    current.append(line)
            if current:
                blocks.append((start_line, len(lines), current))
            return blocks

        return split_lines_into_structural_blocks(lines, 1)

    def chunk(
        self,
        document: CanonicalDocument,
        *,
        config: ChunkingConfig,
        token_counter: TokenCounter,
    ) -> list[CanonicalChunk]:
        lines = document.content.splitlines()
        if not lines:
            return []

        blocks = self._split_blocks(document, lines)
        segments = pack_structural_blocks(
            blocks=blocks, config=config, token_counter=token_counter
        )

        chunks: list[CanonicalChunk] = []
        total = len(segments)
        for idx, (start_line, end_line, text) in enumerate(segments, start=1):
            content_hash = compute_content_hash(text)
            chunk_id = generate_stable_chunk_id(
                document_id=document.document_id,
                symbol_key=f"fallback:{idx}",
                start_line=start_line,
                end_line=end_line,
                content_hash=content_hash,
                chunk_version=config.chunk_version,
            )
            chunks.append(
                CanonicalChunk(
                    chunk_id=chunk_id,
                    document_id=document.document_id,
                    project_id=document.project_id,
                    content=text,
                    document_type=document.document_type,
                    metadata={
                        "chunk_role": "fallback_segment",
                        "file_path": document.file_path,
                        "language": document.language,
                        "source_commit_sha": document.source_commit_sha,
                        "start_line": start_line,
                        "end_line": end_line,
                        "part_index": idx,
                        "total_parts": total,
                        "token_count": token_counter.count_tokens(text),
                        "chunker": self.name,
                    },
                    parent_chunk_id=None,
                    source_location={
                        "file_path": document.file_path,
                        "start_line": start_line,
                        "end_line": end_line,
                        "source_commit_sha": document.source_commit_sha,
                    },
                    content_hash=content_hash,
                    chunk_version=config.chunk_version,
                )
            )
        return chunks
