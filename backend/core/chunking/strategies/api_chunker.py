"""API-aware chunking strategy for OpenAPI / Swagger specifications."""

import json

from core.chunking.config import ChunkingConfig
from core.chunking.interfaces import BaseChunkingStrategy
from core.chunking.models import CanonicalChunk, CanonicalDocument
from core.chunking.strategies.base_helpers import build_canonical_chunk
from core.chunking.strategies.splitting import split_single_block_by_token_window
from core.chunking.tokenizer import TokenCounter


class OpenApiChunker(BaseChunkingStrategy):
    """Chunk OpenAPI operations and shared component schemas with resolved references."""

    name = "openapi_aware_chunker"
    supported_document_types = ("api_spec",)

    def supports(self, document: CanonicalDocument) -> bool:
        if document.document_type != "api_spec":
            return False
        pr = document.parse_result
        if pr is None or pr.status not in {"parsed", "partial"}:
            return False
        meta = pr.source_metadata or {}
        return bool(meta.get("operations") or meta.get("shared_schemas"))

    def chunk(
        self,
        document: CanonicalDocument,
        *,
        config: ChunkingConfig,
        token_counter: TokenCounter,
    ) -> list[CanonicalChunk]:
        meta = document.parse_result.source_metadata if document.parse_result else document.source_metadata
        operations = meta.get("operations") or []
        shared_schemas = meta.get("shared_schemas") or []
        api_title = str(meta.get("title") or document.file_path)
        api_version = str(meta.get("api_version") or "")
        chunks: list[CanonicalChunk] = []

        for idx, op in enumerate(operations, start=1):
            api_path = str(op.get("api_path") or "")
            http_method = str(op.get("http_method") or "GET").upper()
            operation_id = str(op.get("operation_id") or f"{http_method} {api_path}")
            start_line = int(op.get("start_line") or 1)
            end_line = int(op.get("end_line") or start_line)

            lines = [
                f"API Spec: {api_title}" + (f" (v{api_version})" if api_version else ""),
                f"Endpoint: {http_method} {api_path}",
                f"Operation ID: {operation_id}",
            ]
            if op.get("summary"):
                lines.append(f"Summary: {op['summary']}")
            if op.get("description"):
                lines.append(f"Description: {op['description']}")
            if op.get("tags"):
                lines.append(f"Tags: {', '.join(op['tags'])}")
            if op.get("security"):
                lines.append(f"Security / Permissions: {json.dumps(op['security'], default=str)}")
            if op.get("parameters"):
                lines.append(f"Parameters: {json.dumps(op['parameters'], indent=2, default=str)}")
            if op.get("request_schema"):
                lines.append(f"Request Schema: {json.dumps(op['request_schema'], indent=2, default=str)}")
            if op.get("response_schemas"):
                lines.append(f"Response Schemas: {json.dumps(op['response_schemas'], indent=2, default=str)}")
            if op.get("referenced_schemas"):
                lines.append(f"Referenced Schemas: {', '.join(op['referenced_schemas'])}")

            full_text = "\n".join(lines)
            op_meta = {
                "chunk_role": "api_operation",
                "source_type": "openapi",
                "headings": [api_title, f"{http_method} {api_path}"],
                "api_path": api_path,
                "http_method": http_method,
                "operation_id": operation_id,
                "tags": op.get("tags") or [],
                "request_schema": op.get("request_schema") or {},
                "response_schemas": op.get("response_schemas") or {},
                "referenced_schemas": op.get("referenced_schemas") or [],
                "security": op.get("security") or [],
                "servers": op.get("servers") or [],
                "api_version": api_version,
                "symbol_name": operation_id,
                "qualified_name": f"{http_method} {api_path}",
            }

            if token_counter.count_tokens(full_text) <= config.max_tokens:
                chunks.append(
                    build_canonical_chunk(
                        document=document,
                        config=config,
                        token_counter=token_counter,
                        content=full_text,
                        symbol_key=f"openapi:op:{idx}:{http_method}:{api_path}",
                        start_line=start_line,
                        end_line=end_line,
                        chunker_name=self.name,
                        metadata=op_meta,
                    )
                )
            else:
                windows = split_single_block_by_token_window(
                    lines=full_text.splitlines(),
                    start_line=start_line,
                    config=config,
                    token_counter=token_counter,
                )
                for p_idx, (w_start, w_end, w_text) in enumerate(windows, start=1):
                    part_meta = dict(op_meta)
                    part_meta["part_index"] = p_idx
                    part_meta["total_parts"] = len(windows)
                    chunks.append(
                        build_canonical_chunk(
                            document=document,
                            config=config,
                            token_counter=token_counter,
                            content=f"{http_method} {api_path}\n{w_text}",
                            symbol_key=f"openapi:op:{idx}:{http_method}:{api_path}:part:{p_idx}",
                            start_line=w_start,
                            end_line=w_end,
                            chunker_name=self.name,
                            metadata=part_meta,
                        )
                    )

        for idx, sch in enumerate(shared_schemas, start=1):
            schema_name = str(sch.get("schema_name") or f"Schema{idx}")
            definition = sch.get("definition") or {}
            ref_by = sch.get("referenced_by_operations") or []
            start_line = int(sch.get("start_line") or 1)
            end_line = int(sch.get("end_line") or start_line)

            body = "\n".join(
                [
                    f"API Spec: {api_title}",
                    f"Shared Schema: {schema_name}",
                    f"Referenced By Operations: {', '.join(ref_by) if ref_by else 'None'}",
                    f"Definition: {json.dumps(definition, indent=2, default=str)}",
                ]
            )
            schema_meta = {
                "chunk_role": "api_schema",
                "source_type": "openapi",
                "headings": [api_title, "Schemas", schema_name],
                "schema_name": schema_name,
                "referenced_by_operations": ref_by,
                "api_version": api_version,
                "symbol_name": schema_name,
                "qualified_name": f"components.schemas.{schema_name}",
            }
            if token_counter.count_tokens(body) <= config.max_tokens:
                chunks.append(
                    build_canonical_chunk(
                        document=document,
                        config=config,
                        token_counter=token_counter,
                        content=body,
                        symbol_key=f"openapi:schema:{idx}:{schema_name}",
                        start_line=start_line,
                        end_line=end_line,
                        chunker_name=self.name,
                        metadata=schema_meta,
                    )
                )
            else:
                windows = split_single_block_by_token_window(
                    lines=body.splitlines(),
                    start_line=start_line,
                    config=config,
                    token_counter=token_counter,
                )
                for p_idx, (w_start, w_end, w_text) in enumerate(windows, start=1):
                    chunks.append(
                        build_canonical_chunk(
                            document=document,
                            config=config,
                            token_counter=token_counter,
                            content=f"Shared Schema: {schema_name}\n{w_text}",
                            symbol_key=f"openapi:schema:{idx}:{schema_name}:part:{p_idx}",
                            start_line=w_start,
                            end_line=w_end,
                            chunker_name=self.name,
                            metadata={**schema_meta, "part_index": p_idx, "total_parts": len(windows)},
                        )
                    )

        return chunks
