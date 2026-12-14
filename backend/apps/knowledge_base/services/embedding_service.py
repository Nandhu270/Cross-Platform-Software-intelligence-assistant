"""High-level embedding service producing paired dense (BGE-M3) and sparse vectors."""

from dataclasses import dataclass

from django.conf import settings

from apps.knowledge_base.services.cloudflare_provider import (
    CloudflareBgeM3Provider,
    EmbeddingConfigError,
    EmbeddingProvider,
)
from apps.knowledge_base.services.sparse_encoder import (
    CodeAwareSparseEncoder,
    SparseVectorData,
)


@dataclass(frozen=True)
class HybridEmbedding:
    """Paired dense and sparse vectors ready for Qdrant named vector storage."""

    dense: list[float]
    sparse: SparseVectorData


class EmbeddingService:
    """Orchestrates dense provider inference and deterministic sparse encoding."""

    def __init__(
        self,
        *,
        dense_provider: EmbeddingProvider,
        sparse_encoder: CodeAwareSparseEncoder | None = None,
    ):
        self.dense_provider = dense_provider
        self.sparse_encoder = sparse_encoder or CodeAwareSparseEncoder()

    def embed_documents(self, texts: list[str]) -> list[HybridEmbedding]:
        """Generate dense and sparse embeddings for a list of document chunks."""
        if not texts:
            return []
        dense_vectors = self.dense_provider.embed_texts(texts)
        sparse_vectors = self.sparse_encoder.encode_batch(texts)
        return [
            HybridEmbedding(dense=dense, sparse=sparse)
            for dense, sparse in zip(dense_vectors, sparse_vectors, strict=True)
        ]

    def embed_query(self, query: str) -> HybridEmbedding:
        """Generate dense and sparse embeddings for a single user search query."""
        dense = self.dense_provider.embed_query(query)
        sparse = self.sparse_encoder.encode(query)
        return HybridEmbedding(dense=dense, sparse=sparse)


def get_embedding_service() -> EmbeddingService:
    """Build the configured EmbeddingService from Django settings."""
    provider_name = getattr(settings, "EMBEDDING_PROVIDER", "").strip().lower()
    if provider_name != "cloudflare":
        raise EmbeddingConfigError(
            f"Unsupported EMBEDDING_PROVIDER '{provider_name}'. Expected 'cloudflare'."
        )

    dense_provider = CloudflareBgeM3Provider(
        account_id=settings.CLOUDFLARE_ACCOUNT_ID,
        api_key=settings.EMBEDDING_API_KEY,
        model=settings.EMBEDDING_MODEL,
        dimensions=settings.QDRANT_DENSE_DIM,
        batch_size=settings.EMBEDDING_BATCH_SIZE,
        max_batch_chars=getattr(settings, "EMBEDDING_MAX_BATCH_CHARS", 40000),
        concurrency=getattr(settings, "EMBEDDING_CONCURRENCY", 4),
        max_retries=getattr(settings, "EMBEDDING_MAX_RETRIES", 2),
        timeout_seconds=settings.EMBEDDING_TIMEOUT_SECONDS,
    )
    return EmbeddingService(dense_provider=dense_provider)
