"""Phase 7 tests for LLM interface, Groq adapter, prompts, and context construction."""

import os

import httpx
import pytest
from django.conf import settings

from core.rag.context_builder import (
    build_github_citation_url,
    construct_grounded_context,
    deduplicate_retrieved_chunks,
    extract_referenced_citations,
)
from core.rag.groq_adapter import GroqLLMProvider
from core.rag.llm_interface import (
    LLMAPIError,
    LLMAuthError,
    LLMConfigError,
    LLMMessage,
    LLMRateLimitError,
    LLMUnsupportedModelError,
)
from core.rag.clarification import (
    build_followup_retrieval_query,
    extract_suggested_replies,
    is_clarification_followup,
)
from core.rag.prompts import build_rag_messages

RUN_LIVE_GROQ_TESTS = os.getenv("RUN_LIVE_GROQ_TESTS") == "1"


def test_groq_validate_config_requires_credentials_and_model():
    with pytest.raises(LLMConfigError, match="GROQ_API_KEY"):
        GroqLLMProvider(api_key="", base_url="https://api.groq.com/openai/v1", model="m").validate_config()

    with pytest.raises(LLMConfigError, match="GROQ_MODEL"):
        GroqLLMProvider(api_key="gsk_test", base_url="https://api.groq.com/openai/v1", model="").validate_config()

    with pytest.raises(LLMConfigError, match="GROQ_BASE_URL"):
        GroqLLMProvider(api_key="gsk_test", base_url="not-a-url", model="m").validate_config()


def test_groq_generate_parses_valid_response_and_sends_configured_model():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["auth"] = request.headers.get("Authorization")
        captured["url"] = str(request.url)
        captured["body"] = request.read().decode("utf-8")
        return httpx.Response(
            200,
            json={
                "model": "configured-model-id",
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "Observed in [C1]: function greet returns hello."},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 120,
                    "completion_tokens": 25,
                    "total_tokens": 145,
                },
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = GroqLLMProvider(
        api_key="gsk_unit_key",
        base_url="https://api.groq.com/openai/v1",
        model="configured-model-id",
        temperature=0.1,
        max_tokens=512,
        http_client=client,
    )

    resp = provider.generate(messages=[LLMMessage(role="user", content="Explain greet")])
    assert captured["auth"] == "Bearer gsk_unit_key"
    assert captured["url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert '"model":"configured-model-id"' in captured["body"].replace(" ", "")
    assert "reasoning_effort" not in captured["body"]
    assert resp.content.startswith("Observed in [C1]")
    assert resp.model == "configured-model-id"
    assert resp.provider == "groq"
    assert resp.usage.total_tokens == 145

    # Reasoning model (gpt-oss-*) forwards configured reasoning_effort
    oss_provider = GroqLLMProvider(
        api_key="gsk_unit_key",
        base_url="https://api.groq.com/openai/v1",
        model="openai/gpt-oss-20b",
        reasoning_effort="low",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    oss_provider.generate(messages=[LLMMessage(role="user", content="Explain greet")])
    assert '"reasoning_effort":"low"' in captured["body"].replace(" ", "")


@pytest.mark.parametrize(
    ("status_code", "payload", "headers", "exc_cls"),
    [
        (401, {"error": {"message": "Invalid API Key", "code": "invalid_api_key"}}, {}, LLMAuthError),
        (403, {"error": {"message": "Forbidden"}}, {}, LLMAuthError),
        (
            404,
            {"error": {"message": "The model `bad-model` does not exist", "code": "model_not_found"}},
            {},
            LLMUnsupportedModelError,
        ),
        (429, {"error": {"message": "Rate limit reached"}}, {"Retry-After": "12"}, LLMRateLimitError),
        (503, {"error": {"message": "Service unavailable"}}, {}, LLMAPIError),
        (200, {"choices": [{"message": {"content": "   "}}]}, {}, LLMAPIError),
    ],
)
def test_groq_error_mapping(status_code, payload, headers, exc_cls):
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(status_code, json=payload, headers=headers)
        )
    )
    provider = GroqLLMProvider(
        api_key="gsk_unit_key",
        base_url="https://api.groq.com/openai/v1",
        model="bad-model",
        http_client=client,
    )

    with pytest.raises(exc_cls):
        provider.generate(messages=[LLMMessage(role="user", content="Hello")])


