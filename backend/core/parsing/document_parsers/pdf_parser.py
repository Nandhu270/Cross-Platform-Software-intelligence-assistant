"""PDF document parser using pypdf for page-by-page text, heading, table, and metadata extraction."""

import io
import re

from pypdf import PdfReader

from core.parsing.interfaces import BaseDocumentParser
from core.parsing.models import ParseErrorRecord, ParsedSymbol, ParseResult

_HEADING_LINE_RE = re.compile(r"^(?:[A-Z0-9][A-Za-z0-9\s,:\-/]{2,70}|\d+(?:\.\d+)*\s+[A-Z].{2,70})$")


def _extract_page_tables(text: str) -> list[dict]:
    """Detect simple pipe-delimited or multi-column aligned tabular blocks within PDF page text."""
    tables: list[dict] = []
    block: list[list[str]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if "|" in line:
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len([c for c in cells if c]) >= 2:
                block.append(cells)
                continue
        if re.search(r"\s{3,}", line):
            cells = [c.strip() for c in re.split(r"\s{3,}", line) if c.strip()]
            if len(cells) >= 2:
                block.append(cells)
                continue
        if len(block) >= 2:
            tables.append({"headers": block[0], "rows": block[1:]})
        block = []
    if len(block) >= 2:
        tables.append({"headers": block[0], "rows": block[1:]})
    return tables


def _detect_page_headings(text: str) -> list[str]:
    headings: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.endswith("."):
            continue
        if _HEADING_LINE_RE.match(stripped) and len(stripped.split()) <= 10:
            headings.append(stripped)
    return headings[:12]


class PdfDocumentParser(BaseDocumentParser):
    """Parse PDF bytes via pypdf preserving page numbers, headings, tables, and PDF metadata."""

    name = "pdf_document_parser"
    version = "1.0.0"
    supported_languages = ("pdf",)
    supported_document_types = ("documentation",)

    def parse_bytes(
        self,
        *,
        document_id: str,
        file_path: str,
        raw_bytes: bytes,
        language: str = "pdf",
        document_type: str = "documentation",
        source_metadata: dict | None = None,
    ) -> ParseResult:
        meta = dict(source_metadata or {})
        if not raw_bytes:
            return ParseResult(
                document_id=document_id,
                file_path=file_path,
                language=language,
                document_type=document_type,
                source_metadata=meta,
                parser_name=self.name,
                parser_version=self.version,
                status="empty",
            )

        errors: list[ParseErrorRecord] = []
        pages: list[dict] = []
        symbols: list[ParsedSymbol] = []
        all_tables: list[dict] = []
        all_headings: list[str] = []

        try:
            reader = PdfReader(io.BytesIO(raw_bytes))
            if getattr(reader, "is_encrypted", False):
                return ParseResult(
                    document_id=document_id,
                    file_path=file_path,
                    language=language,
                    document_type=document_type,
                    source_metadata=meta,
                    parser_name=self.name,
                    parser_version=self.version,
                    status="failed",
                    errors=[
                        ParseErrorRecord(
                            message="PDF document is encrypted and cannot be extracted.",
                            severity="error",
                        )
                    ],
                )

            pdf_info = reader.metadata or {}
            if getattr(pdf_info, "title", None):
                meta["title"] = str(pdf_info.title)
            if getattr(pdf_info, "author", None):
                meta["author"] = str(pdf_info.author)
            if getattr(pdf_info, "creation_date", None):
                meta["creation_date"] = str(pdf_info.creation_date)

            extracted_chunks: list[str] = []
            running_line = 1
            for page_idx, page in enumerate(reader.pages, start=1):
                try:
                    page_text = (page.extract_text() or "").strip()
                except Exception as exc:
                    errors.append(
                        ParseErrorRecord(
                            message=f"Failed to extract page {page_idx}: {exc}",
                            line=page_idx,
                            severity="warning",
                        )
                    )
                    page_text = ""

                page_headings = _detect_page_headings(page_text)
                page_tables = _extract_page_tables(page_text)
                for tbl in page_tables:
                    tbl["page_number"] = page_idx
                all_tables.extend(page_tables)
                all_headings.extend(page_headings)

                line_count = max(1, len(page_text.splitlines()) if page_text else 1)
                start_line = running_line
                end_line = running_line + line_count - 1
                running_line = end_line + 1

                pages.append(
                    {
                        "page_number": page_idx,
                        "text": page_text,
                        "headings": page_headings,
                        "tables": page_tables,
                        "start_line": start_line,
                        "end_line": end_line,
                    }
                )
                label = page_headings[0] if page_headings else f"Page {page_idx}"
                symbols.append(
                    ParsedSymbol(
                        name=label,
                        kind="page",
                        qualified_name=f"Page {page_idx}: {label}" if page_headings else label,
                        start_line=start_line,
                        end_line=end_line,
                    )
                )
                if page_text:
                    extracted_chunks.append(page_text)

            meta["page_count"] = len(reader.pages)
            meta["pages"] = pages
            meta["headings"] = list(dict.fromkeys(all_headings))
            meta["tables"] = all_tables
            meta["extracted_text"] = "\n".join(extracted_chunks)

            has_any_text = any(p["text"] for p in pages)
            status_val = "partial" if errors else ("parsed" if has_any_text else "empty")

            return ParseResult(
                document_id=document_id,
                file_path=file_path,
                language=language,
                document_type=document_type,
                symbols=symbols,
                source_metadata=meta,
                parser_name=self.name,
                parser_version=self.version,
                status=status_val,
                errors=errors,
            )
        except Exception as exc:
            return ParseResult(
                document_id=document_id,
                file_path=file_path,
                language=language,
                document_type=document_type,
                source_metadata=meta,
                parser_name=self.name,
                parser_version=self.version,
                status="failed",
                errors=[ParseErrorRecord(message=f"PDF parse error: {exc}", severity="error")],
            )

    def parse(
        self,
        *,
        document_id: str,
        file_path: str,
        content: str,
        language: str,
        document_type: str,
        source_metadata: dict | None = None,
    ) -> ParseResult:
        raw_bytes = content.encode("latin-1", errors="ignore") if content else b""
        return self.parse_bytes(
            document_id=document_id,
            file_path=file_path,
            raw_bytes=raw_bytes,
            language=language,
            document_type=document_type,
            source_metadata=source_metadata,
        )
