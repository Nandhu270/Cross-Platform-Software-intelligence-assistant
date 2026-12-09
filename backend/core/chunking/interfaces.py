"""Chunking strategy interface contract."""

from abc import ABC, abstractmethod

from core.chunking.config import ChunkingConfig
from core.chunking.models import CanonicalChunk, CanonicalDocument
from core.chunking.tokenizer import TokenCounter


class BaseChunkingStrategy(ABC):
    """Contract implemented by code, documentation, API, record, and fallback chunkers."""

    name: str = "base_chunker"
    supported_document_types: tuple[str, ...] = ()

    def supports(self, document: CanonicalDocument) -> bool:
        """Return True if this strategy can chunk the given CanonicalDocument."""
        if not self.supported_document_types:
            return True
        return document.document_type in self.supported_document_types

    @abstractmethod
    def chunk(
        self,
        document: CanonicalDocument,
        *,
        config: ChunkingConfig,
        token_counter: TokenCounter,
    ) -> list[CanonicalChunk]:
        """Produce validated CanonicalChunk instances for the document."""