def test_deduplication_grounded_context_and_citations():
    raw = [
        {
            "id": "pt-1",
            "score": 0.91,
            "payload": {
                "chunk_id": "c-1",
                "document_id": "doc-1",
                "repository_id": "repo-1",
                "file_path": "src/auth.py",
                "start_line": 10,
                "end_line": 22,
                "language": "python",
                "symbol_name": "verify_token",
                "source_commit_sha": "abc123def456",
                "content_hash": "hash-1",
                "content": "def verify_token(tok):\n    return True",
            },
        },
        {
            "id": "pt-1-dup",
            "score": 0.72,
            "payload": {
                "chunk_id": "c-1",
                "document_id": "doc-1",
                "repository_id": "repo-1",
                "file_path": "src/auth.py",
                "start_line": 10,
                "end_line": 22,
                "language": "python",
                "content_hash": "hash-1",
                "content": "def verify_token(tok):\n    return True",
            },
        },
        {
            "id": "pt-low",
            "score": 0.05,
            "payload": {
                "chunk_id": "c-low",
                "document_id": "doc-2",
                "repository_id": "repo-1",
                "file_path": "src/noise.py",
                "start_line": 1,
                "end_line": 5,
                "content": "x = 1",
            },
        },
    ]

    deduped = deduplicate_retrieved_chunks(raw, min_score=0.2, max_chunks=5)
    assert len(deduped) == 1
    assert deduped[0]["payload"]["chunk_id"] == "c-1"

    grounded = construct_grounded_context(deduped)
    assert "[C1] src/auth.py:10-22" in grounded.context_text
    assert "symbol=verify_token" in grounded.context_text
    assert len(grounded.evidences) == 1

    # Model mentions [C1] and a bogus [C99] — only [C1] is valid and returned.
    citations = extract_referenced_citations(
        "Observed in [C1] (`src/auth.py`). Also ignoring fake [C99].",
        grounded.evidences,
    )
    assert len(citations) == 1
    assert citations[0]["label"] == "C1"
    assert citations[0]["referenced_in_answer"] is True
    assert citations[0]["file_path"] == "src/auth.py"


def test_deduplication_preserves_multi_part_pr_chunks_sharing_file_and_line():
    pr_hits = [
        {
            "id": "pr-comment",
            "score": 0.89,
            "payload": {
                "chunk_id": "pr-comment",
                "document_type": "pull_request",
                "file_path": "github/pulls/PR-26573.json",
                "start_line": 1,
                "end_line": 1,
                "content": "PR #26573 review comment by sonarqubecloud[bot]",
            },
        },
        {
            "id": "pr-overview",
            "score": 0.99,
            "payload": {
                "chunk_id": "pr-overview",
                "document_type": "pull_request",
                "file_path": "github/pulls/PR-26573.json",
                "start_line": 1,
                "end_line": 1,
                "content": "Pull Request #26573: fix duplicate multipart forwarding\nTimestamps: created=2026-12-04T13:38:37Z, merged=2026-12-08T07:40:40Z",
            },
        },
        {
            "id": "pr-diff-2",
            "score": 0.97,
            "payload": {
                "chunk_id": "pr-diff-2",
                "document_type": "pull_request",
                "file_path": "github/pulls/PR-26573.json",
                "start_line": 1,
                "end_line": 12,
                "content": "Removed duplicate getFileMap() loop",
            },
        },
    ]
    deduped = deduplicate_retrieved_chunks(pr_hits, min_score=0.0, max_chunks=8)
    assert [d["payload"]["chunk_id"] for d in deduped] == [
        "pr-overview",
        "pr-diff-2",
        "pr-comment",
    ]

    # Single oversized chunk is cleanly truncated rather than overflowing max_context_chars
    oversized = [
        {
            "id": "big-1",
            "score": 0.9,
            "payload": {
                "chunk_id": "big-1",
                "file_path": "src/big.java",
                "start_line": 1,
                "end_line": 50,
                "language": "java",
                "content": "A" * 2000,
            },
        }
    ]
    bounded_ctx = construct_grounded_context(oversized, max_context_chars=600)
    assert len(bounded_ctx.context_text) <= 650
    assert "... [truncated]" in bounded_ctx.context_text


def test_prompt_enforces_grounding_and_distinguishes_inference():
    msgs = build_rag_messages(
        question="How does auth work?",
        context_text="No matching code or document chunks were retrieved for this project.",
        project_name="GridLink",
        history=[{"role": "user", "content": "Hi"}],
    )
    assert msgs[0].role == "system"
    assert "NEVER fabricate" in msgs[0].content
    assert "Distinguish" in msgs[0].content or "distinguish observed facts from any inference" in msgs[0].content
    assert "Active project scope: GridLink" in msgs[0].content
    assert "Interactive Clarification When Ambiguous" in msgs[0].content
    assert msgs[1].role == "user" and msgs[1].content == "Hi"
    assert "Insufficient" in msgs[2].content or "does not contain enough information" in msgs[2].content


