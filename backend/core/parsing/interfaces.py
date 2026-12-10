"""Abstract parser interfaces separating code parsers, document parsers, and fallbacks."""

from abc import ABC, abstractmethod

from core.parsing.models import ParseResult


class BaseParser(ABC):
    """Common contract for all source code, document, and fallback parsers."""

    name: str = "base_parser"
    version: str = "1.0.0"
    supported_languages: tuple[str, ...] = ()
    supported_document_types: tuple[str, ...] = ()

    def can_parse(self, *, language: str, document_type: str, file_path: str) -> bool:
        """Return True if this parser handles the detected language or document type."""
        if self.supported_document_types and document_type not in self.supported_document_types:
            return False
        if not self.supported_languages:
            return True
        return language in self.supported_languages

    @abstractmethod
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
        """Parse source text into the canonical ParseResult structure."""


class BaseDocumentParser(BaseParser, ABC):
    """Dedicated interface for non-code parsers (Markdown, HTML, PDF, OpenAPI, records)."""

    supported_document_types: tuple[str, ...] = (
        "documentation",
        "api_spec",
        "config",
        "jira_issue",
        "github_issue",
        "pull_request",
        "commit",
    )
