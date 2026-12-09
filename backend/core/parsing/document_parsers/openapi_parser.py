"""OpenAPI / Swagger 2.x and 3.x parser extracting operations, $ref schemas, and security."""

import json
import re

import yaml

from core.parsing.interfaces import BaseDocumentParser
from core.parsing.models import ParseErrorRecord, ParsedImport, ParsedSymbol, ParseResult

_HTTP_METHODS = ("get", "post", "put", "patch", "delete", "options", "head", "trace")


def _resolve_pointer(root: dict, ref: str, visited: set[str] | None = None, depth: int = 0):
    """Resolve a local JSON pointer (#/components/schemas/Foo) safely with cycle guard."""
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return {"$ref": ref}
    seen = set(visited or set())
    if ref in seen or depth > 6:
        return {"$ref": ref, "_circular": True}
    seen.add(ref)

    node: object = root
    for part in ref[2:].split("/"):
        unescaped = part.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and unescaped in node:
            node = node[unescaped]
        else:
            return {"$ref": ref, "_unresolved": True}

    return _resolve_schema_tree(root, node, seen, depth + 1)


def _resolve_schema_tree(root: dict, obj, visited: set[str] | None = None, depth: int = 0):
    if depth > 8:
        return obj
    if isinstance(obj, dict):
        if "$ref" in obj and isinstance(obj["$ref"], str):
            resolved = _resolve_pointer(root, obj["$ref"], visited, depth)
            if isinstance(resolved, dict):
                merged = dict(resolved)
                for k, v in obj.items():
                    if k != "$ref":
                        merged[k] = _resolve_schema_tree(root, v, visited, depth + 1)
                merged.setdefault("_ref", obj["$ref"])
                return merged
            return resolved
        return {
            k: _resolve_schema_tree(root, v, visited, depth + 1)
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_resolve_schema_tree(root, item, visited, depth + 1) for item in obj]
    return obj


def _collect_refs(obj, found: list[str] | None = None) -> list[str]:
    out = found if found is not None else []
    if isinstance(obj, dict):
        ref = obj.get("$ref")
        if isinstance(ref, str):
            out.append(ref)
        for v in obj.values():
            _collect_refs(v, out)
    elif isinstance(obj, list):
        for item in obj:
            _collect_refs(item, out)
    return out


def _find_key_line(lines: list[str], key: str, start_from: int = 1) -> int:
    escaped = re.escape(key)
    pattern = re.compile(rf"""^\s*["']?{escaped}["']?\s*:""")
    for idx in range(max(0, start_from - 1), len(lines)):
        if pattern.match(lines[idx]):
            return idx + 1
    return max(1, start_from)


