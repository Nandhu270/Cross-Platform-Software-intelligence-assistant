"""Code-aware chunking strategy preserving AST symbol boundaries and hierarchy."""

from core.chunking.config import ChunkingConfig
from core.chunking.interfaces import BaseChunkingStrategy
from core.chunking.models import (
    CanonicalChunk,
    CanonicalDocument,
    compute_content_hash,
    generate_stable_chunk_id,
)
from core.chunking.strategies.splitting import (
    pack_structural_blocks,
    split_lines_into_structural_blocks,
)
from core.chunking.tokenizer import TokenCounter
from core.parsing.models import ParsedSymbol

CONTAINER_KINDS = frozenset({"class", "interface", "struct", "enum", "namespace"})
CALLABLE_KINDS = frozenset({"function", "method"})
DECLARATION_KINDS = frozenset({"declaration", "export", "module"})


class CodeAwareChunker(BaseChunkingStrategy):
    """Chunks parsed code files by classes, methods, functions, and grouped declarations."""

    name = "code_aware_chunker"
    supported_document_types = ("code",)

    def supports(self, document: CanonicalDocument) -> bool:
        if document.document_type != "code":
            return False
        pr = document.parse_result
        if pr is None or pr.status not in {"parsed", "partial"}:
            return False
        return bool(pr.symbols or pr.imports)

    def _build_chunk(
        self,
        *,
        document: CanonicalDocument,
        config: ChunkingConfig,
        token_counter: TokenCounter,
        content: str,
        symbol_key: str,
        start_line: int,
        end_line: int,
        parent_chunk_id: str | None,
        metadata: dict,
    ) -> CanonicalChunk:
        content_hash = compute_content_hash(content)
        chunk_id = generate_stable_chunk_id(
            document_id=document.document_id,
            symbol_key=symbol_key,
            start_line=start_line,
            end_line=end_line,
            content_hash=content_hash,
            chunk_version=config.chunk_version,
        )
        source_location = {
            "file_path": document.file_path,
            "start_line": start_line,
            "end_line": end_line,
            "source_commit_sha": document.source_commit_sha,
        }
        enriched_meta = {
            "file_path": document.file_path,
            "language": document.language,
            "source_commit_sha": document.source_commit_sha,
            "start_line": start_line,
            "end_line": end_line,
            "token_count": token_counter.count_tokens(content),
            "chunker": self.name,
            **metadata,
        }
        return CanonicalChunk(
            chunk_id=chunk_id,
            document_id=document.document_id,
            project_id=document.project_id,
            content=content,
            document_type=document.document_type,
            metadata=enriched_meta,
            parent_chunk_id=parent_chunk_id,
            source_location=source_location,
            content_hash=content_hash,
            chunk_version=config.chunk_version,
        )

    @staticmethod
    def _slice_lines(all_lines: list[str], start_line: int, end_line: int) -> list[str]:
        s_idx = max(0, start_line - 1)
        e_idx = min(len(all_lines), end_line)
        return all_lines[s_idx:e_idx]

    @staticmethod
    def _build_container_context_text(
        container: ParsedSymbol,
        children: list[ParsedSymbol],
        all_lines: list[str],
        imports_list: list[str],
        config: ChunkingConfig,
        token_counter: TokenCounter,
    ) -> tuple[str, list[str]]:
        """Build bounded class/enum header context and return full preamble lines."""
        header_lines: list[str] = []
        if imports_list:
            header_lines.append(f"// Imports: {', '.join(imports_list[:10])}")

        first_child_line = min((c.start_line for c in children), default=container.end_line + 1)
        preamble_end = min(container.end_line, first_child_line - 1)
        preamble = all_lines[max(0, container.start_line - 1) : preamble_end]

        if preamble and "\n".join(preamble).strip():
            # Keep compact declaration header inside parent context; oversized enum/constant
            # preambles are split into child parts by the caller.
            compact_preamble = preamble[:20]
            candidate_lines = [*header_lines, *compact_preamble]
            candidate_text = "\n".join(candidate_lines)
            if (
                token_counter.count_tokens(candidate_text) <= config.max_tokens
                and len(candidate_text) <= config.max_chars
            ):
                header_lines.extend(compact_preamble)
            elif container.signature:
                header_lines.append(container.signature)
        elif container.signature:
            header_lines.append(container.signature)

        if children:
            current_lines = list(header_lines)
            for c in children[:30]:
                if c.kind in DECLARATION_KINDS:
                    raw_decl = (
                        c.signature
                        or " ".join(all_lines[max(0, c.start_line - 1) : c.end_line])
                    )
                    compact_decl = " ".join(raw_decl.split())[:140]
                    line_text = f"  - {compact_decl} (L{c.start_line}-L{c.end_line})"
                else:
                    line_text = f"  - {c.kind} {c.name} (L{c.start_line}-L{c.end_line})"

                candidate = "\n".join([*current_lines, line_text])
                if (
                    token_counter.count_tokens(candidate) <= config.max_tokens
                    and len(candidate) <= config.max_chars
                ):
                    current_lines.append(line_text)
                else:
                    break

            joined_with_members = "\n".join(current_lines).strip()
            if joined_with_members and len(joined_with_members) <= config.max_chars:
                return joined_with_members, preamble

        joined = "\n".join(header_lines).strip()
        if joined and len(joined) <= config.max_chars:
            return joined, preamble
        fallback_sig = (container.signature or container.qualified_name)[: config.max_chars]
        return fallback_sig, preamble

    def chunk(
        self,
        document: CanonicalDocument,
        *,
        config: ChunkingConfig,
        token_counter: TokenCounter,
    ) -> list[CanonicalChunk]:
        all_lines = document.content.splitlines()
        if not all_lines:
            return []

        parse_result = document.parse_result
        symbols = list(parse_result.symbols) if parse_result else []
        imports = [imp.module for imp in (parse_result.imports if parse_result else [])]

        children_by_parent: dict[str, list[ParsedSymbol]] = {}
        for sym in symbols:
            if sym.parent:
                children_by_parent.setdefault(sym.parent, []).append(sym)

        chunks: list[CanonicalChunk] = []
        context_chunk_id_by_qname: dict[str, str] = {}
        small_declarations: list[ParsedSymbol] = []

        # 1. Emit container context chunks for classes/interfaces/structs/namespaces with children.
        for sym in symbols:
            if sym.kind not in CONTAINER_KINDS:
                continue
            child_syms = children_by_parent.get(sym.qualified_name, [])
            parent_cid = (
                context_chunk_id_by_qname.get(sym.parent) if sym.parent else None
            )

            if child_syms:
                ctx_text, preamble_lines = self._build_container_context_text(
                    sym, child_syms, all_lines, imports, config, token_counter
                )
                ctx_chunk = self._build_chunk(
                    document=document,
                    config=config,
                    token_counter=token_counter,
                    content=ctx_text,
                    symbol_key=f"ctx:{sym.qualified_name}",
                    start_line=sym.start_line,
                    end_line=sym.end_line,
                    parent_chunk_id=parent_cid,
                    metadata={
                        "chunk_role": "parent_context",
                        "symbol_name": sym.name,
                        "symbol_kind": sym.kind,
                        "qualified_name": sym.qualified_name,
                        "parent_symbol": sym.parent,
                        "imports": imports,
                        "modifiers": list(sym.modifiers),
                    },
                )
                chunks.append(ctx_chunk)
                context_chunk_id_by_qname[sym.qualified_name] = ctx_chunk.chunk_id

                # If container had a huge preamble (e.g. hundreds of enum constants before methods),
                # chunk the preamble cleanly into bounded body parts under parent_context.
                preamble_text = "\n".join(preamble_lines).strip()
                if preamble_text and (
                    len(preamble_lines) > 20
                    or len(preamble_text) > config.max_chars
                    or token_counter.count_tokens(preamble_text) > config.max_tokens
                ):
                    blocks = split_lines_into_structural_blocks(preamble_lines, sym.start_line)
                    parts = pack_structural_blocks(
                        blocks=blocks, config=config, token_counter=token_counter
                    )
                    for part_idx, (p_start, p_end, p_text) in enumerate(parts, start=1):
                        chunks.append(
                            self._build_chunk(
                                document=document,
                                config=config,
                                token_counter=token_counter,
                                content=p_text,
                                symbol_key=f"ctx_body:{sym.qualified_name}:{part_idx}",
                                start_line=p_start,
                                end_line=p_end,
                                parent_chunk_id=ctx_chunk.chunk_id,
                                metadata={
                                    "chunk_role": "container_body_part",
                                    "symbol_name": sym.name,
                                    "symbol_kind": sym.kind,
                                    "qualified_name": f"{sym.qualified_name} (part {part_idx})",
                                    "parent_symbol": sym.parent,
                                    "imports": imports,
                                    "part_index": part_idx,
                                    "total_parts": len(parts),
                                },
                            )
                        )
            else:
                sym_lines = self._slice_lines(all_lines, sym.start_line, sym.end_line)
                sym_text = "\n".join(sym_lines)
                sym_tokens = token_counter.count_tokens(sym_text)
                if not sym.parent and sym_tokens < config.min_group_tokens and len(sym_text) <= config.max_chars:
                    small_declarations.append(sym)
                elif sym_text.strip() and (
                    sym_tokens > config.max_tokens or len(sym_text) > config.max_chars
                ):
                    header_sig = (sym.signature or sym_lines[0])[: config.max_chars]
                    header_chunk = self._build_chunk(
                        document=document,
                        config=config,
                        token_counter=token_counter,
                        content=header_sig,
                        symbol_key=f"ctx:{sym.qualified_name}",
                        start_line=sym.start_line,
                        end_line=sym.start_line,
                        parent_chunk_id=parent_cid,
                        metadata={
                            "chunk_role": "parent_context",
                            "symbol_name": sym.name,
                            "symbol_kind": sym.kind,
                            "qualified_name": sym.qualified_name,
                            "parent_symbol": sym.parent,
                            "imports": imports,
                            "modifiers": list(sym.modifiers),
                        },
                    )
                    chunks.append(header_chunk)
                    context_chunk_id_by_qname[sym.qualified_name] = header_chunk.chunk_id
                    blocks = split_lines_into_structural_blocks(sym_lines, sym.start_line)
                    parts = pack_structural_blocks(
                        blocks=blocks, config=config, token_counter=token_counter
                    )
                    for part_idx, (p_start, p_end, p_text) in enumerate(parts, start=1):
                        chunks.append(
                            self._build_chunk(
                                document=document,
                                config=config,
                                token_counter=token_counter,
                                content=p_text,
                                symbol_key=f"sym_part:{sym.qualified_name}:{part_idx}",
                                start_line=p_start,
                                end_line=p_end,
                                parent_chunk_id=header_chunk.chunk_id,
                                metadata={
                                    "chunk_role": "symbol_part",
                                    "symbol_name": sym.name,
                                    "symbol_kind": sym.kind,
                                    "qualified_name": sym.qualified_name,
                                    "parent_symbol": sym.parent,
                                    "imports": imports,
                                    "part_index": part_idx,
                                    "total_parts": len(parts),
                                },
                            )
                        )
                elif sym_text.strip():
                    c = self._build_chunk(
                        document=document,
                        config=config,
                        token_counter=token_counter,
                        content=sym_text,
                        symbol_key=f"sym:{sym.qualified_name}",
                        start_line=sym.start_line,
                        end_line=sym.end_line,
                        parent_chunk_id=parent_cid,
                        metadata={
                            "chunk_role": "symbol",
                            "symbol_name": sym.name,
                            "symbol_kind": sym.kind,
                            "qualified_name": sym.qualified_name,
                            "parent_symbol": sym.parent,
                            "imports": imports,
                            "modifiers": list(sym.modifiers),
                        },
                    )
                    chunks.append(c)
                    context_chunk_id_by_qname[sym.qualified_name] = c.chunk_id

        # 2. Emit function & method chunks (linking to parent class or enclosing function).
        for sym in symbols:
            if sym.kind not in CALLABLE_KINDS:
                continue

            sym_lines = self._slice_lines(all_lines, sym.start_line, sym.end_line)
            sym_text = "\n".join(sym_lines)
            if not sym_text.strip():
                continue

            parent_cid = (
                context_chunk_id_by_qname.get(sym.parent) if sym.parent else None
            )
            sym_tokens = token_counter.count_tokens(sym_text)

            if sym_tokens <= config.max_tokens and len(sym_text) <= config.max_chars:
                fn_chunk = self._build_chunk(
                    document=document,
                    config=config,
                    token_counter=token_counter,
                    content=sym_text,
                    symbol_key=f"sym:{sym.qualified_name}",
                    start_line=sym.start_line,
                    end_line=sym.end_line,
                    parent_chunk_id=parent_cid,
                    metadata={
                        "chunk_role": "symbol",
                        "symbol_name": sym.name,
                        "symbol_kind": sym.kind,
                        "qualified_name": sym.qualified_name,
                        "parent_symbol": sym.parent,
                        "imports": imports,
                        "modifiers": list(sym.modifiers),
                    },
                )
                chunks.append(fn_chunk)
                context_chunk_id_by_qname[sym.qualified_name] = fn_chunk.chunk_id
            else:
                # Large function: emit a header/context parent chunk, then structural body parts.
                header_text = sym.signature or sym_lines[0]
                if imports:
                    header_text = f"// Imports: {', '.join(imports[:8])}\n{header_text}"
                header_chunk = self._build_chunk(
                    document=document,
                    config=config,
                    token_counter=token_counter,
                    content=header_text,
                    symbol_key=f"fn_ctx:{sym.qualified_name}",
                    start_line=sym.start_line,
                    end_line=sym.start_line,
                    parent_chunk_id=parent_cid,
                    metadata={
                        "chunk_role": "parent_context",
                        "symbol_name": sym.name,
                        "symbol_kind": sym.kind,
                        "qualified_name": sym.qualified_name,
                        "parent_symbol": sym.parent,
                        "imports": imports,
                        "modifiers": list(sym.modifiers),
                    },
                )
                chunks.append(header_chunk)
                context_chunk_id_by_qname[sym.qualified_name] = header_chunk.chunk_id

                blocks = split_lines_into_structural_blocks(sym_lines, sym.start_line)
                parts = pack_structural_blocks(
                    blocks=blocks, config=config, token_counter=token_counter
                )
                total_parts = len(parts)
                for part_idx, (p_start, p_end, p_text) in enumerate(parts, start=1):
                    part_chunk = self._build_chunk(
                        document=document,
                        config=config,
                        token_counter=token_counter,
                        content=p_text,
                        symbol_key=f"sym_part:{sym.qualified_name}:{part_idx}",
                        start_line=p_start,
                        end_line=p_end,
                        parent_chunk_id=header_chunk.chunk_id,
                        metadata={
                            "chunk_role": "symbol_part",
                            "symbol_name": sym.name,
                            "symbol_kind": sym.kind,
                            "qualified_name": sym.qualified_name,
                            "parent_symbol": sym.parent,
                            "imports": imports,
                            "modifiers": list(sym.modifiers),
                            "part_index": part_idx,
                            "total_parts": total_parts,
                        },
                    )
                    chunks.append(part_chunk)

        # 3. Group adjacent small top-level declarations (and any class fields omitted from parent_context).
        for sym in symbols:
            if sym.kind in DECLARATION_KINDS and not sym.parent:
                small_declarations.append(sym)
            elif sym.kind in DECLARATION_KINDS and sym.parent:
                parent_chunk = next(
                    (c for c in chunks if c.chunk_id == context_chunk_id_by_qname.get(sym.parent)),
                    None,
                )
                line_marker = f"(L{sym.start_line}-L{sym.end_line})"
                if parent_chunk is None or line_marker not in parent_chunk.content:
                    small_declarations.append(sym)

        small_declarations.sort(key=lambda s: (s.start_line, s.end_line))
        if small_declarations:
            chunks.extend(
                self._group_small_declarations(
                    document=document,
                    declarations=small_declarations,
                    all_lines=all_lines,
                    imports=imports,
                    config=config,
                    token_counter=token_counter,
                )
            )

        # 4. If a parsed code file had only imports (no functions/classes/declarations), emit bounded module chunks.
        if not chunks:
            full_text = "\n".join(all_lines)
            if full_text.strip():
                if (
                    token_counter.count_tokens(full_text) <= config.max_tokens
                    and len(full_text) <= config.max_chars
                ):
                    chunks.append(
                        self._build_chunk(
                            document=document,
                            config=config,
                            token_counter=token_counter,
                            content=full_text,
                            symbol_key="module:root",
                            start_line=1,
                            end_line=len(all_lines),
                            parent_chunk_id=None,
                            metadata={
                                "chunk_role": "module",
                                "symbol_name": document.file_path,
                                "symbol_kind": "module",
                                "qualified_name": document.file_path,
                                "parent_symbol": None,
                                "imports": imports,
                            },
                        )
                    )
                else:
                    blocks = split_lines_into_structural_blocks(all_lines, 1)
                    parts = pack_structural_blocks(
                        blocks=blocks, config=config, token_counter=token_counter
                    )
                    for part_idx, (p_start, p_end, p_text) in enumerate(parts, start=1):
                        chunks.append(
                            self._build_chunk(
                                document=document,
                                config=config,
                                token_counter=token_counter,
                                content=p_text,
                                symbol_key=f"module:part:{part_idx}",
                                start_line=p_start,
                                end_line=p_end,
                                parent_chunk_id=None,
                                metadata={
                                    "chunk_role": "module_part",
                                    "symbol_name": document.file_path,
                                    "symbol_kind": "module",
                                    "qualified_name": f"{document.file_path} (part {part_idx})",
                                    "parent_symbol": None,
                                    "imports": imports,
                                    "part_index": part_idx,
                                    "total_parts": len(parts),
                                },
                            )
                        )

        return chunks

    def _group_small_declarations(
        self,
        *,
        document: CanonicalDocument,
        declarations: list[ParsedSymbol],
        all_lines: list[str],
        imports: list[str],
        config: ChunkingConfig,
        token_counter: TokenCounter,
    ) -> list[CanonicalChunk]:
        grouped_chunks: list[CanonicalChunk] = []
        bucket: list[ParsedSymbol] = []
        bucket_lines: list[str] = []
        bucket_tokens = 0

        def _flush():
            nonlocal bucket, bucket_lines, bucket_tokens
            if not bucket:
                return
            joined = "\n".join(bucket_lines)
            if joined.strip():
                start_l = bucket[0].start_line
                end_l = bucket[-1].end_line
                sym_names = [s.name for s in bucket]
                grouped_meta = [
                    {
                        "name": s.name,
                        "kind": s.kind,
                        "qualified_name": s.qualified_name,
                        "start_line": s.start_line,
                        "end_line": s.end_line,
                    }
                    for s in bucket
                ]
                grouped_chunks.append(
                    self._build_chunk(
                        document=document,
                        config=config,
                        token_counter=token_counter,
                        content=joined,
                        symbol_key=f"group:{'+'.join(sym_names)}",
                        start_line=start_l,
                        end_line=end_l,
                        parent_chunk_id=None,
                        metadata={
                            "chunk_role": "grouped_declarations",
                            "symbol_name": sym_names[0],
                            "symbol_kind": "grouped_declarations",
                            "qualified_name": ",".join(sym_names),
                            "parent_symbol": None,
                            "grouped_symbols": grouped_meta,
                            "imports": imports,
                        },
                    )
                )
            bucket = []
            bucket_lines = []
            bucket_tokens = 0

        for sym in declarations:
            text_lines = self._slice_lines(all_lines, sym.start_line, sym.end_line)
            if not text_lines:
                continue
            sym_tokens = token_counter.count_lines(text_lines)

            if bucket and bucket_tokens + sym_tokens > config.target_tokens:
                _flush()

            bucket.append(sym)
            bucket_lines.extend(text_lines)
            bucket_tokens += sym_tokens

            if bucket_tokens >= config.min_group_tokens and sym_tokens >= config.min_group_tokens:
                _flush()

        _flush()
        return grouped_chunks
