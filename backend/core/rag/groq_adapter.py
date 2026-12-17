"""Groq OpenAI-compatible chat completions adapter."""

import logging

import httpx

from core.rag.llm_interface import (
    LLMAPIError,
    LLMAuthError,
    LLMConfigError,
    LLMMessage,
    LLMProvider,
    LLMRateLimitError,
    LLMResponse,
    LLMTokenUsage,
    LLMUnsupportedModelError,
)

logger = logging.getLogger(__name__)


class LLMEmptyLengthError(LLMAPIError):
    """Raised when a model exhausts max_tokens (e.g. on reasoning) before emitting text."""


def _is_reasoning_model(model_name: str) -> bool:
    low = (model_name or "").strip().lower()
    return "gpt-oss" in low


def _extract_groq_error(response: httpx.Response) -> tuple[str, str]:
    """Return (message, error_code) extracted from a Groq error JSON body."""
    try:
        payload = response.json()
    except ValueError:
        text = response.text.strip()
        return (text or f"HTTP {response.status_code}", "")

    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            message = str(err.get("message") or f"HTTP {response.status_code}")
            code = str(err.get("code") or err.get("type") or "")
            return message, code
        if "message" in payload:
            return str(payload["message"]), str(payload.get("code") or "")

    return f"HTTP {response.status_code}", ""


class GroqLLMProvider(LLMProvider):
    """LLMProvider implementation backed by the Groq REST API."""

    provider_name = "groq"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        temperature: float = 0.2,
        max_tokens: int = 2048,
        reasoning_effort: str = "",
        timeout_seconds: float = 30.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.base_url = (base_url or "").strip().rstrip("/")
        self.model = (model or "").strip()
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.reasoning_effort = (reasoning_effort or "").strip().lower()
        self.timeout_seconds = timeout_seconds
        self._http_client = http_client

    def validate_config(self) -> None:
        """Ensure required Groq API credentials, endpoint, and model ID are configured."""
        if not self.api_key:
            raise LLMConfigError("GROQ_API_KEY is not configured.")
        if not self.base_url or not self.base_url.startswith(("http://", "https://")):
            raise LLMConfigError("GROQ_BASE_URL must be a valid HTTP/HTTPS URL.")
        if not self.model:
            raise LLMConfigError("GROQ_MODEL is not configured.")

    def _build_client(self) -> tuple[httpx.Client, bool]:
        if self._http_client is not None:
            return self._http_client, False
        return httpx.Client(timeout=self.timeout_seconds), True

    def generate(
        self,
        *,
        messages: list[LLMMessage],
        temperature: float | None = None,
        max_tokens: int | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        """Send chat completion messages to Groq and return normalized LLMResponse."""
        self.validate_config()
        if not messages:
            raise LLMConfigError("At least one chat message is required.")

        selected_model = (model or self.model).strip()
        if not selected_model:
            raise LLMConfigError("GROQ_MODEL is not configured.")

        payload = {
            "model": selected_model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "temperature": self.temperature if temperature is None else temperature,
            "max_tokens": self.max_tokens if max_tokens is None else max_tokens,
        }
        selected_effort = (
            self.reasoning_effort if reasoning_effort is None else reasoning_effort
        ).strip().lower()
        if _is_reasoning_model(selected_model) and selected_effort in {"low", "medium", "high"}:
            payload["reasoning_effort"] = selected_effort
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        endpoint = f"{self.base_url}/chat/completions"

        client, should_close = self._build_client()
        try:
            response = client.post(endpoint, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            logger.warning("Groq API request timed out for model=%s", selected_model)
            raise LLMAPIError("Groq API request timed out.") from exc
        except httpx.HTTPError as exc:
            logger.warning("Groq API transport error for model=%s: %s", selected_model, exc)
            raise LLMAPIError(f"Failed to communicate with Groq API: {exc}") from exc
        finally:
            if should_close:
                client.close()

        if response.status_code in (401, 403):
            msg, _ = _extract_groq_error(response)
            raise LLMAuthError(f"Groq authentication failed: {msg}")

        if response.status_code == 429:
            msg, _ = _extract_groq_error(response)
            retry_after = response.headers.get("Retry-After")
            suffix = f" Retry after {retry_after}s." if retry_after else ""
            raise LLMRateLimitError(f"Groq rate limit exceeded: {msg}.{suffix}".strip())

        if response.status_code in (400, 404):
            msg, code = _extract_groq_error(response)
            if (
                response.status_code == 404
                or code == "model_not_found"
                or "model" in msg.lower() and ("not found" in msg.lower() or "does not exist" in msg.lower() or "not supported" in msg.lower())
            ):
                raise LLMUnsupportedModelError(
                    f"Configured Groq model '{selected_model}' is unavailable or unsupported: {msg}"
                )
            raise LLMAPIError(f"Groq rejected the request ({response.status_code}): {msg}")

        if response.status_code >= 400:
            msg, _ = _extract_groq_error(response)
            raise LLMAPIError(f"Groq API error ({response.status_code}): {msg}")

        try:
            body = response.json()
        except ValueError as exc:
            raise LLMAPIError("Groq API returned invalid JSON.") from exc

        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMAPIError("Groq API response contained no completion choices.")

        first_choice = choices[0] if isinstance(choices[0], dict) else {}
        finish_reason = str(first_choice.get("finish_reason") or "")
        message_obj = first_choice.get("message") if isinstance(first_choice, dict) else {}
        content = ""
        if isinstance(message_obj, dict):
            raw_content = message_obj.get("content")
            if isinstance(raw_content, str):
                content = raw_content.strip()

        if not content:
            if finish_reason == "length":
                raise LLMEmptyLengthError(
                    "Groq API returned empty completion content after reaching max_tokens limit (increase GROQ_MAX_TOKENS)."
                )
            raise LLMAPIError("Groq API returned an empty completion message.")

        raw_usage = body.get("usage") or {}
        usage = LLMTokenUsage(
            prompt_tokens=int(raw_usage.get("prompt_tokens") or 0),
            completion_tokens=int(raw_usage.get("completion_tokens") or 0),
            total_tokens=int(raw_usage.get("total_tokens") or 0),
        )

        return LLMResponse(
            content=content,
            model=str(body.get("model") or selected_model),
            provider=self.provider_name,
            usage=usage,
            finish_reason=str(first_choice.get("finish_reason") or ""),
        )
