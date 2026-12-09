"""Configurable token-based chunking parameters."""

from dataclasses import dataclass


@dataclass(frozen=True)
class ChunkingConfig:
    """Token budgets and versioning for deterministic chunk generation."""

    target_tokens: int = 350
    max_tokens: int = 512
    min_group_tokens: int = 80
    overlap_tokens: int = 40
    max_chars: int = 8000
    chunk_version: str = "1.0.0"

    def __post_init__(self):
        if self.target_tokens < 20:
            raise ValueError("target_tokens must be at least 20.")
        if self.max_tokens < self.target_tokens:
            raise ValueError("max_tokens must be >= target_tokens.")
        if self.overlap_tokens < 0 or self.overlap_tokens >= self.max_tokens:
            raise ValueError("overlap_tokens must be >= 0 and < max_tokens.")
        if self.min_group_tokens < 0:
            raise ValueError("min_group_tokens must be >= 0.")
        if self.max_chars < 500:
            raise ValueError("max_chars must be at least 500.")
        if not self.chunk_version.strip():
            raise ValueError("chunk_version must be non-empty.")
