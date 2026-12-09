"""Deterministic code-aware sparse lexical encoder for Qdrant sparse vectors."""

import math
import re
import zlib
from collections import Counter
from dataclasses import dataclass

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_MAX_SPARSE_INDEX = 2**31 - 1


@dataclass(frozen=True)
class SparseVectorData:
    """Qdrant-compatible sparse vector representation with sorted indices."""

    indices: list[int]
    values: list[float]


def tokenize_for_sparse(text: str) -> list[str]:
    """Extract code-aware lowercase tokens including camelCase and snake_case parts."""
    if not text:
        return []

    tokens: list[str] = []
    for raw in _TOKEN_RE.findall(text):
        lowered = raw.lower()
        if len(lowered) >= 2:
            tokens.append(lowered)

        # Split snake_case and camelCase identifiers so symbol queries match parts too.
        for snake_part in raw.split("_"):
            if not snake_part:
                continue
            camel_parts = _CAMEL_RE.split(snake_part)
            for part in camel_parts:
                clean = part.lower()
                if len(clean) >= 2 and clean != lowered:
                    tokens.append(clean)

    return tokens


def _hash_token(token: str) -> int:
    """Map a token deterministically to a 31-bit non-negative integer index."""
    return zlib.crc32(token.encode("utf-8")) % _MAX_SPARSE_INDEX


class CodeAwareSparseEncoder:
    """Generates deterministic BM25-TF sparse vectors compatible with Qdrant."""

    def __init__(self, k1: float = 1.2):
        self.k1 = k1

    def encode(self, text: str) -> SparseVectorData:
        """Encode text into sorted sparse indices and normalized positive weights."""
        tokens = tokenize_for_sparse(text)
        if not tokens:
            return SparseVectorData(indices=[], values=[])

        counts = Counter(tokens)
        index_weights: dict[int, float] = {}
        for token, tf in counts.items():
            idx = _hash_token(token)
            bm25_tf = (tf * (self.k1 + 1.0)) / (tf + self.k1)
            index_weights[idx] = index_weights.get(idx, 0.0) + bm25_tf

        norm = math.sqrt(sum(w * w for w in index_weights.values()))
        if norm <= 0.0:
            return SparseVectorData(indices=[], values=[])

        sorted_indices = sorted(index_weights.keys())
        values = [round(index_weights[idx] / norm, 6) for idx in sorted_indices]
        return SparseVectorData(indices=sorted_indices, values=values)

    def encode_batch(self, texts: list[str]) -> list[SparseVectorData]:
        """Encode a list of texts into sparse vectors."""
        return [self.encode(text) for text in texts]