def test_clarification_extraction_and_followup_detection():
    clarify_msg = (
        "Which contributor type would you like to see?\n"
        "- **User** — human contributors only\n"
        "- **Bot** — automated bot accounts\n"
        "- **All** — both combined"
    )
    assert extract_suggested_replies(clarify_msg) == ["User", "Bot", "All"]

    # Non-clarification or code-containing answers must not emit fake quick replies
    assert extract_suggested_replies("Observed in [C1]:\n```python\n- a\n- b\n```") == []
    assert extract_suggested_replies("Here are two files:\n- `a.py`\n- `b.py`") == []

    history = [
        {"role": "user", "content": "Explain how validation works"},
        {
            "role": "assistant",
            "content": (
                "Which module did you mean?\n"
                "1. `auth/validators.py` — login validation\n"
                "2. `billing/validators.py` — invoice validation"
            ),
        },
    ]
    is_fu, prev_q, _ = is_clarification_followup("2", history)
    assert is_fu is True
    assert prev_q == "Explain how validation works"
    enriched = build_followup_retrieval_query("2", prev_q, history[1]["content"])
    assert "billing/validators.py" in enriched and "Explain how validation works" in enriched

    # Unrelated full standalone question should NOT be treated as a clarification reply
    is_fu_unrelated, _, _ = is_clarification_followup(
        "How does the Qdrant indexing pipeline delete stale chunks?",
        history,
    )
    assert is_fu_unrelated is False


def test_github_citation_url_builder_and_fullwidth_citation_detection():
    code_url = build_github_citation_url(
        {
            "file_path": "dhis-2/src/Main.java",
            "start_line": 12,
            "end_line": 25,
            "source_commit_sha": "deadbeef1234",
        },
        "https://github.com/dhis2/dhis2-core",
        default_branch="master",
    )
    assert code_url == "https://github.com/dhis2/dhis2-core/blob/deadbeef1234/dhis-2/src/Main.java#L12-L25"

    pr_url = build_github_citation_url(
        {"file_path": "github/pulls/PR-26573.json"},
        "https://github.com/dhis2/dhis2-core",
    )
    assert pr_url == "https://github.com/dhis2/dhis2-core/pull/26573"

    # Full-width【C1】brackets should also mark referenced_in_answer=True
    ctx = construct_grounded_context(
        [
            {
                "id": "p1",
                "score": 0.9,
                "payload": {
                    "chunk_id": "c1",
                    "file_path": "src/a.py",
                    "start_line": 1,
                    "end_line": 5,
                    "content": "def a(): pass",
                },
            }
        ]
    )
    citations = extract_referenced_citations("Observed in 【C1】.", ctx.evidences)
    assert citations[0]["referenced_in_answer"] is True


@pytest.mark.skipif(not RUN_LIVE_GROQ_TESTS, reason="Live Groq tests run only when RUN_LIVE_GROQ_TESTS=1")
def test_live_groq_api_connectivity():
    """Verify real Groq API connectivity using backend/.env credentials."""
    api_key = settings.GROQ_API_KEY
    base_url = settings.GROQ_BASE_URL
    assert api_key, "GROQ_API_KEY must be set in backend/.env for live tests."

    with httpx.Client(timeout=20.0) as client:
        models_resp = client.get(
            f"{base_url}/models",
            headers={"Authorization": f"Bearer {api_key}"},
        )
        assert models_resp.status_code == 200
        model_ids = [item["id"] for item in models_resp.json().get("data", [])]
        assert len(model_ids) > 0

    override_model = os.getenv("LIVE_GROQ_TEST_MODEL", "").strip()
    configured_model = override_model or settings.GROQ_MODEL
    provider = GroqLLMProvider(
        api_key=api_key,
        base_url=base_url,
        model=configured_model,
        temperature=settings.GROQ_TEMPERATURE,
        max_tokens=256,
    )

    if configured_model not in model_ids and not override_model:
        with pytest.raises(LLMUnsupportedModelError):
            provider.generate(messages=[LLMMessage(role="user", content="Reply OK.")])
    else:
        response = provider.generate(messages=[LLMMessage(role="user", content="Reply with one word: READY.")])
        assert response.content
        assert response.usage.total_tokens > 0
