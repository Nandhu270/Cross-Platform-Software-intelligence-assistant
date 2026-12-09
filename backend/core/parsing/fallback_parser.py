"""Generic fallback text/structural parser for unsupported languages and documents."""

import re
from pathlib import PurePosixPath

from core.parsing.interfaces import BaseParser
from core.parsing.models import ParseResult, ParsedSymbol, validate_parse_result

_MARKDOWN_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_GENERIC_DECL_RE = re.compile(
    r"^\s*(?:pub\s+)?(?:async\s+)?(fn|func|function|def|class|struct|interface|enum|trait|module)\s+([A-Za-z_][A-Za-z0-9_]*)"
)


class GenericFallbackParser(BaseParser):
    """Preserves file metadata and line spans when no Tree-sitter/document parser applies."""

    name = "generic_fallback_parser"
    version = "1.0.0"
    supported_languages = ()
    supported_document_types = ()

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
        lines = content.splitlines() if content else []
        meta.setdefault("line_count", len(lines))
        meta.setdefault("byte_size", len(content.encode("utf-8")))
        meta["ast_parser"] = "none"
        meta["semantic_analysis"] = False
        meta["fallback_mode"] = "line_heuristic"

        if not content or not content.strip():
            return validate_parse_result(
                ParseResult(
                    document_id=document_id,
                    file_path=file_path,
                    language=language,
                    document_type=document_type,
                    symbols=[],
                    imports=[],
                    source_metadata=meta,
                    parser_name=self.name,
                    parser_version=self.version,
                    status="empty",
                    errors=[],
                )
            )

        symbols: list[ParsedSymbol] = []
        if document_type == "documentation" or language == "markdown":
            for idx, line in enumerate(lines, start=1):
                match = _MARKDOWN_HEADING_RE.match(line)
                if match:
                    heading = match.group(2).strip()
                    symbols.append(
                        ParsedSymbol(
                            name=heading[:150],
                            kind="section",
                            qualified_name=heading[:150],
                            start_line=idx,
                            end_line=idx,
                            start_col=1,
                            end_col=len(line) + 1,
                            signature=line.strip()[:240],
                            modifiers=[f"h{len(match.group(1))}"],
                        )
                    )
        else:
            for idx, line in enumerate(lines, start=1):
                match = _GENERIC_DECL_RE.match(line)
                if match:
                    kw, ident = match.group(1), match.group(2)
                    kind_map = {
                        "fn": "function",
                        "func": "function",
                        "function": "function",
                        "def": "function",
                        "class": "class",
                        "struct": "struct",
                        "interface": "interface",
                        "enum": "enum",
                        "trait": "interface",
                        "module": "module",
                    }
                    symbols.append(
                        ParsedSymbol(
                            name=ident,
                            kind=kind_map.get(kw, "declaration"),
                            qualified_name=ident,
                            start_line=idx,
                            end_line=idx,
                            start_col=1,
                            end_col=len(line) + 1,
                            signature=line.strip()[:240],
                        )
                    )

        if not symbols:
            file_name = PurePosixPath(file_path).name or file_path
            symbols.append(
                ParsedSymbol(
                    name=file_name,
                    kind="module",
                    qualified_name=file_name,
                    start_line=1,
                    end_line=max(1, len(lines)),
                    start_col=1,
                    end_col=1,
                    signature=lines[0].strip()[:240] if lines else "",
                )
            )

        return validate_parse_result(
            ParseResult(
                document_id=document_id,
                file_path=file_path,
                language=language,
                document_type=document_type,
                symbols=symbols,
                imports=[],
                source_metadata=meta,
                parser_name=self.name,
                parser_version=self.version,
                status="fallback",
                errors=[],
            )
        )
