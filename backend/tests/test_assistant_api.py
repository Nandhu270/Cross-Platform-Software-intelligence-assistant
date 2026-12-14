"""Phase 7 API integration tests for project-scoped RAG chat, citations, and persistence."""

import hashlib
import uuid

import httpx
import pytest
from django.contrib.auth import get_user_model
from qdrant_client import QdrantClient
from rest_framework.test import APIClient

from apps.assistant.models import ChatMessage, Conversation, EvidenceStatus
from apps.ingestion.models import Repository, RepositoryProvider, SourceFile
from apps.knowledge_base.services.embedding_service import EmbeddingService
from apps.knowledge_base.services.qdrant_service import QdrantService, VectorChunkRecord
from apps.knowledge_base.services.sparse_encoder import CodeAwareSparseEncoder
from apps.organizations.models import Membership, Organization, OrganizationRole
from apps.projects.models import Project
from core.rag.groq_adapter import GroqLLMProvider

User = get_user_model()


class FakeCloudflareProvider:
    """Deterministic unit-test dense embedding provider matching 1024-dim Qdrant config."""

    def __init__(self, dimension: int = 1024) -> None:
        self.dimension = dimension

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            vec = [0.01] * self.dimension
            low = text.lower()
            if "authenticate" in low or "login" in low or "jwt" in low:
                vec[0] = 1.0
            elif "billing" in low or "invoice" in low:
                vec[1] = 1.0
            else:
                vec[2] = 1.0
            vectors.append(vec)
        return vectors

    def embed_query(self, query: str) -> list[float]:
        return self.embed_texts([query])[0]


@pytest.fixture
def rag_env(monkeypatch):
    qdrant_client = QdrantClient(":memory:")
    qdrant = QdrantService(
        url="http://localhost:6333",
        api_key="",
        collection_name="gridlink",
        dense_dim=1024,
        client=qdrant_client,
    )
    qdrant.ensure_collection(allow_create=True)

    embedder = EmbeddingService(
        dense_provider=FakeCloudflareProvider(),
        sparse_encoder=CodeAwareSparseEncoder(),
    )

    state = {
        "captured_requests": [],
        "groq_status": 200,
        "groq_body": None,
    }

    def groq_handler(request: httpx.Request) -> httpx.Response:
        import json

        req_json = json.loads(request.read().decode("utf-8"))
        state["captured_requests"].append(req_json)
        if state["groq_status"] != 200:
            return httpx.Response(state["groq_status"], json=state["groq_body"])

        content = (
            state["groq_body"]
            or "Observed in [C1]: `authenticate_user` validates JWT credentials. "
            "Inference: callers must supply a bearer token."
        )
        return httpx.Response(
            200,
            json={
                "model": req_json["model"],
                "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 90, "completion_tokens": 30, "total_tokens": 120},
            },
        )

    def fake_llm_factory():
        return GroqLLMProvider(
            api_key="gsk_test_key",
            base_url="https://api.groq.com/openai/v1",
            model="test-configured-model",
            http_client=httpx.Client(transport=httpx.MockTransport(groq_handler)),
        )

    monkeypatch.setattr(
        "apps.assistant.services.rag_service.get_configured_llm_provider",
        fake_llm_factory,
    )
    monkeypatch.setattr(
        "apps.knowledge_base.services.hybrid_search_service.get_embedding_service",
        lambda: embedder,
    )
    monkeypatch.setattr(
        "apps.knowledge_base.services.hybrid_search_service.get_qdrant_service",
        lambda: qdrant,
    )
    return {"qdrant": qdrant, "embedder": embedder, "state": state}


