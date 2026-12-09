"""HTML documentation parser using BeautifulSoup to extract headings, sections, and tables."""

from bs4 import BeautifulSoup

from core.parsing.interfaces import BaseDocumentParser
from core.parsing.models import ParsedImport, ParsedSymbol, ParseResult

_NOISE_TAGS = ("script", "style", "noscript", "svg")


class HtmlDocumentParser(BaseDocumentParser):
    """Parse HTML docs preserving document title, heading sections, tables, and links."""

    name = "html_document_parser"
    version = "1.0.0"
    supported_languages = ("html",)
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

        soup = BeautifulSoup(content, "html.parser")
        for tag in soup(_NOISE_TAGS):
            tag.decompose()

        title_tag = soup.find("title")
        doc_title = title_tag.get_text(" ", strip=True) if title_tag else ""
        canonical = soup.find("link", rel="canonical")
        if canonical and canonical.get("href") and not meta.get("source_url"):
            meta["source_url"] = str(canonical["href"]).strip()

        links: list[str] = []
        for a in soup.find_all("a", href=True):
            href = str(a["href"]).strip()
            if href.startswith(("http://", "https://")):
                links.append(href)

        tables: list[dict] = []
        for table in soup.find_all("table"):
            headers = [th.get_text(" ", strip=True) for th in table.find_all("th")]
            rows: list[list[str]] = []
            for tr in table.find_all("tr"):
                cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                if cells:
                    rows.append(cells)
            if headers or rows:
                start_line = getattr(table, "sourceline", None) or 1
                tables.append(
                    {
                        "headers": headers,
                        "rows": rows,
                        "start_line": max(1, int(start_line)),
                        "raw": _format_table_markdown(headers, rows),
                    }
                )

        sections: list[dict] = []
        symbols: list[ParsedSymbol] = []
        heading_tags = soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"])
        total_lines = max(1, len(content.splitlines()))
        stack: list[tuple[int, str]] = []

        if heading_tags:
            for idx, h_tag in enumerate(heading_tags):
                level = int(h_tag.name[1])
                heading_text = h_tag.get_text(" ", strip=True) or f"Section {idx + 1}"
                start_line = max(1, int(getattr(h_tag, "sourceline", None) or 1))
                next_line = (
                    max(
                        start_line,
                        int(getattr(heading_tags[idx + 1], "sourceline", None) or start_line) - 1,
                    )
                    if idx + 1 < len(heading_tags)
                    else total_lines
                )

                while stack and stack[-1][0] >= level:
                    stack.pop()
                stack.append((level, heading_text))
                headings_path = [item[1] for item in stack]
                qualified = " > ".join(headings_path)

                section_parts = [heading_text]
                for sib in h_tag.next_siblings:
                    if getattr(sib, "name", None) in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                        break
                    text_chunk = (
                        sib.get_text(" ", strip=True)
                        if hasattr(sib, "get_text")
                        else str(sib).strip()
                    )
                    if text_chunk:
                        section_parts.append(text_chunk)

                section_content = "\n".join(section_parts).strip()
                symbols.append(
                    ParsedSymbol(
                        name=heading_text,
                        kind="section",
                        qualified_name=qualified,
                        start_line=start_line,
                        end_line=max(start_line, next_line),
                        parent=" > ".join(headings_path[:-1]) if len(headings_path) > 1 else None,
                        signature=f"<{h_tag.name}>{heading_text}</{h_tag.name}>",
                    )
                )
                sections.append(
                    {
                        "title": heading_text,
                        "qualified_title": qualified,
                        "headings": headings_path,
                        "level": level,
                        "start_line": start_line,
                        "end_line": max(start_line, next_line),
                        "content": section_content,
                    }
                )
        else:
            root = soup.body or soup
            plain_text = root.get_text("\n", strip=True)
            title = doc_title or file_path
            if plain_text:
                symbols.append(
                    ParsedSymbol(
                        name=title,
                        kind="section",
                        qualified_name=title,
                        start_line=1,
                        end_line=total_lines,
                    )
                )
                sections.append(
                    {
                        "title": title,
                        "qualified_title": title,
                        "headings": [title],
                        "level": 1,
                        "start_line": 1,
                        "end_line": total_lines,
                        "content": plain_text,
                    }
                )

        if doc_title:
            meta["title"] = doc_title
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
            imports=[ParsedImport(module=u, kind="reference") for u in dict.fromkeys(links)],
            source_metadata=meta,
            parser_name=self.name,
            parser_version=self.version,
            status="parsed" if sections else "empty",
        )


def _format_table_markdown(headers: list[str], rows: list[list[str]]) -> str:
    lines: list[str] = []
    if headers:
        lines.append("| " + " | ".join(headers) + " |")
        lines.append("| " + " | ".join(["---"] * len(headers)) + " |")
    for row in rows:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)