class OpenApiDocumentParser(BaseDocumentParser):
    """Parse JSON and YAML OpenAPI / Swagger specifications."""

    name = "openapi_document_parser"
    version = "1.0.0"
    supported_languages = ("json", "yaml")
    supported_document_types = ("api_spec",)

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
            spec = (
                json.loads(content)
                if language == "json"
                else yaml.safe_load(content)
            )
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
                        message=f"Failed to parse OpenAPI {language}: {exc}",
                        severity="error",
                    )
                ],
            )

        if not isinstance(spec, dict):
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
                        message="OpenAPI specification root must be a JSON/YAML object.",
                        severity="error",
                    )
                ],
            )

        lines = content.splitlines()
        total_lines = max(1, len(lines))
        info = spec.get("info") if isinstance(spec.get("info"), dict) else {}
        servers = [
            s.get("url")
            for s in (spec.get("servers") or [])
            if isinstance(s, dict) and s.get("url")
        ]
        global_security = spec.get("security") or []

        schemas_dict = {}
        if isinstance(spec.get("components"), dict) and isinstance(
            spec["components"].get("schemas"), dict
        ):
            schemas_dict = spec["components"]["schemas"]
        elif isinstance(spec.get("definitions"), dict):
            schemas_dict = spec["definitions"]

        operations: list[dict] = []
        symbols: list[ParsedSymbol] = []
        imports: list[ParsedImport] = []
        schema_usage: dict[str, list[str]] = {name: [] for name in schemas_dict}

        paths = spec.get("paths") if isinstance(spec.get("paths"), dict) else {}
        for api_path, path_item in paths.items():
            if not isinstance(path_item, dict):
                continue
            path_line = _find_key_line(lines, str(api_path))
            shared_params = path_item.get("parameters") if isinstance(path_item.get("parameters"), list) else []

            for method in _HTTP_METHODS:
                op = path_item.get(method)
                if not isinstance(op, dict):
                    continue
                op_line = _find_key_line(lines, method, start_from=path_line)
                op_label = f"{method.upper()} {api_path}"
                operation_id = str(op.get("operationId") or op_label)
                summary = str(op.get("summary") or "")
                description = str(op.get("description") or "")
                tags = [str(t) for t in (op.get("tags") or [])]

                raw_req_body = op.get("requestBody")
                raw_responses = op.get("responses") if isinstance(op.get("responses"), dict) else {}
                raw_params = shared_params + (
                    op.get("parameters") if isinstance(op.get("parameters"), list) else []
                )

                referenced_refs = list(
                    dict.fromkeys(
                        _collect_refs(raw_req_body)
                        + _collect_refs(raw_responses)
                        + _collect_refs(raw_params)
                    )
                )
                referenced_schema_names: list[str] = []
                for ref in referenced_refs:
                    imports.append(ParsedImport(module=ref, kind="schema_ref", start_line=op_line, end_line=op_line))
                    schema_name = ref.rsplit("/", 1)[-1]
                    referenced_schema_names.append(schema_name)
                    if schema_name in schema_usage and op_label not in schema_usage[schema_name]:
                        schema_usage[schema_name].append(op_label)

                resolved_request_schema = (
                    _resolve_schema_tree(spec, raw_req_body) if raw_req_body else {}
                )
                resolved_response_schemas = {
                    str(code): _resolve_schema_tree(spec, resp_obj)
                    for code, resp_obj in raw_responses.items()
                }
                resolved_params = _resolve_schema_tree(spec, raw_params)
                op_security = op.get("security") if "security" in op else global_security

                symbols.append(
                    ParsedSymbol(
                        name=operation_id,
                        kind="api_operation",
                        qualified_name=op_label,
                        start_line=op_line,
                        end_line=min(total_lines, op_line + 12),
                        signature=op_label,
                    )
                )
                operations.append(
                    {
                        "api_path": str(api_path),
                        "http_method": method.upper(),
                        "operation_id": operation_id,
                        "summary": summary,
                        "description": description,
                        "tags": tags,
                        "parameters": resolved_params,
                        "request_schema": resolved_request_schema,
                        "response_schemas": resolved_response_schemas,
                        "referenced_schemas": list(dict.fromkeys(referenced_schema_names)),
                        "security": op_security,
                        "servers": servers,
                        "start_line": op_line,
                        "end_line": min(total_lines, op_line + 12),
                    }
                )

        shared_schemas: list[dict] = []
        for schema_name, schema_def in schemas_dict.items():
            schema_line = _find_key_line(lines, str(schema_name))
            resolved_def = _resolve_schema_tree(spec, schema_def)
            symbols.append(
                ParsedSymbol(
                    name=str(schema_name),
                    kind="api_schema",
                    qualified_name=f"components.schemas.{schema_name}",
                    start_line=schema_line,
                    end_line=min(total_lines, schema_line + 8),
                )
            )
            shared_schemas.append(
                {
                    "schema_name": str(schema_name),
                    "definition": resolved_def,
                    "referenced_by_operations": schema_usage.get(str(schema_name), []),
                    "start_line": schema_line,
                    "end_line": min(total_lines, schema_line + 8),
                }
            )

        meta["title"] = str(info.get("title") or file_path)
        meta["api_version"] = str(info.get("version") or "")
        meta["openapi_version"] = str(spec.get("openapi") or spec.get("swagger") or "")
        meta["servers"] = servers
        if servers and not meta.get("source_url"):
            meta["source_url"] = servers[0]
        meta["security"] = global_security
        meta["operations"] = operations
        meta["shared_schemas"] = shared_schemas
        meta["headings"] = [meta["title"]]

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
