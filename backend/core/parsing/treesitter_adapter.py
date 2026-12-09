"""Shared Tree-sitter adapter providing syntax-tree parsing and error extraction."""

from abc import abstractmethod

import tree_sitter

from core.parsing.interfaces import BaseParser
from core.parsing.models import (
    ParseErrorRecord,
    ParseResult,
    ParsedImport,
    ParsedSymbol,
    validate_parse_result,
)


class BaseTreeSitterParser(BaseParser):
    """Base adapter wrapping tree_sitter.Parser for language-specific extractors."""

    supported_document_types = ("code",)

    def __init__(self, language_ptr, *, parser_name: str, parser_version: str = "1.0.0"):
        self.name = parser_name
        self.version = parser_version
        self._ts_language = tree_sitter.Language(language_ptr)
        self._parser = tree_sitter.Parser(self._ts_language)

    @staticmethod
    def node_text(node: tree_sitter.Node, source_bytes: bytes) -> str:
        """Decode exact source slice for a Tree-sitter node."""
        return source_bytes[node.start_byte : node.end_byte].decode(
            "utf-8", errors="replace"
        )

    @staticmethod
    def line_span(node: tree_sitter.Node) -> tuple[int, int, int, int]:
        """Return 1-indexed (start_line, end_line, start_col, end_col)."""
        return (
            node.start_point.row + 1,
            max(node.start_point.row + 1, node.end_point.row + 1),
            node.start_point.column + 1,
            node.end_point.column + 1,
        )

    @staticmethod
    def first_line_signature(node: tree_sitter.Node, source_bytes: bytes) -> str:
        """Extract concise single-line header/signature without body text."""
        raw = BaseTreeSitterParser.node_text(node, source_bytes)
        first = raw.splitlines()[0].strip() if raw else ""
        return first[:240]

    @staticmethod
    def collect_syntax_errors(
        root_node: tree_sitter.Node, max_errors: int = 25
    ) -> list[ParseErrorRecord]:
        """Traverse CST for ERROR or MISSING nodes without assuming full semantics."""
        errors: list[ParseErrorRecord] = []
        if not root_node.has_error:
            return errors

        stack = [root_node]
        while stack and len(errors) < max_errors:
            node = stack.pop()
            if node.type == "ERROR":
                errors.append(
                    ParseErrorRecord(
                        message=f"Syntax error near '{node.type}'",
                        line=node.start_point.row + 1,
                        column=node.start_point.column + 1,
                        severity="error",
                    )
                )
                continue
            if node.is_missing:
                errors.append(
                    ParseErrorRecord(
                        message=f"Missing syntax token '{node.type}'",
                        line=node.start_point.row + 1,
                        column=node.start_point.column + 1,
                        severity="error",
                    )
                )
            for child in reversed(node.children):
                if child.has_error or child.is_missing or child.type == "ERROR":
                    stack.append(child)

        return errors

    @abstractmethod
    def extract(
        self,
        root_node: tree_sitter.Node,
        source_bytes: bytes,
    ) -> tuple[list[ParsedSymbol], list[ParsedImport]]:
        """Extract symbols and imports from a Tree-sitter syntax tree."""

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
        meta.setdefault("line_count", len(content.splitlines()) if content else 0)
        meta.setdefault("byte_size", len(content.encode("utf-8")))
        meta["ast_parser"] = "tree-sitter"
        meta["semantic_analysis"] = False

        if not content or not content.strip():
            meta["has_syntax_errors"] = False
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

        source_bytes = content.encode("utf-8")
        tree = self._parser.parse(source_bytes)
        root = tree.root_node

        errors = self.collect_syntax_errors(root)
        symbols, imports = self.extract(root, source_bytes)
        has_errors = bool(errors) or root.has_error
        meta["has_syntax_errors"] = has_errors

        if has_errors and not errors:
            errors.append(
                ParseErrorRecord(
                    message="Syntax tree reported parse errors.",
                    line=1,
                    column=1,
                    severity="error",
                )
            )

        status = "partial" if has_errors else "parsed"
        return validate_parse_result(
            ParseResult(
                document_id=document_id,
                file_path=file_path,
                language=language,
                document_type=document_type,
                symbols=symbols,
                imports=imports,
                source_metadata=meta,
                parser_name=self.name,
                parser_version=self.version,
                status=status,
                errors=errors,
            )
        )
