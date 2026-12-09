"""Strategy router dispatching documents to document-type-aware chunkers."""

from core.chunking.config import ChunkingConfig
from core.chunking.interfaces import BaseChunkingStrategy
from core.chunking.models import (
    CanonicalChunk,
    CanonicalDocument,
    compute_content_hash,
    generate_stable_chunk_id,
    validate_chunks,
)
from core.chunking.strategies.splitting import split_single_block_by_token_window
from core.chunking.tokenizer import TokenCounter


def _enforce_max_chars(
    chunks: list[CanonicalChunk],
    *,
    config: ChunkingConfig,
    token_counter: TokenCounter,
) -> list[CanonicalChunk]:
    """Guarantee every emitted chunk strictly fits within config.max_chars for vector embedding."""
    bounded: list[CanonicalChunk] = []
    for ch in chunks:
        if len(ch.content) <= config.max_chars:
            bounded.append(ch)
            continue

        windows = split_single_block_by_token_window(
            lines=ch.content.splitlines(),
            start_line=int(ch.source_location.get("start_line") or 1),
            config=config,
            token_counter=token_counter,
        )
        for p_idx, (w_start, w_end, w_text) in enumerate(windows, start=1):
            c_hash = compute_content_hash(w_text)
            part_id = generate_stable_chunk_id(
                document_id=ch.document_id,
                symbol_key=f"bound:{ch.chunk_id}:{p_idx}",
                start_line=w_start,
                end_line=w_end,
                content_hash=c_hash,
                chunk_version=ch.chunk_version,
            )
            bounded.append(
                CanonicalChunk(
                    chunk_id=part_id,
                    document_id=ch.document_id,
                    project_id=ch.project_id,
                    content=w_text,
                    document_type=ch.document_type,
                    metadata={
                        **ch.metadata,
                        "part_index": p_idx,
                        "total_parts": len(windows),
                        "token_count": token_counter.count_tokens(w_text),
                    },
                    parent_chunk_id=ch.parent_chunk_id,
                    source_location={
                        **ch.source_location,
                        "start_line": w_start,
                        "end_line": w_end,
                    },
                    content_hash=c_hash,
                    chunk_version=ch.chunk_version,
                )
            )
    return bounded


class ChunkingStrategyRouter:
    """Routes CanonicalDocuments to registered strategies (code, docs, API, records, fallback)."""

    def __init__(
        self,
        *,
        fallback_strategy: BaseChunkingStrategy,
        default_config: ChunkingConfig | None = None,
        token_counter: TokenCounter | None = None,
    ):
        self._strategies: list[BaseChunkingStrategy] = []
        self._fallback_strategy = fallback_strategy
        self._default_config = default_config or ChunkingConfig()
        self._token_counter = token_counter or TokenCounter()

    def register_strategy(self, strategy: BaseChunkingStrategy) -> None:
        """Register a specialized chunking strategy (evaluated in registration order)."""
        self._strategies.append(strategy)

    def list_registered_strategies(self) -> list[dict]:
        """Return registered strategy names and supported document types."""
        items = [
            {
                "name": s.name,
                "document_types": list(s.supported_document_types),
                "kind": "specialized",
            }
            for s in self._strategies
        ]
        items.append(
            {
                "name": self._fallback_strategy.name,
                "document_types": ["*"],
                "kind": "fallback",
            }
        )
        return items

    def resolve(self, document: CanonicalDocument) -> BaseChunkingStrategy:
        """Select the first matching strategy or fall back cleanly."""
        for strategy in self._strategies:
            if strategy.supports(document):
                return strategy
        return self._fallback_strategy

    def chunk_document(
        self,
        document: CanonicalDocument,
        *,
        config: ChunkingConfig | None = None,
    ) -> list[CanonicalChunk]:
        """Chunk a CanonicalDocument and validate all emitted chunks."""
        if not document.content or not document.content.strip():
            return []

        active_config = config or self._default_config
        strategy = self.resolve(document)
        chunks = strategy.chunk(
            document,
            config=active_config,
            token_counter=self._token_counter,
        )
        if not chunks and strategy is not self._fallback_strategy:
            chunks = self._fallback_strategy.chunk(
                document,
                config=active_config,
                token_counter=self._token_counter,
            )

        bounded = _enforce_max_chars(
            chunks, config=active_config, token_counter=self._token_counter
        )
        return validate_chunks(bounded)