@pytest.mark.django_db
def test_project_chat_grounded_citations_and_persistence(rag_env):
    user = User.objects.create_user(email="dev@example.com", password="Password123!")
    org = Organization.objects.create(name="Acme Org", slug="acme-org", owner=user)
    Membership.objects.create(organization=org, user=user, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="Auth Core", created_by=user)
    repo = Repository.objects.create(
        project=project,
        provider=RepositoryProvider.GITHUB,
        repository_url="https://github.com/acme/auth",
        repository_identifier="acme/auth",
        default_branch="main",
        latest_commit_sha="1111222233334444",
    )
    source_file = SourceFile.objects.create(
        repository=repo,
        file_path="src/auth/login.py",
        file_name="login.py",
        extension=".py",
        detected_language="python",
        content_hash="h1",
        file_size=120,
        source_commit_sha="1111222233334444",
        processing_status="stored",
    )

    chunk_text = "def authenticate_user(token):\n    return decode_jwt(token)"
    emb = rag_env["embedder"].embed_documents([chunk_text])[0]
    rag_env["qdrant"].upsert_chunks(
        [
            VectorChunkRecord(
                chunk_id="chunk-auth-1",
                tenant_id=str(org.id),
                project_id=str(project.id),
                file_path="src/auth/login.py",
                language="python",
                dense_vector=emb.dense,
                sparse_vector=emb.sparse,
                extra_payload={
                    "document_id": str(source_file.id),
                    "repository_id": str(repo.id),
                    "document_type": "code",
                    "start_line": 14,
                    "end_line": 28,
                    "source_commit_sha": "1111222233334444",
                    "symbol_name": "authenticate_user",
                    "qualified_name": "authenticate_user",
                    "content": chunk_text,
                    "content_hash": "h1",
                },
            )
        ]
    )

    client = APIClient()
    client.force_authenticate(user=user)

    resp = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "How does authenticate_user work with JWT?", "mode": "hybrid"},
        format="json",
    )
    assert resp.status_code == 201, resp.content
    data = resp.json()
    conv_id = data["conversation"]["id"]
    assistant_msg = data["assistant_message"]

    assert assistant_msg["evidence_status"] == EvidenceStatus.GROUNDED
    assert assistant_msg["model_used"] == "test-configured-model"
    assert assistant_msg["token_usage"]["total_tokens"] == 120
    assert len(assistant_msg["citations"]) == 1

    citation = assistant_msg["citations"][0]
    assert citation["label"] == "C1"
    assert citation["file_path"] == "src/auth/login.py"
    assert citation["start_line"] == 14
    assert citation["end_line"] == 28
    assert citation["repository_id"] == str(repo.id)
    assert citation["document_id"] == str(source_file.id)
    assert citation["referenced_in_answer"] is True

    # Follow-up question persists inside the same conversation and sends history to Groq
    follow_resp = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "What token does it expect?", "conversation_id": conv_id},
        format="json",
    )
    assert follow_resp.status_code == 201
    second_prompt_msgs = rag_env["state"]["captured_requests"][1]["messages"]
    assert any(
        m["role"] == "user" and m["content"] == "How does authenticate_user work with JWT?"
        for m in second_prompt_msgs
    )

    list_resp = client.get(f"/api/assistant/projects/{project.id}/conversations/")
    assert list_resp.status_code == 200
    assert len(list_resp.json()["conversations"]) == 1
    assert list_resp.json()["conversations"][0]["message_count"] == 4

    detail_resp = client.get(f"/api/assistant/projects/{project.id}/conversations/{conv_id}/")
    assert detail_resp.status_code == 200
    assert len(detail_resp.json()["messages"]) == 4

    del_resp = client.delete(f"/api/assistant/projects/{project.id}/conversations/{conv_id}/")
    assert del_resp.status_code == 200
    assert Conversation.objects.count() == 0


