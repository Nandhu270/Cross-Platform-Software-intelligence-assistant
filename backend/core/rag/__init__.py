"""Framework-independent LLM provider and RAG core primitives."""

from core.rag.context_builder import (
    GroundedContext,
    RetrievedEvidence,
    construct_grounded_context,
    deduplicate_retrieved_chunks,
    extract_referenced_citations,
)
from core.rag.groq_adapter import GroqLLMProvider
from core.rag.llm_interface import (
    LLMAPIError,
    LLMAuthError,
    LLMConfigError,
    LLMError,
    LLMMessage,
    LLMProvider,
    LLMRateLimitError,
    LLMResponse,
    LLMTokenUsage,
    LLMUnsupportedModelError,
)
from core.rag.prompts import PROMPT_VERSION, build_rag_messages, build_system_prompt

__all__ = [
    "GroundedContext",
    "GroqLLMProvider",
    "LLMAPIError",
    "LLMAuthError",
    "LLMConfigError",
    "LLMError",
    "LLMMessage",
    "LLMProvider",
    "LLMRateLimitError",
    "LLMResponse",
    "LLMTokenUsage",
    "LLMUnsupportedModelError",
    "PROMPT_VERSION",
    "RetrievedEvidence",
    "build_rag_messages",
    "build_system_prompt",
    "construct_grounded_context",
    "deduplicate_retrieved_chunks",
    "extract_referenced_citations",
]
