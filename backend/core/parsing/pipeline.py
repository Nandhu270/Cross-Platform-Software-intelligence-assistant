"""Universal parsing orchestration independent of Django request handling."""

from core.parsing.adapters.cpp_adapter import CppTreeSitterParser
from core.parsing.adapters.java_adapter import JavaTreeSitterParser
from core.parsing.adapters.javascript_adapter import JavaScriptTreeSitterParser
from core.parsing.adapters.python_adapter import PythonTreeSitterParser
from core.parsing.detectors import inspect_file_for_parsing
from core.parsing.document_parsers import (
    CommitRecordParser,
    HtmlDocumentParser,
    JiraIssueParser,
    JsonYamlDocumentParser,
    MarkdownDocumentParser,
    OpenApiDocumentParser,
    PdfDocumentParser,
    PullRequestParser,
)
from core.parsing.fallback_parser import GenericFallbackParser
from core.parsing.models import ParseErrorRecord, ParseResult, validate_parse_result
from core.parsing.registry import ParserRegistry


def build_default_parser_registry() -> ParserRegistry:
    """Instantiate the default extensible parser registry across code, docs, API specs, and records."""
    fallback = GenericFallbackParser()
    registry = ParserRegistry(fallback_parser=fallback)
    registry.register_code_parser(PythonTreeSitterParser())
    registry.register_code_parser(JavaScriptTreeSitterParser())
    registry.register_code_parser(JavaTreeSitterParser())
    registry.register_code_parser(CppTreeSitterParser())
    registry.register_document_parser(MarkdownDocumentParser())
    registry.register_document_parser(HtmlDocumentParser())
    registry.register_document_parser(PdfDocumentParser())
    registry.register_document_parser(OpenApiDocumentParser())
    registry.register_document_parser(JsonYamlDocumentParser())
    registry.register_document_parser(JiraIssueParser())
    registry.register_document_parser(PullRequestParser())
    registry.register_document_parser(CommitRecordParser())
    return registry


def parse_source_content(
    *,
    document_id: str,
    file_path: str,
    raw_bytes: bytes,
    max_file_size_bytes: int = 512 * 1024,
    source_metadata: dict | None = None,
    registry: ParserRegistry | None = None,
) -> ParseResult:
    """Detect file type/language, resolve parser, execute parse, and validate output."""
    active_registry = registry or build_default_parser_registry()
    detection, text = inspect_file_for_parsing(
        file_path=file_path,
        raw_bytes=raw_bytes,
        max_file_size_bytes=max_file_size_bytes,
    )

    meta = dict(source_metadata or {})
    meta.update(
        {
            "extension": detection.extension,
            "byte_size": detection.byte_size,
            "line_count": detection.line_count,
        }
    )

    if detection.exceeds_max_size:
        return validate_parse_result(
            ParseResult(
                document_id=document_id,
                file_path=file_path,
                language=detection.language,
                document_type=detection.document_type,
                symbols=[],
                imports=[],
                source_metadata=meta,
                parser_name="size_guard",
                parser_version="1.0.0",
                status="skipped_large",
                errors=[
                    ParseErrorRecord(
                        message=(
                            f"File size ({detection.byte_size} bytes) exceeds "
                            f"max parse limit ({max_file_size_bytes} bytes)."
                        ),
                        severity="warning",
                    )
                ],
            )
        )

    if detection.is_binary:
        return validate_parse_result(
            ParseResult(
                document_id=document_id,
                file_path=file_path,
                language=detection.language,
                document_type=detection.document_type,
                symbols=[],
                imports=[],
                source_metadata=meta,
                parser_name="binary_guard",
                parser_version="1.0.0",
                status="failed",
                errors=[
                    ParseErrorRecord(
                        message="Binary file content cannot be parsed as text.",
                        severity="error",
                    )
                ],
            )
        )

    parser = active_registry.resolve(
        language=detection.language,
        document_type=detection.document_type,
        file_path=file_path,
    )

    try:
        if detection.language == "pdf" and hasattr(parser, "parse_bytes"):
            result = parser.parse_bytes(
                document_id=document_id,
                file_path=file_path,
                raw_bytes=raw_bytes,
                language=detection.language,
                document_type=detection.document_type,
                source_metadata=meta,
            )
        else:
            result = parser.parse(
                document_id=document_id,
                file_path=file_path,
                content=text,
                language=detection.language,
                document_type=detection.document_type,
                source_metadata=meta,
            )
        return validate_parse_result(result)
    except Exception as exc:
        # Never silently discard failed files; attempt generic fallback and record error.
        fallback_parser = active_registry.resolve(
            language="__fallback__",
            document_type="unknown",
            file_path=file_path,
        )
        fallback_result = fallback_parser.parse(
            document_id=document_id,
            file_path=file_path,
            content=text,
            language=detection.language,
            document_type=detection.document_type,
            source_metadata=meta,
        )
        fallback_result.status = "failed"
        fallback_result.errors.append(
            ParseErrorRecord(
                message=f"Primary parser '{parser.name}' failed: {exc}",
                severity="error",
            )
        )
        return validate_parse_result(fallback_result)
