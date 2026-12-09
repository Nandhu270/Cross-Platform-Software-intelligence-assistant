"""Structured configuration chunking strategy for JSON and YAML files."""

from core.chunking.config import ChunkingConfig
from core.chunking.interfaces import BaseChunkingStrategy
from core.chunking.models import CanonicalChunk, CanonicalDocument
from core.chunking.strategies.base_helpers import build_canonical_chunk
from core.chunking.strategies.splitting import split_single_block_by_token_window
from core.chunking.tokenizer import TokenCounter


class StructuredConfigChunker(BaseChunkingStrategy):
    """Chunk non-OpenAPI JSON and YAML files by top-level key section."""

    name = "structured_config_chunker"
    supported_document_types = ("config",)

    def supports(self, document: CanonicalDocument) -> bool:
        if document.document_type != "config":
            return False
        pr = document.parse_result
        if pr is None or pr.status not in {"parsed", "partial"}:
            return False
        return document.language in {"json", "yaml"} and bool(
            (pr.source_metadata or {}).get("sections")
        )

    def chunk(
        self,
        document: CanonicalDocument,
        *,
        config: ChunkingConfig,
        token_counter: TokenCounter,
    ) -> list[CanonicalChunk]:
        meta = document.parse_result.source_metadata if document.parse_result else document.source_metadata
        sections = meta.get("sections") or []
        tables = meta.get("tables") or []
        chunks: list[CanonicalChunk] = []

        for idx, sec in enumerate(sections, start=1):
            key_path = str(sec.get("key_path") or f"key_{idx}")
            text = (sec.get("content") or "").strip()
            if not text:
                continue
            start_line = int(sec.get("start_line") or 1)
            end_line = int(sec.get("end_line") or start_line)
            sec_tables = [t for t in tables if t.get("key_path") == key_path]
            header = f"{document.file_path} [{key_path}]\n"
            body = f"{header}{text}"

            if token_counter.count_tokens(body) <= config.max_tokens:
                chunks.append(
                    build_canonical_chunk(
                        document=document,
                        config=config,
                        token_counter=token_counter,
                        content=body,
                        symbol_key=f"config:{idx}:{key_path}",
                        start_line=start_line,
                        end_line=end_line,
                        chunker_name=self.name,
                        metadata={
                            "chunk_role": "config_section",
                            "source_type": document.language,
                            "key_path": key_path,
                            "headings": sec.get("headings") or [document.file_path, key_path],
                            "tables": sec_tables,
                            "symbol_name": key_path,
                            "qualified_name": key_path,
                        },
                    )
                )
            else:
                windows = split_single_block_by_token_window(
                    lines=text.splitlines(),
                    start_line=start_line,
                    config=config,
                    token_counter=token_counter,
                )
                for p_idx, (w_start, w_end, w_text) in enumerate(windows, start=1):
                    chunks.append(
                        build_canonical_chunk(
                            document=document,
                            config=config,
                            token_counter=token_counter,
                            content=f"{header}{w_text}",
                            symbol_key=f"config:{idx}:{key_path}:part:{p_idx}",
                            start_line=w_start,
                            end_line=w_end,
                            chunker_name=self.name,
                            metadata={
                                "chunk_role": "config_segment",
                                "source_type": document.language,
                                "key_path": key_path,
                                "headings": sec.get("headings") or [document.file_path, key_path],
                                "part_index": p_idx,
                                "total_parts": len(windows),
                                "symbol_name": key_path,
                                "qualified_name": f"{key_path} (part {p_idx})",
                            },
                        )
                    )

        return chunks
