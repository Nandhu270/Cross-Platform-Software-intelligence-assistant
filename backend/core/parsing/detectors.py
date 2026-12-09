"""File type classification and language detection for universal parsing."""

import json
import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from core.ingestion.filters import (
    detect_language,
    is_binary_content,
    is_supported_pdf_bytes,
)

CODE_LANGUAGES = frozenset(
    {
        "python",
        "java",
        "javascript",
        "typescript",
        "cpp",
        "c_cpp_header",
        "c",
        "go",
        "php",
        "csharp",
        "rust",
        "ruby",
        "kotlin",
        "swift",
        "scala",
        "r",
        "sql",
        "shell",
        "powershell",
        "css",
        "scss",
        "less",
        "graphql",
        "protobuf",
        "groovy",
    }
)

DOCUMENTATION_LANGUAGES = frozenset({"markdown", "restructuredtext", "pdf", "html"})
CONFIG_LANGUAGES = frozenset(
    {"json", "yaml", "toml", "xml", "ini", "dotenv", "dockerfile", "makefile", "cmake", "procfile", "terraform"}
)

_CPP_HEADER_HINT_RE = re.compile(
    r"\b(class\s+\w+|namespace\s+\w+|template\s*<|#include\s*<(?:iostream|vector|string|memory|map)>)\b"
)


@dataclass(frozen=True)
class FileDetection:
    """Detected file classification, language, size, and emptiness metadata."""

    file_path: str
    extension: str
    language: str
    document_type: str
    byte_size: int
    line_count: int
    is_empty: bool
    is_binary: bool
    exceeds_max_size: bool


def detect_language_from_content(file_path: str, content: str) -> str:
    """Refine language detection using file path, shebangs, and header markers."""
    detected = detect_language(file_path)

    if detected == "c_cpp_header":
        return "cpp" if _CPP_HEADER_HINT_RE.search(content[:4096]) else "c"

    if detected != "unknown":
        return detected

    first_line = content.splitlines()[0].strip() if content else ""
    if first_line.startswith("#!"):
        lowered = first_line.lower()
        if "python" in lowered:
            return "python"
        if "node" in lowered or "deno" in lowered:
            return "javascript"
        if "bash" in lowered or "/sh" in lowered or "zsh" in lowered:
            return "shell"
        if "ruby" in lowered:
            return "ruby"

    return "unknown"


def _looks_like_openapi(file_path: str, language: str, content: str) -> bool:
    name_lower = PurePosixPath(file_path).name.lower()
    if language == "json":
        try:
            parsed = json.loads(content)
            return isinstance(parsed, dict) and (
                "openapi" in parsed or "swagger" in parsed
            )
        except Exception:
            return False
    if language == "yaml":
        try:
            import yaml

            parsed_yaml = yaml.safe_load(content)
            if isinstance(parsed_yaml, dict) and (
                "openapi" in parsed_yaml or "swagger" in parsed_yaml
            ):
                return True
        except Exception:
            pass
        head = content[:2048]
        if re.search(r"(?m)^(openapi|swagger)\s*:", head):
            return True
        if "openapi" in name_lower or "swagger" in name_lower:
            return "paths:" in head
    return False


def detect_document_type(file_path: str, language: str, content: str) -> str:
    """Classify a file into code, documentation, api_spec, config, text, or unknown."""
    if _looks_like_openapi(file_path, language, content):
        return "api_spec"
    if language in CODE_LANGUAGES:
        return "code"
    if language in DOCUMENTATION_LANGUAGES or PurePosixPath(file_path).suffix.lower() == ".pdf":
        return "documentation"
    if language in CONFIG_LANGUAGES:
        return "config"
    if language == "text":
        return "text"
    return "unknown"


def inspect_file_for_parsing(
    *,
    file_path: str,
    raw_bytes: bytes,
    max_file_size_bytes: int,
) -> tuple[FileDetection, str]:
    """Inspect raw bytes, check size/binary constraints, and return decoded text."""
    pure = PurePosixPath(file_path)
    extension = pure.suffix.lower()
    byte_size = len(raw_bytes)
    exceeds_max = byte_size > max_file_size_bytes

    if exceeds_max:
        language = detect_language(file_path)
        doc_type = (
            "code"
            if language in CODE_LANGUAGES
            else ("documentation" if language in DOCUMENTATION_LANGUAGES else "unknown")
        )
        return (
            FileDetection(
                file_path=file_path,
                extension=extension,
                language=language,
                document_type=doc_type,
                byte_size=byte_size,
                line_count=0,
                is_empty=False,
                is_binary=False,
                exceeds_max_size=True,
            ),
            "",
        )

    if is_supported_pdf_bytes(file_path, raw_bytes):
        return (
            FileDetection(
                file_path=file_path,
                extension=extension,
                language="pdf",
                document_type="documentation",
                byte_size=byte_size,
                line_count=0,
                is_empty=byte_size == 0,
                is_binary=False,
                exceeds_max_size=False,
            ),
            "",
        )

    binary = is_binary_content(raw_bytes)
    if binary:
        language = detect_language(file_path)
        return (
            FileDetection(
                file_path=file_path,
                extension=extension,
                language=language,
                document_type="documentation" if extension == ".pdf" else "unknown",
                byte_size=byte_size,
                line_count=0,
                is_empty=False,
                is_binary=True,
                exceeds_max_size=False,
            ),
            "",
        )

    text = raw_bytes.decode("utf-8", errors="replace")
    is_empty = text.strip() == ""
    line_count = len(text.splitlines()) if text else 0
    language = detect_language_from_file(file_path=file_path, content=text)
    doc_type = detect_document_type(file_path, language, text)

    return (
        FileDetection(
            file_path=file_path,
            extension=extension,
            language=language,
            document_type=doc_type,
            byte_size=byte_size,
            line_count=line_count,
            is_empty=is_empty,
            is_binary=False,
            exceeds_max_size=False,
        ),
        text,
    )


def detect_language_from_file(*, file_path: str, content: str) -> str:
    """Public helper returning normalized language identifier for a file."""
    return detect_language_from_content(file_path, content)
