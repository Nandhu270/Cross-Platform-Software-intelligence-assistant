"""Extensible parser registry dispatching code, document, and fallback parsers."""

from core.parsing.interfaces import BaseDocumentParser, BaseParser


class ParserRegistry:
    """Maps detected languages and document types to registered parser adapters."""

    def __init__(self, *, fallback_parser: BaseParser):
        self._code_parsers: list[BaseParser] = []
        self._document_parsers: list[BaseDocumentParser] = []
        self._fallback_parser = fallback_parser

    def register_code_parser(self, parser: BaseParser) -> None:
        """Register a language-specific code parser."""
        self._code_parsers.append(parser)

    def register_document_parser(self, parser: BaseDocumentParser) -> None:
        """Register a specialized document/API specification parser (newest takes precedence)."""
        self._document_parsers.insert(0, parser)

    def list_registered_parsers(self) -> list[dict]:
        """Return metadata about currently registered parsers."""
        entries = [
            {
                "name": p.name,
                "version": p.version,
                "kind": "document",
                "languages": list(p.supported_languages),
                "document_types": list(p.supported_document_types),
            }
            for p in self._document_parsers
        ]
        entries.extend(
            {
                "name": p.name,
                "version": p.version,
                "kind": "code",
                "languages": list(p.supported_languages),
                "document_types": list(p.supported_document_types),
            }
            for p in self._code_parsers
        )
        entries.append(
            {
                "name": self._fallback_parser.name,
                "version": self._fallback_parser.version,
                "kind": "fallback",
                "languages": ["*"],
                "document_types": ["*"],
            }
        )
        return entries

    def resolve(self, *, language: str, document_type: str, file_path: str) -> BaseParser:
        """Resolve the most specific parser for the input, falling back when unsupported."""
        if document_type in {
            "documentation",
            "api_spec",
            "config",
            "jira_issue",
            "github_issue",
            "pull_request",
            "commit",
        }:
            for doc_parser in self._document_parsers:
                if doc_parser.can_parse(
                    language=language, document_type=document_type, file_path=file_path
                ):
                    return doc_parser

        for code_parser in self._code_parsers:
            if code_parser.can_parse(
                language=language, document_type=document_type, file_path=file_path
            ):
                return code_parser

        return self._fallback_parser
