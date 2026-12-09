"""Provider-independent LLM interface and normalized response/error types."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


class LLMError(Exception):
    """Base error raised by LLM providers."""


class LLMConfigError(LLMError):
    """Raised when required LLM configuration (key, model, base URL) is missing/invalid."""


class LLMAuthError(LLMError):
    """Raised when the LLM provider rejects authentication credentials."""


class LLMRateLimitError(LLMError):
    """Raised when the LLM provider throttles requests due to rate or quota limits."""


class LLMUnsupportedModelError(LLMError):
    """Raised when the configured model does not exist or is inaccessible."""


class LLMAPIError(LLMError):
    """Raised for transport, timeout, malformed payload, or upstream server errors."""


@dataclass(frozen=True)
class LLMMessage:
    """Single chat message sent to an LLM provider."""

    role: str
    content: str


@dataclass(frozen=True)
class LLMTokenUsage:
    """Token consumption reported by an LLM provider."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    def to_dict(self) -> dict:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
        }


@dataclass(frozen=True)
class LLMResponse:
    """Normalized non-fabricated completion result from an LLM provider."""

    content: str
    model: str
    provider: str
    usage: LLMTokenUsage = field(default_factory=LLMTokenUsage)
    finish_reason: str = ""


class LLMProvider(ABC):
    """Abstract base class for provider-independent chat completion adapters."""

    provider_name: str = "unknown"

    @abstractmethod
    def validate_config(self) -> None:
        """Validate required configuration before making provider calls."""

    @abstractmethod
    def generate(
        self,
        *,
        messages: list[LLMMessage],
        temperature: float | None = None,
        max_tokens: int | None = None,
        model: str | None = None,
    ) -> LLMResponse:
        """Generate a completion from the configured LLM provider."""