@pytest.mark.django_db
def test_project_chat_tenant_isolation_and_unauthorized_access(rag_env):
    user_a = User.objects.create_user(email="a@example.com", password="Password123!")
    org_a = Organization.objects.create(name="Org A", slug="org-a", owner=user_a)
    Membership.objects.create(organization=org_a, user=user_a, role=OrganizationRole.OWNER)
    project_a = Project.objects.create(organization=org_a, name="Project A", created_by=user_a)

    user_b = User.objects.create_user(email="b@example.com", password="Password123!")
    org_b = Organization.objects.create(name="Org B", slug="org-b", owner=user_b)
    Membership.objects.create(organization=org_b, user=user_b, role=OrganizationRole.OWNER)
    project_b = Project.objects.create(organization=org_b, name="Project B", created_by=user_b)

    # Index sensitive billing chunk ONLY in Project B
    secret_text = "def calculate_invoice_total(): return 9999"
    emb = rag_env["embedder"].embed_documents([secret_text])[0]
    rag_env["qdrant"].upsert_chunks(
        [
            VectorChunkRecord(
                chunk_id="chunk-b-secret",
                tenant_id=str(org_b.id),
                project_id=str(project_b.id),
                file_path="billing/secret.py",
                language="python",
                dense_vector=emb.dense,
                sparse_vector=emb.sparse,
                extra_payload={
                    "document_id": str(uuid.uuid4()),
                    "repository_id": str(uuid.uuid4()),
                    "document_type": "code",
                    "start_line": 1,
                    "end_line": 5,
                    "content": secret_text,
                    "content_hash": "secret-b",
                },
            )
        ]
    )

    client_a = APIClient()
    client_a.force_authenticate(user=user_a)

    # Cross-project chat attempt by User A on Project B must be blocked
    forbidden = client_a.post(
        f"/api/assistant/projects/{project_b.id}/chat/",
        {"question": "Tell me about invoice"},
        format="json",
    )
    assert forbidden.status_code in (403, 404)

    # Chatting on Project A must NEVER retrieve Project B's chunk
    rag_env["state"]["groq_body"] = (
        "Insufficient evidence: No invoice code exists in Project A retrieved context."
    )
    isolated = client_a.post(
        f"/api/assistant/projects/{project_a.id}/chat/",
        {"question": "How does calculate_invoice_total work?"},
        format="json",
    )
    assert isolated.status_code == 201, isolated.content
    msg = isolated.json()["assistant_message"]
    assert msg["evidence_status"] == EvidenceStatus.INSUFFICIENT_CONTEXT
    assert msg["citations"] == []
    prompt_user_content = rag_env["state"]["captured_requests"][0]["messages"][-1]["content"]
    assert "billing/secret.py" not in prompt_user_content


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("groq_status", "groq_body", "expected_http", "expected_code"),
    [
        (401, {"error": {"message": "Invalid API Key"}}, 502, "llm_auth_failed"),
        (
            404,
            {"error": {"message": "Model not found", "code": "model_not_found"}},
            502,
            "llm_unsupported_model",
        ),
        (429, {"error": {"message": "Too many requests"}}, 429, "llm_rate_limited"),
    ],
)
def test_project_chat_does_not_fabricate_answers_on_groq_failures(
    rag_env, groq_status, groq_body, expected_http, expected_code
):
    user = User.objects.create_user(email="err@example.com", password="Password123!")
    org = Organization.objects.create(name="Err Org", slug="err-org", owner=user)
    Membership.objects.create(organization=org, user=user, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="Err Project", created_by=user)

    rag_env["state"]["groq_status"] = groq_status
    rag_env["state"]["groq_body"] = groq_body

    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Explain architecture"},
        format="json",
    )
    assert resp.status_code == expected_http, resp.content
    assert resp.json()["error"]["code"] == expected_code
    assert ChatMessage.objects.count() == 0


@pytest.mark.django_db
def test_project_chat_prompt_includes_repository_commit_date_and_metadata(rag_env):
    from django.utils.dateparse import parse_datetime

    user = User.objects.create_user(email="commitmeta@example.com", password="Password123!")
    org = Organization.objects.create(name="Meta Org", slug="meta-org", owner=user)
    Membership.objects.create(organization=org, user=user, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="Meta Project", created_by=user)
    Repository.objects.create(
        project=project,
        provider=RepositoryProvider.GITHUB,
        repository_url="https://github.com/acme/meta",
        repository_identifier="acme/meta",
        default_branch="master",
        latest_commit_sha="4b9d9476661b0000111122223333444455556666",
        latest_commit_date=parse_datetime("2026-12-09T18:30:00Z"),
        latest_commit_author="Alice Dev",
        latest_commit_message="feat: add commit timestamp capture",
        github_metadata={
            "stargazers_count": 42,
            "forks_count": 7,
            "open_issues_count": 3,
            "primary_language": "Java",
            "recent_pull_requests": [
                {
                    "number": 26618,
                    "title": "ci: fix the startup check of the rebuild-image pipeline",
                    "state": "closed",
                    "author": "alice",
                    "head_branch": "ci/fix-rebuild-image",
                    "base_branch": "master",
                    "merged_at": "2026-12-11T14:41:36Z",
                    "updated_at": "2026-12-11T14:41:36Z",
                }
            ],
        },
    )
    rag_env["state"]["groq_body"] = (
        "The latest commit on `master` is `4b9d9476661b` from `2026-12-09T18:30:00+00:00` by Alice Dev."
    )

    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "What is the last commit date in the master branch?"},
        format="json",
    )
    assert resp.status_code == 201
    prompt_user_content = rag_env["state"]["captured_requests"][0]["messages"][-1]["content"]
    assert "Default branch: master" in prompt_user_content
    assert "4b9d9476661b0000111122223333444455556666" in prompt_user_content
    assert "2026-12-09T18:30:00+00:00" in prompt_user_content
    assert "Alice Dev" in prompt_user_content
    assert "ci/fix-rebuild-image" in prompt_user_content
    assert "PR #26618" in prompt_user_content


