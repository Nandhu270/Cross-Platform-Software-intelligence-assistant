"""Canonical parse result models and validation utilities."""

from dataclasses import asdict, dataclass, field

VALID_PARSE_STATUSES = frozenset(
    {"parsed", "partial", "fallback", "empty", "skipped_large", "failed"}
)

VALID_DOCUMENT_TYPES = frozenset(
    {
        "code",
        "documentation",
        "api_spec",
        "config",
        "jira_issue",
        "github_issue",
        "pull_request",
        "commit",
        "text",
        "unknown",
    }
)


class ParseValidationError(ValueError):
    """Raised when a ParseResult fails structural contract validation."""


@dataclass(frozen=True)
class ParsedSymbol:
    """Extracted structural symbol (class, function, method, interface, struct, export, etc.)."""

    name: str
    kind: str
    qualified_name: str
    start_line: int
    end_line: int
    start_col: int = 1
    end_col: int = 1
    parent: str | None = None
    signature: str = ""
    modifiers: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ParsedImport:
    """Extracted import, include, require, or package/module dependency."""

    module: str
    names: list[str] = field(default_factory=list)
    kind: str = "import"
    start_line: int = 1
    end_line: int = 1


@dataclass(frozen=True)
class ParseErrorRecord:
    """Syntax error or parser warning recorded during parsing."""

    message: str
    line: int | None = None
    column: int | None = None
    severity: str = "error"


@dataclass
class ParseResult:
    """Canonical parse output shared across all code and document parsers."""

    document_id: str
    file_path: str
    language: str
    document_type: str
    symbols: list[ParsedSymbol] = field(default_factory=list)
    imports: list[ParsedImport] = field(default_factory=list)
    source_metadata: dict = field(default_factory=dict)
    parser_name: str = ""
    parser_version: str = "1.0.0"
    status: str = "parsed"
    errors: list[ParseErrorRecord] = field(default_factory=list)

    def to_dict(self) -> dict:
        """Serialize parse result to the canonical JSON-compatible dictionary."""
        return {
            "document_id": self.document_id,
            "file_path": self.file_path,
            "language": self.language,
            "document_type": self.document_type,
            "symbols": [asdict(sym) for sym in self.symbols],
            "imports": [asdict(imp) for imp in self.imports],
            "source_metadata": dict(self.source_metadata),
            "parser_name": self.parser_name,
            "parser_version": self.parser_version,
            "status": self.status,
            "errors": [asdict(err) for err in self.errors],
        }


def validate_parse_result(result: ParseResult) -> ParseResult:
    """Validate required fields, line number invariants, and status enums."""
    if not isinstance(result, ParseResult):
        raise ParseValidationError("Result must be a ParseResult instance.")
    if not result.document_id or not str(result.document_id).strip():
        raise ParseValidationError("document_id is required.")
    if not result.file_path or not str(result.file_path).strip():
        raise ParseValidationError("file_path is required.")
    if not result.language or not str(result.language).strip():
        raise ParseValidationError("language is required.")
    if result.document_type not in VALID_DOCUMENT_TYPES:
        raise ParseValidationError(f"Unsupported document_type: '{result.document_type}'.")
    if not result.parser_name or not result.parser_version:
        raise ParseValidationError("parser_name and parser_version are required.")
    if result.status not in VALID_PARSE_STATUSES:
        raise ParseValidationError(f"Invalid parse status: '{result.status}'.")

    for sym in result.symbols:
        if not sym.name:
            raise ParseValidationError("ParsedSymbol.name must be non-empty.")
        if sym.start_line < 1 or sym.end_line < sym.start_line:
            raise ParseValidationError(
                f"Invalid symbol line range [{sym.start_line}, {sym.end_line}] for '{sym.name}'."
            )

    for imp in result.imports:
        if not imp.module:
            raise ParseValidationError("ParsedImport.module must be non-empty.")
        if imp.start_line < 1 or imp.end_line < imp.start_line:
            raise ParseValidationError(
                f"Invalid import line range [{imp.start_line}, {imp.end_line}] for '{imp.module}'."
            )

    return result
