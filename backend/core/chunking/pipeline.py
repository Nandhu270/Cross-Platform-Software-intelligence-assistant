"""Default chunking pipeline wiring code-aware and extensible fallback strategies."""

from core.chunking.config import ChunkingConfig
from core.chunking.models import CanonicalChunk, CanonicalDocument
from core.chunking.router import ChunkingStrategyRouter
from core.chunking.strategies.api_chunker import OpenApiChunker
from core.chunking.strategies.code_chunker import CodeAwareChunker
from core.chunking.strategies.documentation_chunker import DocumentationChunker
from core.chunking.strategies.fallback_chunker import GenericFallbackChunker
from core.chunking.strategies.record_chunker import SoftwareRecordChunker
from core.chunking.strategies.structured_chunker import StructuredConfigChunker
from core.chunking.tokenizer import TokenCounter


def build_default_chunking_router(
    *, config: ChunkingConfig | None = None
) -> ChunkingStrategyRouter:
    """Build the default ChunkingStrategyRouter across code, docs, OpenAPI, configs, and records."""
    router = ChunkingStrategyRouter(
        fallback_strategy=GenericFallbackChunker(),
        default_config=config or ChunkingConfig(),
        token_counter=TokenCounter(),
    )
    router.register_strategy(CodeAwareChunker())
    router.register_strategy(DocumentationChunker())
    router.register_strategy(OpenApiChunker())
    router.register_strategy(StructuredConfigChunker())
    router.register_strategy(SoftwareRecordChunker())
    return router


def chunk_canonical_document(
    document: CanonicalDocument,
    *,
    config: ChunkingConfig | None = None,
    router: ChunkingStrategyRouter | None = None,
) -> list[CanonicalChunk]:
    """Chunk a CanonicalDocument using the configured ChunkingStrategyRouter."""
    active_router = router or build_default_chunking_router(config=config)
    return active_router.chunk_document(document, config=config)