@pytest.mark.django_db
def test_project_chat_on_demand_github_lookup_chunks_and_caches_in_qdrant(
    monkeypatch, settings, rag_env
):
    from apps.knowledge_base.models import (
        CacheTier,
        DocumentChunk,
        ExternalSourceDocument,
        IndexingStatus,
        VectorIndexEntry,
    )
    from core.ingestion.github_client import GitHubClient

    settings.GITHUB_ON_DEMAND_LOOKUP_ENABLED = True
    settings.QDRANT_ON_DEMAND_MAX_CHUNKS = 50

    user = User.objects.create_user(email="ondemand@example.com", password="Password123!")
    org = Organization.objects.create(name="OD Org", slug="od-org", owner=user)
    Membership.objects.create(organization=org, user=user, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="OD Project", created_by=user)
    Repository.objects.create(
        project=project,
        provider=RepositoryProvider.GITHUB,
        repository_url="https://github.com/acme/ondemand",
        repository_identifier="acme/ondemand",
        default_branch="main",
        latest_commit_sha="1111222233334444",
    )

    pr_calls = {"count": 0}

    def gh_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/repos/acme/ondemand/pulls/450":
            pr_calls["count"] += 1
            return httpx.Response(
                200,
                json={
                    "id": 4500,
                    "number": 450,
                    "title": "Fix JWT clock skew tolerance",
                    "body": "Allows 30s clock skew on verification.",
                    "state": "closed",
                    "merged_at": "2026-12-05T10:00:00Z",
                    "updated_at": "2026-12-05T10:00:00Z",
                    "user": {"login": "alice"},
                    "base": {"ref": "main"},
                    "head": {"ref": "fix/jwt-skew"},
                    "html_url": "https://github.com/acme/ondemand/pull/450",
                },
            )
        if path == "/repos/acme/ondemand/pulls/450/files":
            return httpx.Response(
                200,
                json=[
                    {
                        "filename": "auth/jwt.py",
                        "status": "modified",
                        "additions": 2,
                        "deletions": 1,
                        "patch": "@@ -10,1 +10,2 @@\n+LEEWAY_SECONDS = 30",
                    }
                ],
            )
        if path in {
            "/repos/acme/ondemand/pulls/450/comments",
            "/repos/acme/ondemand/issues/450/comments",
        }:
            return httpx.Response(200, json=[])
        return httpx.Response(404, json={"message": "Not Found"})

    monkeypatch.setattr(
        "apps.assistant.services.github_ondemand_service._default_github_client",
        lambda token: GitHubClient(
            access_token=token,
            http_client=httpx.Client(transport=httpx.MockTransport(gh_handler)),
        ),
    )

    rag_env["state"]["groq_body"] = "Observed in [C1]: PR #450 added `LEEWAY_SECONDS = 30`."
    client = APIClient()
    client.force_authenticate(user=user)

    resp1 = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "What did PR #450 change in JWT verification?"},
        format="json",
    )
    assert resp1.status_code == 201
    assert pr_calls["count"] == 1
    assert resp1.json()["assistant_message"]["evidence_status"] == EvidenceStatus.GROUNDED
    prompt1 = rag_env["state"]["captured_requests"][0]["messages"][-1]["content"]
    assert "LEEWAY_SECONDS = 30" in prompt1

    ext = ExternalSourceDocument.objects.get(project=project, external_id="ondemand:pr-450")
    assert DocumentChunk.objects.filter(external_source=ext).exists()
    assert VectorIndexEntry.objects.filter(
        external_source=ext,
        cache_tier=CacheTier.ON_DEMAND,
        indexing_status=IndexingStatus.INDEXED,
    ).exists()

    # Second query uses local MySQL + Qdrant cache without hitting GitHub PR endpoint again.
    resp2 = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Summarize PR #450"},
        format="json",
    )
    assert resp2.status_code == 201
    assert pr_calls["count"] == 1
