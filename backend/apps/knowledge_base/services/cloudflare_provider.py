"""Provider-independent embedding interface and Cloudflare Workers AI BGE-M3 provider."""

import math
from abc import ABC, abstractmethod

import httpx


class EmbeddingError(Exception):
    """Base exception for embedding generation failures."""


class EmbeddingConfigError(EmbeddingError):
    """Raised when required embedding provider configuration is missing."""


class EmbeddingAuthError(EmbeddingError):
    """Raised when the embedding provider rejects credentials."""


class EmbeddingRateLimitError(EmbeddingError):
    """Raised when the embedding provider enforces rate limits."""


class EmbeddingAPIError(EmbeddingError):
    """Raised when the embedding provider returns an error or invalid payload."""


class EmbeddingProvider(ABC):
    """Abstract provider interface for dense text embeddings."""

    provider_name: str
    model_name: str
    model_version: str
    dimensions: int
    distance_metric: str
    max_input_chars: int
    max_batch_size: int

    @abstractmethod
    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """Generate dense vector embeddings for a batch of texts."""

    def embed_query(self, text: str) -> list[float]:
        """Generate a dense embedding vector for a single query string."""
        if not text or not text.strip():
            raise EmbeddingError("Query text must not be empty.")
        vectors = self.embed_texts([text])
        return vectors[0]


class CloudflareBgeM3Provider(EmbeddingProvider):
    """Cloudflare Workers AI REST client for @cf/baai/bge-m3 (1024-dim dense)."""

    provider_name = "cloudflare"
    model_version = "bge-m3-v1"
    distance_metric = "Cosine"

    def __init__(
        self,
        *,
        account_id: str,
        api_key: str,
        model: str = "@cf/baai/bge-m3",
        dimensions: int = 1024,
        batch_size: int = 32,
        max_batch_size: int = 100,
        max_input_chars: int = 32000,
        timeout_seconds: int = 30,
        base_url: str = "https://api.cloudflare.com/client/v4",
        http_client: httpx.Client | None = None,
    ):
        self.account_id = (account_id or "").strip()
        self.api_key = (api_key or "").strip()
        self.model = (model or "@cf/baai/bge-m3").strip()
        self.model_name = self.model
        self.dimensions = dimensions
        self.max_batch_size = max(1, max_batch_size)
        self.batch_size = min(max(1, batch_size), self.max_batch_size)
        self.max_input_chars = max(256, max_input_chars)
        self.timeout_seconds = timeout_seconds
        self.base_url = base_url.rstrip("/")
        self._external_client = http_client

    def _validate_config(self) -> None:
        if not self.account_id:
            raise EmbeddingConfigError("CLOUDFLARE_ACCOUNT_ID is not configured.")
        if not self.api_key:
            raise EmbeddingConfigError("EMBEDDING_API_KEY is not configured.")
        if not self.model:
            raise EmbeddingConfigError("EMBEDDING_MODEL is not configured.")

    def _endpoint(self) -> str:
        return f"{self.base_url}/accounts/{self.account_id}/ai/run/{self.model}"

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        self._validate_config()
        if not texts:
            return []

        cleaned: list[str] = []
        for idx, item in enumerate(texts):
            if not isinstance(item, str) or not item.strip():
                raise EmbeddingError(
                    f"Input text at index {idx} must be a non-empty string."
                )
            if len(item) > self.max_input_chars:
                raise EmbeddingError(
                    f"Input text at index {idx} ({len(item)} chars) exceeds "
                    f"max_input_chars ({self.max_input_chars})."
                )
            cleaned.append(item)

        all_vectors: list[list[float]] = []
        for start in range(0, len(cleaned), self.batch_size):
            batch = cleaned[start : start + self.batch_size]
            all_vectors.extend(self._request_batch(batch))
        return all_vectors

    def _request_batch(self, batch: list[str]) -> list[list[float]]:
        url = self._endpoint()
        payload = {"text": batch}

        try:
            if self._external_client is not None:
                response = self._external_client.post(
                    url, headers=self._headers(), json=payload
                )
            else:
                with httpx.Client(timeout=self.timeout_seconds) as client:
                    response = client.post(url, headers=self._headers(), json=payload)
        except httpx.RequestError as exc:
            raise EmbeddingAPIError(
                f"Failed to connect to Cloudflare Workers AI: {exc}"
            ) from exc

        if response.status_code in {401, 403}:
            raise EmbeddingAuthError(
                "Cloudflare Workers AI rejected the configured API credentials."
            )
        if response.status_code == 429:
            raise EmbeddingRateLimitError(
                "Cloudflare Workers AI rate limit exceeded."
            )
        if response.status_code >= 400:
            raise EmbeddingAPIError(
                f"Cloudflare Workers AI returned HTTP {response.status_code}."
            )

        try:
            body = response.json()
        except ValueError as exc:
            raise EmbeddingAPIError(
                "Cloudflare Workers AI returned non-JSON response."
            ) from exc

        if not isinstance(body, dict) or body.get("success") is False:
            errors = body.get("errors") if isinstance(body, dict) else None
            raise EmbeddingAPIError(
                f"Cloudflare Workers AI reported an error: {errors or 'unknown error'}"
            )

        result = body.get("result")
        if not isinstance(result, dict):
            raise EmbeddingAPIError(
                "Cloudflare Workers AI response is missing 'result' object."
            )

        raw_vectors = result.get("data")
        if not isinstance(raw_vectors, list) or len(raw_vectors) != len(batch):
            raise EmbeddingAPIError(
                f"Expected {len(batch)} embeddings from Cloudflare BGE-M3, "
                f"received {len(raw_vectors) if isinstance(raw_vectors, list) else type(raw_vectors).__name__}."
            )

        validated: list[list[float]] = []
        for idx, vec in enumerate(raw_vectors):
            if not isinstance(vec, list) or len(vec) != self.dimensions:
                actual_dim = len(vec) if isinstance(vec, list) else None
                raise EmbeddingAPIError(
                    f"Embedding at index {idx} has dimension {actual_dim}; expected {self.dimensions}."
                )
            float_vec: list[float] = []
            for value in vec:
                if not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                    raise EmbeddingAPIError(
                        f"Embedding at index {idx} contains non-finite numeric values."
                    )
                float_vec.append(float(value))
            validated.append(float_vec)

        return validated
