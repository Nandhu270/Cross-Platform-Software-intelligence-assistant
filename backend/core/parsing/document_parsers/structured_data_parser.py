"""Structured JSON and YAML configuration parser."""

import json
import re

import yaml

from core.parsing.interfaces import BaseDocumentParser
from core.parsing.models import ParseErrorRecord, ParsedSymbol, ParseResult


def _find_key_line(lines: list[str], key: str) -> int:
    escaped = re.escape(key)
    pattern = re.compile(rf"""^\s*["']?{escaped}["']?\s*:""")
    for idx, line in enumerate(lines, start=1):
        if pattern.match(line):
            return idx
    return 1


class JsonYamlDocumentParser(BaseDocumentParser):
    """Parse non-OpenAPI JSON and YAML files preserving top-level keys, line bounds, and tables."""

    name = "json_yaml_document_parser"
    version = "1.0.0"
    supported_languages = ("json", "yaml")
    supported_document_types = ("config",)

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

        try:
            data = json.loads(content) if language == "json" else yaml.safe_load(content)
        except Exception as exc:
            return ParseResult(
                document_id=document_id,
                file_path=file_path,
                language=language,
                document_type=document_type,
                source_metadata=meta,
                parser_name=self.name,
                parser_version=self.version,
                status="partial",
                errors=[
                    ParseErrorRecord(
                        message=f"Malformed {language.upper()} syntax: {exc}",
                        severity="error",
                    )
                ],
            )

        lines = content.splitlines()
        total_lines = max(1, len(lines))
        symbols: list[ParsedSymbol] = []
        sections: list[dict] = []
        tables: list[dict] = []

        if isinstance(data, dict):
            key_lines = [(_find_key_line(lines, str(k)), str(k), v) for k, v in data.items()]
            key_lines.sort(key=lambda item: item[0])

            for idx, (start_line, key, val) in enumerate(key_lines):
                end_line = (
                    max(start_line, key_lines[idx + 1][0] - 1)
                    if idx + 1 < len(key_lines)
                    else total_lines
                )
                serialized = (
                    json.dumps({key: val}, indent=2, default=str)
                    if language == "json"
                    else yaml.safe_dump({key: val}, sort_keys=False).strip()
                )
                symbols.append(
                    ParsedSymbol(
                        name=key,
                        kind="config_section",
                        qualified_name=key,
                        start_line=start_line,
                        end_line=end_line,
                    )
                )
                sections.append(
                    {
                        "key_path": key,
                        "headings": [file_path, key],
                        "start_line": start_line,
                        "end_line": end_line,
                        "content": serialized,
                    }
                )
                if isinstance(val, list) and val and all(isinstance(row, dict) for row in val[:10]):
                    headers = list(dict.fromkeys(k for row in val[:10] for k in row.keys()))
                    rows = [[str(row.get(h, "")) for h in headers] for row in val[:25]]
                    tables.append({"key_path": key, "headers": headers, "rows": rows})
        else:
            serialized = (
                json.dumps(data, indent=2, default=str)
                if language == "json"
                else yaml.safe_dump(data, sort_keys=False).strip()
            )
            symbols.append(
                ParsedSymbol(
                    name="root",
                    kind="config_section",
                    qualified_name="root",
                    start_line=1,
                    end_line=total_lines,
                )
            )
            sections.append(
                {
                    "key_path": "root",
                    "headings": [file_path, "root"],
                    "start_line": 1,
                    "end_line": total_lines,
                    "content": serialized,
                }
            )

        meta["sections"] = sections
        meta["tables"] = tables
        meta["headings"] = [s["key_path"] for s in sections]

        return ParseResult(
            document_id=document_id,
            file_path=file_path,
            language=language,
            document_type=document_type,
            symbols=symbols,
            source_metadata=meta,
            parser_name=self.name,
            parser_version=self.version,
            status="parsed",
        )
