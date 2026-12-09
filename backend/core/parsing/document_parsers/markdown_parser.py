"""Markdown parser using markdown-it-py to extract heading hierarchy, sections, and tables."""

from markdown_it import MarkdownIt

from core.parsing.interfaces import BaseDocumentParser
from core.parsing.models import ParsedImport, ParsedSymbol, ParseResult


def _build_md_engine() -> MarkdownIt:
    md = MarkdownIt("commonmark")
    md.enable("table")
    return md


class MarkdownDocumentParser(BaseDocumentParser):
    """Parse Markdown documentation preserving heading hierarchy, code fences, and tables."""

    name = "markdown_document_parser"
    version = "1.0.0"
    supported_languages = ("markdown",)
    supported_document_types = ("documentation",)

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
        meta = dict(source_metadata or {})
        if not content or not content.strip():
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

        lines = content.splitlines()
        total_lines = len(lines)
        tokens = _build_md_engine().parse(content)

        raw_headings: list[dict] = []
        tables: list[dict] = []
        links: list[str] = []

        idx = 0
        while idx < len(tokens):
            tok = tokens[idx]
            if tok.type == "heading_open":
                level = int(tok.tag[1:]) if tok.tag.startswith("h") else 1
                start_line = (tok.map[0] + 1) if tok.map else 1
                title = ""
                if idx + 1 < len(tokens) and tokens[idx + 1].type == "inline":
                    title = tokens[idx + 1].content.strip()
                raw_headings.append(
                    {
                        "level": level,
                        "title": title,
                        "start_line": start_line,
                    }
                )
            elif tok.type == "table_open":
                start_line = (tok.map[0] + 1) if tok.map else 1
                end_line = (tok.map[1]) if tok.map else start_line
                table_data = _extract_table_tokens(tokens, idx)
                table_data["start_line"] = start_line
                table_data["end_line"] = max(start_line, end_line)
                table_data["raw"] = "\n".join(lines[start_line - 1 : end_line])
                tables.append(table_data)
            elif tok.type == "inline" and tok.children:
                for child in tok.children:
                    if child.type == "link_open":
                        href = child.attrGet("href")
                        if href and href.startswith(("http://", "https://")):
                            links.append(href)
            idx += 1

        symbols: list[ParsedSymbol] = []
        sections: list[dict] = []
        stack: list[tuple[int, str]] = []

        if raw_headings and raw_headings[0]["start_line"] > 1:
            preamble_end = raw_headings[0]["start_line"] - 1
            preamble_text = "\n".join(lines[:preamble_end]).strip()
            if preamble_text:
                sections.append(
                    {
                        "title": "Introduction",
                        "qualified_title": "Introduction",
                        "headings": ["Introduction"],
                        "level": 1,
                        "start_line": 1,
                        "end_line": preamble_end,
                        "content": preamble_text,
                    }
                )

        for i, h in enumerate(raw_headings):
            level = h["level"]
            title = h["title"] or f"Section {i + 1}"
            start_line = h["start_line"]
            end_line = (
                max(start_line, raw_headings[i + 1]["start_line"] - 1)
                if i + 1 < len(raw_headings)
                else max(start_line, total_lines)
            )
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            headings_path = [item[1] for item in stack]
            qualified = " > ".join(headings_path)
            section_content = "\n".join(lines[start_line - 1 : end_line]).strip()

            symbols.append(
                ParsedSymbol(
                    name=title,
                    kind="section",
                    qualified_name=qualified,
                    start_line=start_line,
                    end_line=end_line,
                    parent=" > ".join(headings_path[:-1]) if len(headings_path) > 1 else None,
                    signature=f"{'#' * level} {title}",
                )
            )
            sections.append(
                {
                    "title": title,
                    "qualified_title": qualified,
                    "headings": headings_path,
                    "level": level,
                    "start_line": start_line,
                    "end_line": end_line,
                    "content": section_content,
                }
            )

        if not sections:
            sections.append(
                {
                    "title": file_path,
                    "qualified_title": file_path,
                    "headings": [file_path],
                    "level": 1,
                    "start_line": 1,
                    "end_line": max(1, total_lines),
                    "content": content.strip(),
                }
            )

        imports = [ParsedImport(module=url, kind="reference", start_line=1, end_line=1) for url in dict.fromkeys(links)]
        meta["headings"] = [s["qualified_title"] for s in sections]
        meta["sections"] = sections
        meta["tables"] = tables
        if links:
            meta["links"] = list(dict.fromkeys(links))

        return ParseResult(
            document_id=document_id,
            file_path=file_path,
            language=language,
            document_type=document_type,
            symbols=symbols,
            imports=imports,
            source_metadata=meta,
            parser_name=self.name,
            parser_version=self.version,
            status="parsed",
        )


def _extract_table_tokens(tokens: list, start_idx: int) -> dict:
    headers: list[str] = []
    rows: list[list[str]] = []
    in_head = False
    current_row: list[str] = []
    i = start_idx + 1
    while i < len(tokens):
        t = tokens[i]
        if t.type == "table_close":
            break
        if t.type == "thead_open":
            in_head = True
        elif t.type == "thead_close":
            in_head = False
        elif t.type == "tr_open":
            current_row = []
        elif t.type == "tr_close":
            if in_head and not headers:
                headers = current_row
            else:
                rows.append(current_row)
        elif t.type in {"th_open", "td_open"}:
            cell_text = ""
            if i + 1 < len(tokens) and tokens[i + 1].type == "inline":
                cell_text = tokens[i + 1].content.strip()
            current_row.append(cell_text)
        i += 1
    return {"headers": headers, "rows": rows}
