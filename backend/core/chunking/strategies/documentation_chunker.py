"""Documentation-aware chunking strategy for Markdown, HTML documentation, and PDFs."""

from core.chunking.config import ChunkingConfig
from core.chunking.interfaces import BaseChunkingStrategy
from core.chunking.models import CanonicalChunk, CanonicalDocument
from core.chunking.strategies.base_helpers import build_canonical_chunk
from core.chunking.strategies.splitting import (
    pack_structural_blocks,
    split_lines_into_structural_blocks,
    split_single_block_by_token_window,
)
from core.chunking.tokenizer import TokenCounter


class DocumentationChunker(BaseChunkingStrategy):
    """Chunk Markdown, HTML, and PDF documentation preserving headings, pages, and tables."""

    name = "documentation_aware_chunker"
    supported_document_types = ("documentation",)

    def supports(self, document: CanonicalDocument) -> bool:
        if document.document_type != "documentation":
            return False
        pr = document.parse_result
        if pr is None or pr.status not in {"parsed", "partial"}:
            return False
        return document.language in {"markdown", "html", "pdf"}

    def _chunk_pdf(
        self,
        document: CanonicalDocument,
        *,
        config: ChunkingConfig,
        token_counter: TokenCounter,
    ) -> list[CanonicalChunk]:
        meta = document.parse_result.source_metadata if document.parse_result else document.source_metadata
        pages = meta.get("pages") or []
        chunks: list[CanonicalChunk] = []

        for page in pages:
            page_num = int(page.get("page_number") or 1)
            page_text = (page.get("text") or "").strip()
            if not page_text:
                continue

            headings = list(page.get("headings") or [])
            tables = list(page.get("tables") or [])
            start_line = int(page.get("start_line") or 1)
            end_line = int(page.get("end_line") or start_line)

            header_prefix = (
                f"[Page {page_num}] "
                + (f"{' > '.join(headings)}\n" if headings else "")
            )
            tokens = token_counter.count_tokens(header_prefix + page_text)
            if tokens <= config.max_tokens:
                chunks.append(
                    build_canonical_chunk(
                        document=document,
                        config=config,
                        token_counter=token_counter,
                        content=f"{header_prefix}{page_text}".strip(),
                        symbol_key=f"pdf:page:{page_num}",
                        start_line=start_line,
                        end_line=end_line,
                        chunker_name=self.name,
                        extra_location={"page_number": page_num, "page_end": page_num},
                        metadata={
                            "chunk_role": "pdf_page",
                            "source_type": "pdf",
                            "page_number": page_num,
                            "page_end": page_num,
                            "headings": headings,
                            "tables": tables,
                            "title": meta.get("title", ""),
                            "author": meta.get("author", ""),
                            "symbol_name": headings[0] if headings else f"Page {page_num}",
                            "qualified_name": f"Page {page_num}" + (f": {headings[0]}" if headings else ""),
                        },
                    )
                )
            else:
                windows = split_single_block_by_token_window(
                    lines=page_text.splitlines(),
                    start_line=start_line,
                    config=config,
                    token_counter=token_counter,
                )
                for idx, (w_start, w_end, w_text) in enumerate(windows, start=1):
                    chunks.append(
                        build_canonical_chunk(
                            document=document,
                            config=config,
                            token_counter=token_counter,
                            content=f"{header_prefix}{w_text}".strip(),
                            symbol_key=f"pdf:page:{page_num}:part:{idx}",
                            start_line=w_start,
                            end_line=w_end,
                            chunker_name=self.name,
                            extra_location={"page_number": page_num, "page_end": page_num},
                            metadata={
                                "chunk_role": "pdf_page_segment",
                                "source_type": "pdf",
                                "page_number": page_num,
                                "page_end": page_num,
                                "part_index": idx,
                                "total_parts": len(windows),
                                "headings": headings,
                                "tables": tables if idx == 1 else [],
                                "title": meta.get("title", ""),
                                "symbol_name": f"Page {page_num} (part {idx})",
                                "qualified_name": f"Page {page_num} (part {idx})",
                            },
                        )
                    )
        return chunks

    def chunk(
        self,
        document: CanonicalDocument,
        *,
        config: ChunkingConfig,
        token_counter: TokenCounter,
    ) -> list[CanonicalChunk]:
        if document.language == "pdf":
            return self._chunk_pdf(document, config=config, token_counter=token_counter)

        meta = document.parse_result.source_metadata if document.parse_result else document.source_metadata
        sections = meta.get("sections") or []
        if not sections:
            return []

        all_tables = meta.get("tables") or []
        chunks: list[CanonicalChunk] = []

        for sec_idx, sec in enumerate(sections, start=1):
            sec_content = (sec.get("content") or "").strip()
            if not sec_content:
                continue

            headings = list(sec.get("headings") or [])
            qualified = str(sec.get("qualified_title") or sec.get("title") or f"Section {sec_idx}")
            start_line = int(sec.get("start_line") or 1)
            end_line = int(sec.get("end_line") or start_line)

            sec_tables = [
                tbl
                for tbl in all_tables
                if start_line <= int(tbl.get("start_line") or 0) <= end_line
            ]
            breadcrumb = " > ".join(headings) if headings else qualified
            formatted = (
                sec_content
                if sec_content.lstrip().startswith("#")
                else f"# {breadcrumb}\n{sec_content}"
            )

            if token_counter.count_tokens(formatted) <= config.max_tokens:
                chunks.append(
                    build_canonical_chunk(
                        document=document,
                        config=config,
                        token_counter=token_counter,
                        content=formatted,
                        symbol_key=f"doc:sec:{sec_idx}:{qualified}",
                        start_line=start_line,
                        end_line=end_line,
                        chunker_name=self.name,
                        metadata={
                            "chunk_role": "documentation_section",
                            "source_type": document.language,
                            "headings": headings,
                            "heading_level": int(sec.get("level") or 1),
                            "tables": sec_tables,
                            "symbol_name": str(sec.get("title") or qualified),
                            "qualified_name": qualified,
                        },
                    )
                )
            else:
                parent_preview = "\n".join(formatted.splitlines()[:6])
                parent_chunk = build_canonical_chunk(
                    document=document,
                    config=config,
                    token_counter=token_counter,
                    content=parent_preview,
                    symbol_key=f"doc:sec:{sec_idx}:parent",
                    start_line=start_line,
                    end_line=end_line,
                    chunker_name=self.name,
                    metadata={
                        "chunk_role": "section_context",
                        "source_type": document.language,
                        "headings": headings,
                        "heading_level": int(sec.get("level") or 1),
                        "symbol_name": str(sec.get("title") or qualified),
                        "qualified_name": qualified,
                    },
                )
                chunks.append(parent_chunk)

                blocks = split_lines_into_structural_blocks(sec_content.splitlines(), start_line)
                segments = pack_structural_blocks(
                    blocks=blocks, config=config, token_counter=token_counter
                )
                for p_idx, (s_start, s_end, s_text) in enumerate(segments, start=1):
                    seg_body = f"Section: {breadcrumb}\n{s_text}"
                    chunks.append(
                        build_canonical_chunk(
                            document=document,
                            config=config,
                            token_counter=token_counter,
                            content=seg_body,
                            symbol_key=f"doc:sec:{sec_idx}:part:{p_idx}",
                            start_line=s_start,
                            end_line=s_end,
                            parent_chunk_id=parent_chunk.chunk_id,
                            chunker_name=self.name,
                            metadata={
                                "chunk_role": "documentation_segment",
                                "source_type": document.language,
                                "headings": headings,
                                "heading_level": int(sec.get("level") or 1),
                                "part_index": p_idx,
                                "total_parts": len(segments),
                                "tables": sec_tables if p_idx == 1 else [],
                                "symbol_name": str(sec.get("title") or qualified),
                                "qualified_name": f"{qualified} (part {p_idx})",
                            },
                        )
                    )

        return chunks
