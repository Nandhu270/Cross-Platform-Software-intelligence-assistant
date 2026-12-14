"""Provider-independent embedding interface and Cloudflare Workers AI BGE-M3 provider."""

import math
import time
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor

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
        batch_size: int = 40,
        max_batch_size: int = 100,
        max_batch_chars: int = 40000,
        max_input_chars: int = 32000,
        concurrency: int = 4,
        max_retries: int = 0,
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
        self.max_batch_chars = max(512, int(max_batch_chars))
        self.max_input_chars = max(256, max_input_chars)
        self.concurrency = max(1, int(concurrency))
        self.max_retries = max(0, int(max_retries))
        self.timeout_seconds = timeout_seconds
        self.base_url = base_url.rstrip("/")
        self._external_client = http_client
        self._owned_client: httpx.Client | None = None

    def _get_client(self) -> httpx.Client:
        if self._external_client is not None:
            return self._external_client
        if self._owned_client is None:
            self._owned_client = httpx.Client(timeout=self.timeout_seconds)
        return self._owned_client

    def close(self) -> None:
        """Close the pooled HTTP client if managed by this provider."""
        if self._owned_client is not None:
            self._owned_client.close()
            self._owned_client = None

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

        batches = self._build_batches(cleaned)
        if len(batches) == 1 or self.concurrency <= 1 or self._external_client is not None:
            all_vectors: list[list[float]] = []
            for batch in batches:
                all_vectors.extend(self._request_batch(batch))
            return all_vectors

        max_workers = min(self.concurrency, len(batches))
        all_vectors = []
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            for batch_vectors in executor.map(self._request_batch, batches):
                all_vectors.extend(batch_vectors)
        return all_vectors

    def _build_batches(self, texts: list[str]) -> list[list[str]]:
        """Group texts into batches bounded by both item count and total character budget."""
        batches: list[list[str]] = []
        current: list[str] = []
        current_chars = 0

        for item in texts:
            item_len = len(item)
            would_exceed_count = len(current) >= self.batch_size
            would_exceed_chars = current and (current_chars + item_len > self.max_batch_chars)
            if would_exceed_count or would_exceed_chars:
                batches.append(current)
                current = [item]
                current_chars = item_len
            else:
                current.append(item)
                current_chars += item_len

        if current:
            batches.append(current)
        return batches

    @staticmethod
    def _extract_error_detail(response: httpx.Response) -> str:
        """Extract Cloudflare's structured JSON error details or fallback text."""
        try:
            body = response.json()
        except ValueError:
            body = None

        if isinstance(body, dict):
            errors = body.get("errors")
            if isinstance(errors, list) and errors:
                parts: list[str] = []
                for err in errors[:3]:
                    if isinstance(err, dict):
                        msg = str(err.get("message") or "").strip()
                        code = err.get("code")
                        if msg and code is not None:
                            parts.append(f"{msg} (code {code})")
                        elif msg:
                            parts.append(msg)
                    elif err:
                        parts.append(str(err))
                if parts:
                    return "; ".join(parts)
            for key in ("message", "error"):
                val = body.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()

        raw_text = (response.text or "").strip()
        return raw_text[:400] if raw_text else ""

    @staticmethod
    def _is_context_limit_error(status_code: int, detail: str) -> bool:
        """Return True when HTTP 400/413 indicates batch token/context size overflow."""
        if status_code == 413:
            return True
        if status_code != 400:
            return False
        lowered = detail.lower()
        return any(
            token in lowered
            for token in (
                "8007",
                "max context",
                "context",
                "token",
                "length",
                "too large",
                "payload",
                "exceeded",
            )
        )

    def _request_batch(self, batch: list[str]) -> list[list[float]]:
        url = self._endpoint()
        payload = {"text": batch}
        client = self._get_client()

        response = None
        for attempt in range(self.max_retries + 1):
            try:
                response = client.post(url, headers=self._headers(), json=payload)
            except httpx.RequestError as exc:
                if attempt < self.max_retries:
                    time.sleep(min(2 ** attempt, 4))
                    continue
                raise EmbeddingAPIError(
                    f"Failed to connect to Cloudflare Workers AI: {exc}"
                ) from exc

            if response.status_code in {429, 502, 503, 504} and attempt < self.max_retries:
                retry_after = response.headers.get("Retry-After", "")
                try:
                    wait_sec = min(max(float(retry_after), 0.5), 10.0)
                except (TypeError, ValueError):
                    wait_sec = min(1.0 * (2 ** attempt), 6.0)
                time.sleep(wait_sec)
                continue
            break

        assert response is not None

        if response.status_code in {401, 403}:
            detail = self._extract_error_detail(response)
            raise EmbeddingAuthError(
                f"Cloudflare Workers AI rejected the configured API credentials"
                f"{f': {detail}' if detail else '.'}"
            )
        if response.status_code == 429:
            detail = self._extract_error_detail(response)
            raise EmbeddingRateLimitError(
                f"Cloudflare Workers AI rate limit exceeded"
                f"{f': {detail}' if detail else '.'}"
            )
        if response.status_code >= 400:
            detail = self._extract_error_detail(response)
            if len(batch) > 1 and self._is_context_limit_error(response.status_code, detail):
                mid = len(batch) // 2
                return self._request_batch(batch[:mid]) + self._request_batch(batch[mid:])
            raise EmbeddingAPIError(
                f"Cloudflare Workers AI returned HTTP {response.status_code}"
                f"{f': {detail}' if detail else '.'}"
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
