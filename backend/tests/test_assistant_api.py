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
            "languages": [
                {"language": "Java", "percentage": 97.59},
                {"language": "JavaScript", "percentage": 1.38},
                {"language": "CSS", "percentage": 0.32},
                {"language": "PLpgSQL", "percentage": 0.29},
                {"language": "Shell", "percentage": 0.21},
                {"language": "HTML", "percentage": 0.11},
                {"language": "Groovy", "percentage": 0.06},
                {"language": "Python", "percentage": 0.03},
                {"language": "Ruby", "percentage": 0.0},
            ],
            "recent_commits": [
                {
                    "short_sha": f"abc{i}def",
                    "date": "2026-12-09T18:30:00Z",
                    "author": "Alice Dev",
                    "message": "chore(deps): long commit message " + ("x" * 180),
                }
                for i in range(5)
            ],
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
            ]
            + [
                {
                    "number": 26660 + i,
                    "title": "chore(deps): very long dependabot title " + ("y" * 160),
                    "state": "open",
                    "author": "dependabot[bot]",
                    "head_branch": f"dependabot-maven-very-long-branch-name-{i}-" + ("z" * 60),
                    "base_branch": "master",
                    "merged_at": "",
                    "updated_at": "2026-12-14T08:00:00Z",
                }
                for i in range(5)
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
    assert "Languages breakdown:" in prompt_user_content
    assert "JavaScript (1.38%)" in prompt_user_content
    assert "PLpgSQL (0.29%)" in prompt_user_content
    assert "Ruby (0.0%)" in prompt_user_content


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


@pytest.mark.django_db
def test_ondemand_pr_preserves_full_multihunk_patch_overview_and_bot_ranking(
    monkeypatch, settings, rag_env
):
    from core.ingestion.github_client import GitHubClient

    settings.GITHUB_ON_DEMAND_LOOKUP_ENABLED = True
    settings.QDRANT_ON_DEMAND_MAX_CHUNKS = 50

    user = User.objects.create_user(email="multihunk@example.com", password="Password123!")
    org = Organization.objects.create(name="MH Org", slug="mh-org", owner=user)
    Membership.objects.create(organization=org, user=user, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="MH Project", created_by=user)
    Repository.objects.create(
        project=project,
        provider=RepositoryProvider.GITHUB,
        repository_url="https://github.com/acme/routes",
        repository_identifier="acme/routes",
        default_branch="master",
    )

    padding_lines = "\n".join(f"// context line {i} " + ("x" * 60) for i in range(30))
    long_patch = (
        "@@ -70,3 +70,1 @@\n-import org.springframework.web.multipart.MultipartFile;\n"
        + padding_lines
        + "\n@@ -514,10 +504,5 @@\n-      for (Map.Entry<String, MultipartFile> file : getFileMap().entrySet()) {\n+      for (Part part : request.getParts()) {"
    )
    assert len(long_patch) > 1800

    def gh_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/repos/acme/routes/pulls/26573":
            return httpx.Response(
                200,
                json={
                    "id": 26573,
                    "number": 26573,
                    "title": "fix: solve duplicate multipart forwarding [DHIS2-22596]",
                    "state": "closed",
                    "created_at": "2026-12-04T13:38:37Z",
                    "updated_at": "2026-12-08T07:40:42Z",
                    "merged_at": "2026-12-08T07:40:40Z",
                    "user": {"login": "cjmamo"},
                    "base": {"ref": "master"},
                    "head": {"ref": "DHIS2-22596"},
                    "html_url": "https://github.com/acme/routes/pull/26573",
                },
            )
        if path == "/repos/acme/routes/pulls/26573/files":
            return httpx.Response(
                200,
                json=[
                    {
                        "filename": "RouteService.java",
                        "status": "modified",
                        "additions": 10,
                        "deletions": 29,
                        "patch": long_patch,
                    }
                ],
            )
        if path == "/repos/acme/routes/issues/26573/comments":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 1,
                        "user": {"login": "sonarqubecloud[bot]"},
                        "created_at": "2026-12-08T07:00:00Z",
                        "body": "Quality Gate passed with 0 new issues.",
                    }
                ],
            )
        if path == "/repos/acme/routes/pulls/26573/comments":
            return httpx.Response(200, json=[])
        return httpx.Response(404, json={"message": "Not Found"})

    monkeypatch.setattr(
        "apps.assistant.services.github_ondemand_service._default_github_client",
        lambda token: GitHubClient(
            access_token=token,
            http_client=httpx.Client(transport=httpx.MockTransport(gh_handler)),
        ),
    )

    rag_env["state"]["groq_body"] = "Observed in [C1] and [C2]: PR #26573 removed getFileMap()."
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Summarize PR #26573"},
        format="json",
    )
    assert resp.status_code == 201
    prompt_content = rag_env["state"]["captured_requests"][0]["messages"][-1]["content"]
    assert "created=2026-12-04T13:38:37Z" in prompt_content
    assert "merged=2026-12-08T07:40:40Z" in prompt_content
    assert "getFileMap().entrySet()" in prompt_content
    citations = resp.json()["assistant_message"]["citations"]
    assert citations[0]["label"] == "C1"
    assert citations[0]["qualified_name"].startswith("PR #26573:")


@pytest.mark.django_db
def test_project_chat_budgets_tpm_and_retries_on_groq_413(monkeypatch, settings, rag_env):
    settings.GROQ_MAX_TOKENS = 4096
    settings.GROQ_TPM_LIMIT = 8000
    settings.RAG_MAX_PROMPT_TOKENS = 1500
    settings.RAG_MAX_CONTEXT_CHARS = 3000

    user = User.objects.create_user(email="budget413@example.com", password="Password123!")
    org = Organization.objects.create(name="Budget Org", slug="budget-org", owner=user)
    Membership.objects.create(organization=org, user=user, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="Budget Proj", created_by=user)

    rag_env["qdrant"].ensure_collection(allow_create=True)
    big_text = "def verify_token(): " + ("x = 1\n" * 600)
    emb = rag_env["embedder"].embed_documents([big_text])[0]
    rag_env["qdrant"].upsert_chunks(
        [
            VectorChunkRecord(
                tenant_id=str(org.id),
                project_id=str(project.id),
                chunk_id="budget-chk-1",
                dense_vector=emb.dense,
                sparse_vector=emb.sparse,
                source_type="github",
                language="python",
                file_path="src/auth.py",
                extra_payload={
                    "document_id": "doc-b1",
                    "start_line": 1,
                    "end_line": 60,
                    "symbol_name": "verify_token",
                    "content": big_text,
                },
            )
        ]
    )

    # First call sees Groq 413 TPM exceeded; automatic tighter-budget retry succeeds
    attempts = {"count": 0}
    captured_max_tokens = []
    captured_prompt_lens = []

    def retry_413_handler(request: httpx.Request) -> httpx.Response:
        import json

        req_json = json.loads(request.read().decode("utf-8"))
        attempts["count"] += 1
        captured_max_tokens.append(req_json["max_tokens"])
        captured_prompt_lens.append(sum(len(m["content"]) for m in req_json["messages"]))
        if attempts["count"] == 1:
            return httpx.Response(
                413,
                json={
                    "error": {
                        "message": "Request too large for model on tokens per minute (TPM): Limit 8000, Requested 8610"
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "model": req_json["model"],
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "Observed in [C1]: verified token."},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 500, "completion_tokens": 20, "total_tokens": 520},
            },
        )

    monkeypatch.setattr(
        "apps.assistant.services.rag_service.get_configured_llm_provider",
        lambda: GroqLLMProvider(
            api_key="gsk_test_key",
            base_url="https://api.groq.com/openai/v1",
            model="openai/gpt-oss-20b",
            max_tokens=4096,
            http_client=httpx.Client(transport=httpx.MockTransport(retry_413_handler)),
        ),
    )

    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Explain verify_token"},
        format="json",
    )
    assert resp.status_code == 201
    assert attempts["count"] == 2
    assert captured_max_tokens[1] <= 1536
    assert captured_prompt_lens[1] < captured_prompt_lens[0]
    assert "Observed in [C1]" in resp.json()["assistant_message"]["content"]


@pytest.mark.django_db
def test_ondemand_pr_prioritizes_production_and_unit_tests_over_e2e_fixtures(
    monkeypatch, settings, rag_env
):
    from core.ingestion.github_client import GitHubClient

    settings.GITHUB_ON_DEMAND_LOOKUP_ENABLED = True
    settings.QDRANT_ON_DEMAND_MAX_CHUNKS = 80
    settings.RAG_TOP_K = 6

    user = User.objects.create_user(email="prrank@example.com", password="Password123!")
    org = Organization.objects.create(name="Rank Org", slug="rank-org", owner=user)
    Membership.objects.create(organization=org, user=user, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="Rank Proj", created_by=user)
    Repository.objects.create(
        project=project,
        provider=RepositoryProvider.GITHUB,
        repository_url="https://github.com/acme/analytics",
        repository_identifier="acme/analytics",
        default_branch="master",
    )

    e2e_patch = "\n".join(f"+    String expectedMetaData{i} = \"json_blob_{i}\";" for i in range(60))
    files_payload = [
        {
            "filename": f"dhis-test-e2e/src/test/java/Enrollments{i}AutoTest.java",
            "status": "modified",
            "additions": 60,
            "deletions": 0,
            "patch": e2e_patch,
        }
        for i in range(4)
    ]
    files_payload.extend(
        [
            {
                "filename": "dhis-test-e2e/scenarios/enroll-query.json",
                "status": "modified",
                "additions": 5,
                "deletions": 0,
                "patch": "@@ -1,1 +1,2 @@\n+\"enrollmentStatus=COMPLETED\"",
            },
            {
                "filename": "dhis-api/src/main/java/org/hisp/dhis/common/EventDataQueryRequest.java",
                "status": "modified",
                "additions": 10,
                "deletions": 1,
                "patch": (
                    "@@ -340,1 +340,8 @@\n"
                    "+  private static Set<EnrollmentStatus> getEnrollmentStatus(programStatus, enrollmentStatus) {\n"
                    "+    if (isNotEmpty(programStatus) && isNotEmpty(enrollmentStatus)) throw new IllegalQueryException(E7139);\n"
                    "+    return isNotEmpty(enrollmentStatus) ? enrollmentStatus : programStatus;\n"
                    "+  }"
                ),
            },
            {
                "filename": "dhis-api/src/test/java/org/hisp/dhis/common/EventDataQueryRequestTest.java",
                "status": "modified",
                "additions": 8,
                "deletions": 0,
                "patch": "@@ -317,1 +317,5 @@\n+  void deprecatedProgramStatusIsMapped() { assertEquals(Set.of(COMPLETED), req.getEnrollmentStatus()); }",
            },
        ]
    )

    def gh_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/repos/acme/analytics/pulls/26170":
            return httpx.Response(
                200,
                json={
                    "id": 26170,
                    "number": 26170,
                    "title": "fix: accept enrollmentStatus, deprecate programStatus [DHIS2-22436]",
                    "state": "closed",
                    "created_at": "2026-11-10T10:00:00Z",
                    "updated_at": "2026-11-13T14:32:16Z",
                    "merged_at": "2026-11-13T14:32:16Z",
                    "user": {"login": "luciano-fiandesio"},
                    "base": {"ref": "master"},
                    "head": {"ref": "DHIS2-22436"},
                    "html_url": "https://github.com/acme/analytics/pull/26170",
                },
            )
        if path == "/repos/acme/analytics/pulls/26170/files":
            return httpx.Response(200, json=files_payload)
        if path in {
            "/repos/acme/analytics/pulls/26170/comments",
            "/repos/acme/analytics/issues/26170/comments",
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

    rag_env["state"]["groq_body"] = "Observed in [C1] and [C2]: getEnrollmentStatus maps fallback or throws E7139."
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Summarize PR #26170"},
        format="json",
    )
    assert resp.status_code == 201
    prompt_content = rag_env["state"]["captured_requests"][0]["messages"][-1]["content"]
    assert "getEnrollmentStatus" in prompt_content
    assert "IllegalQueryException(E7139)" in prompt_content
    assert "deprecatedProgramStatusIsMapped" in prompt_content
    citations = resp.json()["assistant_message"]["citations"]
    assert citations[0]["qualified_name"].startswith("PR #26170:")
    assert citations[1]["qualified_name"] == "PR #26170 > dhis-api/src/main/java/org/hisp/dhis/common/EventDataQueryRequest.java"


@pytest.mark.django_db
def test_contributor_type_clarification_and_followup_filtering(rag_env, monkeypatch, settings):
    """AI asks which contributor type when unspecified, refreshes legacy metadata, and filters on reply."""
    from core.ingestion.github_client import GitHubClient

    settings.GITHUB_ON_DEMAND_LOOKUP_ENABLED = True

    user = User.objects.create_user(email="contrib@example.com", password="Password123!")
    org = Organization.objects.create(name="Contrib Org", slug="contrib-org", owner=user)
    Membership.objects.create(organization=org, user=user, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="Contrib Project", created_by=user)

    # Seed legacy contributors without 'type' to verify on-demand hydration captures 'type' from GitHub
    repo = Repository.objects.create(
        project=project,
        provider=RepositoryProvider.GITHUB,
        repository_url="https://github.com/acme/analytics",
        repository_identifier="acme/analytics",
        default_branch="master",
        github_metadata={
            "contributors": [
                {"login": "larshelge", "contributions": 3288},
                {"login": "dependabot[bot]", "contributions": 1949},
            ]
        },
    )

    gh_calls: list[str] = []

    def gh_handler(request: httpx.Request) -> httpx.Response:
        gh_calls.append(request.url.path)
        if request.url.path == "/repos/acme/analytics/contributors":
            return httpx.Response(
                200,
                json=[
                    {"login": "larshelge", "type": "User", "contributions": 3288, "html_url": "https://github.com/larshelge"},
                    {"login": "dependabot[bot]", "type": "Bot", "contributions": 1949, "html_url": "https://github.com/apps/dependabot"},
                    {"login": "zubaira", "type": "User", "contributions": 791, "html_url": "https://github.com/zubaira"},
                    {"login": "mortenoh", "type": "User", "contributions": 782, "html_url": "https://github.com/mortenoh"},
                ],
            )
        return httpx.Response(404, json={"message": "Not Found"})

    monkeypatch.setattr(
        "apps.assistant.services.github_ondemand_service._default_github_client",
        lambda token: GitHubClient(
            access_token=token,
            http_client=httpx.Client(transport=httpx.MockTransport(gh_handler)),
        ),
    )

    client = APIClient()
    client.force_authenticate(user=user)

    # Turn 1: Unspecified contributor type -> hydrates 'type' and instructs Groq to ask user
    rag_env["state"]["groq_body"] = (
        "Which contributor type would you like to see: `User` (human contributors), "
        "`Bot` (bot accounts), or `All` (both combined)?"
    )
    turn1 = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Give me the top 3 contributors in the repo"},
        format="json",
    )
    assert turn1.status_code == 201
    conv_id = turn1.json()["conversation"]["id"]
    assert "/repos/acme/analytics/contributors" in gh_calls

    repo.refresh_from_db()
    assert repo.github_metadata["contributors"][1]["type"] == "Bot"

    prompt1 = rag_env["state"]["captured_requests"][0]["messages"][-1]["content"]
    assert "Contributor Type Clarification Required:" in prompt1
    assert "Available contributor types in repository metadata: User, Bot" in prompt1

    # Turn 2: User selects 'User' -> filters out Bot accounts and resolves original question without extra GH call
    gh_calls.clear()
    rag_env["state"]["groq_body"] = (
        "Top 3 `User` contributors: 1. larshelge (3288), 2. zubaira (791), 3. mortenoh (782)."
    )
    turn2 = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "User", "conversation_id": conv_id},
        format="json",
    )
    assert turn2.status_code == 201
    assert gh_calls == []

    prompt2 = rag_env["state"]["captured_requests"][1]["messages"][-1]["content"]
    assert "Follow-up Contributor Filter Applied:" in prompt2
    assert "filtered for type 'User': 1. larshelge [User] (3288), 2. zubaira [User] (791), 3. mortenoh [User] (782)" in prompt2
    assert "dependabot[bot]" not in prompt2.split("filtered for type 'User':", 1)[1].splitlines()[0]

    # Turn 3 (direct type specified upfront): No clarification asked, filters directly for Bot
    turn3 = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Who are the bot contributors in this repo?"},
        format="json",
    )
    assert turn3.status_code == 201
    prompt3 = rag_env["state"]["captured_requests"][2]["messages"][-1]["content"]
    assert "Contributor Type Clarification Required:" not in prompt3
    assert "filtered for type 'Bot': 1. dependabot[bot] [Bot] (1949)" in prompt3


@pytest.mark.django_db
def test_universal_clarification_multi_repo_suggestions_and_followup_retrieval(rag_env):
    """Multi-repo ambiguity prompt notes, suggested_replies extraction, and follow-up context resolution."""
    user = User.objects.create_user(email="clarify@example.com", password="Password123!")
    org = Organization.objects.create(name="Clarify Org", slug="clarify-org", owner=user)
    Membership.objects.create(organization=org, user=user, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="MultiRepo Project", created_by=user)

    Repository.objects.create(
        project=project,
        provider=RepositoryProvider.GITHUB,
        repository_url="https://github.com/acme/api-server",
        repository_identifier="acme/api-server",
        default_branch="main",
    )
    web_repo = Repository.objects.create(
        project=project,
        provider=RepositoryProvider.GITHUB,
        repository_url="https://github.com/acme/web-ui",
        repository_identifier="acme/web-ui",
        default_branch="main",
    )

    chunk_text = "def web_ui_login(token): return verify_web_session(token)"
    emb = rag_env["embedder"].embed_documents([chunk_text])[0]
    rag_env["qdrant"].upsert_chunks(
        [
            VectorChunkRecord(
                chunk_id="web-login-chunk",
                tenant_id=str(org.id),
                project_id=str(project.id),
                file_path="web-ui/src/auth/login.py",
                language="python",
                dense_vector=emb.dense,
                sparse_vector=emb.sparse,
                extra_payload={
                    "document_id": "doc-web-1",
                    "repository_id": str(web_repo.id),
                    "document_type": "code",
                    "start_line": 10,
                    "end_line": 15,
                    "source_commit_sha": "abc123",
                    "symbol_name": "web_ui_login",
                    "qualified_name": "web_ui_login",
                    "content": chunk_text,
                    "content_hash": "h-web",
                },
            )
        ]
    )

    client = APIClient()
    client.force_authenticate(user=user)

    # Turn 1: Ambiguous across two repos -> Multi-Repository Scope Note + extracted suggested_replies
    rag_env["state"]["groq_body"] = (
        "Which repository would you like me to check for login?\n"
        "- `acme/api-server` — backend API repository\n"
        "- `acme/web-ui` — frontend web repository"
    )
    turn1 = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Explain how login works"},
        format="json",
    )
    assert turn1.status_code == 201
    data1 = turn1.json()
    assert data1["assistant_message"]["suggested_replies"] == ["acme/api-server", "acme/web-ui"]
    prompt1 = rag_env["state"]["captured_requests"][0]["messages"][-1]["content"]
    assert "Multi-Repository Scope Note:" in prompt1

    # Turn 2: User selects 'acme/web-ui' -> resolves follow-up context with earlier question
    conv_id = data1["conversation"]["id"]
    rag_env["state"]["groq_body"] = "Observed in [C1]: `web_ui_login` calls `verify_web_session`."
    turn2 = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "acme/web-ui", "conversation_id": conv_id},
        format="json",
    )
    assert turn2.status_code == 201
    prompt2 = rag_env["state"]["captured_requests"][1]["messages"][-1]["content"]
    assert "Follow-up Clarification Resolved:" in prompt2
    assert "Explain how login works" in prompt2
    assert "web_ui_login" in prompt2
    assert turn2.json()["assistant_message"]["suggested_replies"] == []
    turn2_citations = turn2.json()["assistant_message"]["citations"]
    assert turn2_citations[0]["github_url"] == (
        "https://github.com/acme/web-ui/blob/abc123/web-ui/src/auth/login.py#L10-L15"
    )
    assert turn2_citations[0]["source_url"] == turn2_citations[0]["github_url"]


@pytest.mark.django_db
def test_bare_filename_summary_expands_full_file_and_avoids_substring_false_match(rag_env):
    """Asking about 'Dashboard.java' loads class overview + methods from MySQL without matching EmbeddedDashboard.java."""
    from apps.knowledge_base.models import DocumentChunk

    user = User.objects.create_user(email="filesum@example.com", password="Password123!")
    org = Organization.objects.create(name="FileSum Org", slug="filesum-org", owner=user)
    Membership.objects.create(organization=org, user=user, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="FileSum Project", created_by=user)

    repo = Repository.objects.create(
        project=project,
        provider=RepositoryProvider.GITHUB,
        repository_url="https://github.com/dhis2/dhis2-core",
        repository_identifier="dhis2/dhis2-core",
        default_branch="master",
        latest_commit_sha="ffb40bcdb7c9",
    )

    dash_path = "dhis-2/dhis-api/src/main/java/org/hisp/dhis/dashboard/Dashboard.java"
    emb_dash_path = "dhis-2/dhis-api/src/main/java/org/hisp/dhis/dashboard/embedded/EmbeddedDashboard.java"

    chunks_to_seed = [
        (
            "c-dash-pkg",
            dash_path,
            30,
            30,
            "package org.hisp.dhis.dashboard;",
            {"chunk_role": "grouped_declarations", "symbol_name": "org.hisp.dhis.dashboard"},
        ),
        (
            "c-dash-class",
            dash_path,
            92,
            403,
            "@Entity\n@Table(name = \"dashboard\")\npublic class Dashboard extends BaseMetadataObject implements IdentifiableObject, FavoritableObject {\n  private List<DashboardItem> items;\n  private Layout layout;\n}",
            {"chunk_role": "parent_context", "symbol_name": "Dashboard", "qualified_name": "Dashboard"},
        ),
        (
            "c-dash-ctor",
            dash_path,
            168,
            170,
            "public Dashboard(String name) { this.name = name; }",
            {"chunk_role": "symbol", "symbol_name": "Dashboard", "qualified_name": "Dashboard.Dashboard"},
        ),
        (
            "c-dash-items",
            dash_path,
            205,
            211,
            "public List<DashboardItem> getItems() { return items; }",
            {"chunk_role": "symbol", "symbol_name": "getItems", "qualified_name": "Dashboard.getItems"},
        ),
        (
            "c-dash-layout",
            dash_path,
            213,
            217,
            "public Layout getLayout() { return layout; }",
            {"chunk_role": "symbol", "symbol_name": "getLayout", "qualified_name": "Dashboard.getLayout"},
        ),
        (
            "c-dash-embedded",
            dash_path,
            238,
            242,
            "public EmbeddedDashboard getEmbedded() { return embedded; }",
            {"chunk_role": "symbol", "symbol_name": "getEmbedded", "qualified_name": "Dashboard.getEmbedded"},
        ),
        (
            "c-emb-dash",
            emb_dash_path,
            45,
            61,
            "public class EmbeddedDashboard { private String provider; }",
            {"chunk_role": "parent_context", "symbol_name": "EmbeddedDashboard", "qualified_name": "EmbeddedDashboard"},
        ),
    ]

    for cid, fpath, sline, eline, text, meta in chunks_to_seed:
        DocumentChunk.objects.create(
            project=project,
            repository=repo,
            chunk_id=cid,
            document_type="code",
            language="java",
            file_path=fpath,
            start_line=sline,
            end_line=eline,
            content=text,
            content_hash=hashlib.sha256(text.encode()).hexdigest(),
            metadata={**meta, "source_commit_sha": "ffb40bcdb7c9"},
            source_location={"file_path": fpath, "start_line": sline, "end_line": eline, "source_commit_sha": "ffb40bcdb7c9"},
        )

    # Seed ONLY the tiny constructor chunk in Qdrant to reproduce the original bug
    ctor_text = "public Dashboard(String name) { this.name = name; }"
    emb = rag_env["embedder"].embed_documents([ctor_text])[0]
    rag_env["qdrant"].upsert_chunks(
        [
            VectorChunkRecord(
                chunk_id="c-dash-ctor",
                tenant_id=str(org.id),
                project_id=str(project.id),
                file_path=dash_path,
                language="java",
                dense_vector=emb.dense,
                sparse_vector=emb.sparse,
                extra_payload={
                    "document_id": "doc-dash",
                    "repository_id": str(repo.id),
                    "document_type": "code",
                    "start_line": 168,
                    "end_line": 170,
                    "source_commit_sha": "ffb40bcdb7c9",
                    "symbol_name": "Dashboard",
                    "qualified_name": "Dashboard.Dashboard",
                    "content": ctor_text,
                    "content_hash": hashlib.sha256(ctor_text.encode()).hexdigest(),
                },
            )
        ]
    )

    rag_env["state"]["groq_body"] = "Observed in [C1]: Dashboard is a JPA @Entity mapping table dashboard."
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Tell me the summary of the work in this file Dashboard.java"},
        format="json",
    )
    assert resp.status_code == 201
    prompt = rag_env["state"]["captured_requests"][0]["messages"][-1]["content"]
    # Class overview (parent_context) and getItems must be included alongside constructor, never EmbeddedDashboard
    assert "@Table(name = \"dashboard\")" in prompt
    assert "BaseMetadataObject" in prompt
    assert "getItems()" in prompt
    assert "getLayout()" in prompt
    assert "getEmbedded()" in prompt
    assert "EmbeddedDashboard" not in prompt or "public EmbeddedDashboard getEmbedded()" in prompt
    assert "private String provider;" not in prompt


@pytest.mark.django_db
def test_unindexed_bare_filename_fetches_from_github_ondemand(rag_env, monkeypatch, settings):
    """Asking about a bare filename not in MySQL uses GitHub filename search and ingests all chunks."""
    from core.ingestion.github_client import GitHubClient

    settings.GITHUB_ON_DEMAND_LOOKUP_ENABLED = True
    user = User.objects.create_user(email="ondemandfile@example.com", password="Password123!")
    org = Organization.objects.create(name="OD File Org", slug="od-file-org", owner=user)
    Membership.objects.create(organization=org, user=user, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="OD File Proj", created_by=user)

    Repository.objects.create(
        project=project,
        provider=RepositoryProvider.GITHUB,
        repository_url="https://github.com/acme/backend",
        repository_identifier="acme/backend",
        default_branch="main",
    )

    sample_java = (
        "package org.acme;\n\n"
        "public class RouteHelper {\n"
        "    public String normalizePath(String raw) {\n"
        "        return raw.trim();\n"
        "    }\n"
        "}\n"
    )
    import base64

    def gh_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/search/code":
            assert "filename:RouteHelper.java" in request.url.params.get("q", "")
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "path": "src/main/java/org/acme/RouteHelper.java",
                            "html_url": "https://github.com/acme/backend/blob/main/src/main/java/org/acme/RouteHelper.java",
                        }
                    ]
                },
            )
        if request.url.path == "/repos/acme/backend/contents/src/main/java/org/acme/RouteHelper.java":
            return httpx.Response(
                200,
                json={
                    "type": "file",
                    "encoding": "base64",
                    "content": base64.b64encode(sample_java.encode()).decode(),
                    "html_url": "https://github.com/acme/backend/blob/main/src/main/java/org/acme/RouteHelper.java",
                },
            )
        return httpx.Response(404, json={"message": "Not Found"})

    monkeypatch.setattr(
        "apps.assistant.services.github_ondemand_service._default_github_client",
        lambda token: GitHubClient(
            access_token=token,
            http_client=httpx.Client(transport=httpx.MockTransport(gh_handler)),
        ),
    )

    rag_env["state"]["groq_body"] = "Observed in [C1]: RouteHelper exposes normalizePath."
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Summarize RouteHelper.java"},
        format="json",
    )
    assert resp.status_code == 201
    prompt = rag_env["state"]["captured_requests"][0]["messages"][-1]["content"]
    assert "public class RouteHelper" in prompt
    assert "normalizePath" in prompt


@pytest.mark.django_db
def test_show_full_code_retrieves_complete_file_and_persists_across_followup(rag_env, monkeypatch, settings):
    """Asking for the code retrieves the entire unmodified file (even on follow-up) and persists code_snippets."""
    import base64
    from apps.knowledge_base.models import DocumentChunk
    from core.ingestion.github_client import GitHubClient

    settings.GITHUB_ON_DEMAND_LOOKUP_ENABLED = True
    user = User.objects.create_user(email="fullcode@example.com", password="Password123!")
    org = Organization.objects.create(name="Code Org", slug="code-org", owner=user)
    Membership.objects.create(organization=org, user=user, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="Code Proj", created_by=user)

    repo = Repository.objects.create(
        project=project,
        provider=RepositoryProvider.GITHUB,
        repository_url="https://github.com/acme/backend",
        repository_identifier="acme/backend",
        default_branch="master",
        latest_commit_sha="deadbeef1234",
        github_metadata={
            "description": "Large repo metadata " * 40,
            "contributors": [{"login": f"dev{i}", "type": "User", "contributions": 100 - i} for i in range(20)],
            "recent_pull_requests": [
                {"number": 100 + i, "title": f"PR {i}", "state": "open", "base_branch": "master", "head_branch": f"f{i}"}
                for i in range(5)
            ],
        },
    )

    dash_path = "dhis-2/dhis-api/src/main/java/org/hisp/dhis/dashboard/Dashboard.java"
    full_java = (
        "package org.hisp.dhis.dashboard;\n\n"
        "import jakarta.persistence.Entity;\n"
        "import org.hisp.dhis.layout.Layout;\n\n"
        "@Entity\n"
        "public class Dashboard {\n"
        "  private Layout layout;\n"
        "  public Dashboard(String name) {}\n"
        "  public Layout getLayout() { return layout; }\n"
        "}\n"
    )

    DocumentChunk.objects.create(
        project=project,
        repository=repo,
        chunk_id="c-dash-summary",
        document_type="code",
        language="java",
        file_path=dash_path,
        start_line=7,
        end_line=11,
        content="public class Dashboard { public Layout getLayout() { return layout; } }",
        content_hash=hashlib.sha256(b"dash-summary").hexdigest(),
        metadata={"chunk_role": "parent_context", "source_commit_sha": "deadbeef1234"},
        source_location={"file_path": dash_path, "start_line": 7, "end_line": 11, "source_commit_sha": "deadbeef1234"},
    )

    def gh_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == f"/repos/acme/backend/contents/{dash_path}":
            return httpx.Response(
                200,
                json={
                    "type": "file",
                    "encoding": "base64",
                    "content": base64.b64encode(full_java.encode()).decode(),
                    "html_url": f"https://github.com/acme/backend/blob/deadbeef1234/{dash_path}",
                },
            )
        return httpx.Response(404, json={"message": "Not Found"})

    monkeypatch.setattr(
        "apps.assistant.services.github_ondemand_service._default_github_client",
        lambda token: GitHubClient(
            access_token=token,
            http_client=httpx.Client(transport=httpx.MockTransport(gh_handler)),
        ),
    )

    client = APIClient()
    client.force_authenticate(user=user)

    # Turn 1: Summary request uses compact repo header so heavy contributor/PR metadata does not bloat prompt
    rag_env["state"]["groq_body"] = "Observed in [C1]: Dashboard exposes getLayout()."
    t1 = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Tell me the summary of Dashboard.java"},
        format="json",
    )
    assert t1.status_code == 201
    prompt1 = rag_env["state"]["captured_requests"][0]["messages"][-1]["content"]
    assert "Large repo metadata" not in prompt1
    assert t1.json()["assistant_message"]["code_snippets"] == []

    # Turn 2: Follow-up "Show me the full code" resolves Dashboard.java from Turn 1 and attaches all 11 lines
    conv_id = t1.json()["conversation"]["id"]
    rag_env["state"]["groq_body"] = "Here is the complete Dashboard.java source [C1]."
    t2 = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Show me the full code", "conversation_id": conv_id},
        format="json",
    )
    assert t2.status_code == 201
    snippets = t2.json()["assistant_message"]["code_snippets"]
    assert len(snippets) == 1
    assert snippets[0]["file_path"] == dash_path
    assert snippets[0]["source"] == "github"
    assert snippets[0]["truncated"] is False
    assert snippets[0]["line_count"] == 11
    assert "import jakarta.persistence.Entity;" in snippets[0]["content"]
    assert "public Layout getLayout()" in snippets[0]["content"]

    prompt2 = rag_env["state"]["captured_requests"][1]["messages"][-1]["content"]
    assert "Full Source Code Viewer Attached:" in prompt2

    # Reloading saved conversation preserves code_snippets cleanly
    detail = client.get(f"/api/assistant/projects/{project.id}/conversations/{conv_id}/")
    assert detail.status_code == 200
    assert detail.json()["messages"][-1]["code_snippets"][0]["file_path"] == dash_path


@pytest.mark.django_db
def test_conversation_context_carryover_and_exact_line_range_slice(rag_env, monkeypatch, settings):
    """Follow-up line-range questions reuse cached conversation code_snippets and prioritize exact lines."""
    import base64
    from apps.knowledge_base.models import DocumentChunk
    from core.ingestion.github_client import GitHubClient

    settings.GITHUB_ON_DEMAND_LOOKUP_ENABLED = True
    user = User.objects.create_user(email="lineslice@example.com", password="Password123!")
    org = Organization.objects.create(name="Slice Org", slug="slice-org", owner=user)
    Membership.objects.create(organization=org, user=user, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="Slice Proj", created_by=user)

    repo = Repository.objects.create(
        project=project,
        provider=RepositoryProvider.GITHUB,
        repository_url="https://github.com/acme/backend",
        repository_identifier="acme/backend",
        default_branch="master",
        latest_commit_sha="ffb40bcdb7c9",
    )

    dash_path = "dhis-2/dhis-api/src/main/java/org/hisp/dhis/dashboard/Dashboard.java"
    file_lines = [f"// filler line {i}" for i in range(1, 404)]
    file_lines[0] = "package org.hisp.dhis.dashboard;"
    file_lines[98] = "public class Dashboard {"
    # Place getHref() at exact lines 367..374 (0-based index 366..373)
    file_lines[366] = "  @Override"
    file_lines[367] = "  @JsonProperty(access = JsonProperty.Access.READ_ONLY)"
    file_lines[368] = "  public String getHref() {"
    file_lines[369] = "    return href;"
    file_lines[370] = "  }"
    file_lines[371] = "  // end getHref"
    file_lines[372] = "  // line 373"
    file_lines[373] = "  // line 374"
    full_java = "\n".join(file_lines) + "\n"

    DocumentChunk.objects.create(
        project=project,
        repository=repo,
        chunk_id="c-dash-top",
        document_type="code",
        language="java",
        file_path=dash_path,
        start_line=1,
        end_line=10,
        content="package org.hisp.dhis.dashboard;",
        content_hash=hashlib.sha256(b"top").hexdigest(),
        metadata={"chunk_role": "grouped_declarations", "source_commit_sha": "ffb40bcdb7c9"},
        source_location={"file_path": dash_path, "start_line": 1, "end_line": 10, "source_commit_sha": "ffb40bcdb7c9"},
    )

    gh_calls: list[str] = []

    def gh_handler(request: httpx.Request) -> httpx.Response:
        gh_calls.append(request.url.path)
        if request.url.path == f"/repos/acme/backend/contents/{dash_path}":
            return httpx.Response(
                200,
                json={
                    "type": "file",
                    "encoding": "base64",
                    "content": base64.b64encode(full_java.encode()).decode(),
                    "html_url": f"https://github.com/acme/backend/blob/ffb40bcdb7c9/{dash_path}",
                },
            )
        return httpx.Response(404, json={"message": "Not Found"})

    monkeypatch.setattr(
        "apps.assistant.services.github_ondemand_service._default_github_client",
        lambda token: GitHubClient(
            access_token=token,
            http_client=httpx.Client(transport=httpx.MockTransport(gh_handler)),
        ),
    )

    client = APIClient()
    client.force_authenticate(user=user)

    # Turn 1: Fetch full code of Dashboard.java
    rag_env["state"]["groq_body"] = "Attached full code for Dashboard.java [C1]."
    t1 = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Give me the code in Dashboard.java"},
        format="json",
    )
    assert t1.status_code == 201
    conv_id = t1.json()["conversation"]["id"]
    assert t1.json()["assistant_message"]["code_snippets"][0]["line_count"] == 403
    assert len(gh_calls) == 1

    # Turn 2: Follow-up requesting line 367 - 374 without repeating Dashboard.java (and zero extra GitHub calls)
    gh_calls.clear()
    rag_env["state"]["groq_body"] = "Observed in [C1]: getHref() is defined at lines 367-374."
    t2 = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Give me the code fron line no 367 - 374", "conversation_id": conv_id},
        format="json",
    )
    assert t2.status_code == 201
    assert gh_calls == []

    prompt2 = rag_env["state"]["captured_requests"][1]["messages"][-1]["content"]
    assert "368:   @JsonProperty(access = JsonProperty.Access.READ_ONLY)" in prompt2
    assert "369:   public String getHref() {" in prompt2
    assert "Active file in conversation:" in prompt2

    t2_snippets = t2.json()["assistant_message"]["code_snippets"]
    assert len(t2_snippets) == 1
    assert t2_snippets[0]["start_line"] == 367
    assert t2_snippets[0]["end_line"] == 374
    assert t2_snippets[0]["line_count"] == 8
    assert t2_snippets[0]["github_url"].endswith("#L367-L374")
    assert "public String getHref()" in t2_snippets[0]["content"]

    # Turn 3: Non-code anaphoric follow-up keeps Dashboard.java active
    rag_env["state"]["groq_body"] = "Observed in [C1]: getHref returns href."
    t3 = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "What does getHref in this file return?", "conversation_id": conv_id},
        format="json",
    )
    assert t3.status_code == 201
    prompt3 = rag_env["state"]["captured_requests"][2]["messages"][-1]["content"]
    assert f"Active file in conversation: {dash_path}" in prompt3

    # Turn 4: After Turn 2 saved a narrow 367-374 slice, asking "Show lines 99 - 101" still uses Turn 1's full 403-line cache
    gh_calls.clear()
    rag_env["state"]["groq_body"] = "Observed in [C1]: class Dashboard starts at line 99."
    t4 = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Show lines 99 - 101", "conversation_id": conv_id},
        format="json",
    )
    assert t4.status_code == 201
    assert gh_calls == []
    t4_snippets = t4.json()["assistant_message"]["code_snippets"]
    assert len(t4_snippets) == 1
    assert t4_snippets[0]["start_line"] == 99
    assert t4_snippets[0]["end_line"] == 101
    assert "public class Dashboard {" in t4_snippets[0]["content"]

    # Turn 5: Short non-anaphoric symbol follow-up ("What annotations are used?") carries file context,
    # whereas repo-wide query ("What languages are used?") does NOT hijack with Dashboard.java
    t5 = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "What annotations are used?", "conversation_id": conv_id},
        format="json",
    )
    assert t5.status_code == 201
    prompt5 = rag_env["state"]["captured_requests"][4]["messages"][-1]["content"]
    assert f"Active file in conversation: {dash_path}" in prompt5

    t6 = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "What languages are used?", "conversation_id": conv_id},
        format="json",
    )
    assert t6.status_code == 201
    prompt6 = rag_env["state"]["captured_requests"][5]["messages"][-1]["content"]
    assert "Active file in conversation:" not in prompt6


@pytest.mark.django_db
def test_pr_context_carryover_across_anaphoric_followup(rag_env):
    """Asking anaphoric follow-ups after a PR question carries Active PR context cleanly."""
    from apps.knowledge_base.models import DocumentChunk

    user = User.objects.create_user(email="prctx@example.com", password="Password123!")
    org = Organization.objects.create(name="PR Ctx Org", slug="pr-ctx-org", owner=user)
    Membership.objects.create(organization=org, user=user, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="PR Ctx Proj", created_by=user)

    repo = Repository.objects.create(
        project=project,
        provider=RepositoryProvider.GITHUB,
        repository_url="https://github.com/acme/backend",
        repository_identifier="acme/backend",
        default_branch="master",
    )

    pr_text = "PR #26573 fix route multipart duplication\nChanged Files: RouteService.java"
    emb = rag_env["embedder"].embed_documents([pr_text])[0]
    rag_env["qdrant"].upsert_chunks(
        [
            VectorChunkRecord(
                chunk_id="pr-26573-chunk",
                tenant_id=str(org.id),
                project_id=str(project.id),
                file_path="github/pulls/PR-26573.json",
                language="json",
                dense_vector=emb.dense,
                sparse_vector=emb.sparse,
                extra_payload={
                    "document_id": "pr-doc-26573",
                    "repository_id": str(repo.id),
                    "document_type": "pull_request",
                    "pr_number": "26573",
                    "start_line": 1,
                    "end_line": 10,
                    "content": pr_text,
                    "content_hash": hashlib.sha256(pr_text.encode()).hexdigest(),
                },
            )
        ]
    )

    client = APIClient()
    client.force_authenticate(user=user)

    rag_env["state"]["groq_body"] = "Observed in [C1]: PR #26573 modifies RouteService.java."
    t1 = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Summarize PR #26573"},
        format="json",
    )
    assert t1.status_code == 201
    conv_id = t1.json()["conversation"]["id"]

    t2 = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Which files did it change?", "conversation_id": conv_id},
        format="json",
    )
    assert t2.status_code == 201
    prompt2 = rag_env["state"]["captured_requests"][1]["messages"][-1]["content"]
    assert "Active PR in conversation: PR #26573" in prompt2


@pytest.mark.django_db
def test_project_chat_retries_when_reasoning_model_hits_empty_length_limit(monkeypatch, rag_env):
    """If Groq returns finish_reason='length' with empty content, RAG trims prompt and retries with reasoning_effort='low'."""
    import json as py_json

    user = User.objects.create_user(email="maxlen@example.com", password="Password123!")
    org = Organization.objects.create(name="MaxLen Org", slug="maxlen-org", owner=user)
    Membership.objects.create(organization=org, user=user, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="MaxLen Proj", created_by=user)

    big_chunk = "def validate():\n" + ("    pass\n" * 600)
    emb = rag_env["embedder"].embed_documents([big_chunk])[0]
    rag_env["qdrant"].upsert_chunks(
        [
            VectorChunkRecord(
                chunk_id="big-chunk-1",
                tenant_id=str(org.id),
                project_id=str(project.id),
                file_path="src/validate.py",
                language="python",
                dense_vector=emb.dense,
                sparse_vector=emb.sparse,
                extra_payload={
                    "document_id": "doc-big",
                    "repository_id": "",
                    "document_type": "code",
                    "start_line": 1,
                    "end_line": 601,
                    "content": big_chunk,
                    "content_hash": hashlib.sha256(big_chunk.encode()).hexdigest(),
                },
            )
        ]
    )

    attempts: list[dict] = []

    def groq_length_then_ok(request: httpx.Request) -> httpx.Response:
        req_json = py_json.loads(request.read().decode("utf-8"))
        attempts.append(req_json)
        if len(attempts) == 1:
            return httpx.Response(
                200,
                json={
                    "model": req_json["model"],
                    "choices": [{"message": {"role": "assistant", "content": ""}, "finish_reason": "length"}],
                    "usage": {"prompt_tokens": 3000, "completion_tokens": 2048, "total_tokens": 5048},
                },
            )
        return httpx.Response(
            200,
            json={
                "model": req_json["model"],
                "choices": [{"message": {"role": "assistant", "content": "Observed in [C1]: validate passes."}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1800, "completion_tokens": 60, "total_tokens": 1860},
            },
        )

    monkeypatch.setattr(
        "apps.assistant.services.rag_service.get_configured_llm_provider",
        lambda: GroqLLMProvider(
            api_key="gsk_test_key",
            base_url="https://api.groq.com/openai/v1",
            model="openai/gpt-oss-20b",
            reasoning_effort="medium",
            http_client=httpx.Client(transport=httpx.MockTransport(groq_length_then_ok)),
        ),
    )

    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Explain validate"},
        format="json",
    )
    assert resp.status_code == 201
    assert len(attempts) == 2
    assert attempts[0]["reasoning_effort"] == "medium"
    assert attempts[1]["reasoning_effort"] == "low"
    assert len(attempts[1]["messages"][-1]["content"]) < len(attempts[0]["messages"][-1]["content"])
    assert "Observed in [C1]" in resp.json()["assistant_message"]["content"]


@pytest.mark.django_db
def test_ondemand_per_file_commit_history_and_diff_across_followup(rag_env, monkeypatch, settings):
    """Per-file commit history questions resolve active file and fetch GitHub commits?path=... on demand."""
    from apps.knowledge_base.models import DocumentChunk
    from core.ingestion.github_client import GitHubClient

    settings.GITHUB_ON_DEMAND_LOOKUP_ENABLED = True
    user = User.objects.create_user(email="filehist@example.com", password="Password123!")
    org = Organization.objects.create(name="FileHist Org", slug="filehist-org", owner=user)
    Membership.objects.create(organization=org, user=user, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="FileHist Proj", created_by=user)

    repo = Repository.objects.create(
        project=project,
        provider=RepositoryProvider.GITHUB,
        repository_url="https://github.com/dhis2/dhis2-core",
        repository_identifier="dhis2/dhis2-core",
        default_branch="master",
        latest_commit_sha="ffb40bcdb7c9",
    )

    expr_path = "dhis-2/dhis-api/src/main/java/org/hisp/dhis/expression/Expression.java"
    DocumentChunk.objects.create(
        project=project,
        repository=repo,
        chunk_id="c-expr-1",
        document_type="code",
        language="java",
        file_path=expr_path,
        start_line=74,
        end_line=90,
        content="public class Expression { private String expression; }",
        content_hash=hashlib.sha256(b"expr").hexdigest(),
        metadata={"chunk_role": "parent_context", "source_commit_sha": "ffb40bcdb7c9"},
        source_location={"file_path": expr_path, "start_line": 74, "end_line": 90, "source_commit_sha": "ffb40bcdb7c9"},
    )

    gh_requests: list[tuple[str, str]] = []

    def gh_handler(request: httpx.Request) -> httpx.Response:
        gh_requests.append((request.url.path, str(request.url.params)))
        if request.url.path == "/repos/dhis2/dhis2-core/commits":
            assert request.url.params.get("path") == expr_path
            return httpx.Response(
                200,
                json=[
                    {
                        "sha": "9dfe53b779d7abcdef1234567890abcdef123456",
                        "html_url": "https://github.com/dhis2/dhis2-core/commit/9dfe53b779d7abcdef1234567890abcdef123456",
                        "author": {"login": "vietnguyen"},
                        "commit": {
                            "author": {"name": "Viet Nguyen", "date": "2026-11-11T19:14:11Z"},
                            "message": "chore: Expression annotation mapping (#25683)",
                        },
                    }
                ],
            )
        if request.url.path == "/repos/dhis2/dhis2-core/commits/9dfe53b779d7abcdef1234567890abcdef123456":
            return httpx.Response(
                200,
                json={
                    "sha": "9dfe53b779d7abcdef1234567890abcdef123456",
                    "html_url": "https://github.com/dhis2/dhis2-core/commit/9dfe53b779d7abcdef1234567890abcdef123456",
                    "author": {"login": "vietnguyen"},
                    "commit": {
                        "author": {"name": "Viet Nguyen", "date": "2026-11-11T19:14:11Z"},
                        "committer": {"name": "Viet Nguyen", "date": "2026-11-11T19:14:11Z"},
                        "message": "chore: Expression annotation mapping (#25683)",
                    },
                    "files": [
                        {
                            "filename": expr_path,
                            "status": "modified",
                            "additions": 2,
                            "deletions": 1,
                            "patch": "@@ -46,1 +46,2 @@\n+@Enumerated(EnumType.STRING)\n private MissingValueStrategy missingValueStrategy;",
                        }
                    ],
                },
            )
        return httpx.Response(404, json={"message": "Not Found"})

    monkeypatch.setattr(
        "apps.assistant.services.github_ondemand_service._default_github_client",
        lambda token: GitHubClient(
            access_token=token,
            http_client=httpx.Client(transport=httpx.MockTransport(gh_handler)),
        ),
    )

    client = APIClient()
    client.force_authenticate(user=user)

    # Turn 1: Summary of Expression.java
    rag_env["state"]["groq_body"] = "Observed in [C1]: Expression is a JPA entity."
    t1 = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Summarize Expression.java"},
        format="json",
    )
    assert t1.status_code == 201
    conv_id = t1.json()["conversation"]["id"]
    assert gh_requests == []

    # Turn 2: Follow-up "when was the last commit in that file" resolves Expression.java and queries commits?path=...
    rag_env["state"]["groq_body"] = (
        "The last commit on Expression.java was 9dfe53b779d7 on 2026-11-11T19:14:11Z by Viet Nguyen."
    )
    t2 = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "when was the last commit in that file", "conversation_id": conv_id},
        format="json",
    )
    assert t2.status_code == 201
    assert any(path == "/repos/dhis2/dhis2-core/commits" for path, _ in gh_requests)
    prompt2 = rag_env["state"]["captured_requests"][1]["messages"][-1]["content"]
    assert "9dfe53b779d7" in prompt2
    assert "2026-11-11T19:14:11Z" in prompt2
    assert "Viet Nguyen" in prompt2
    assert "chore: Expression annotation mapping (#25683)" in prompt2

    # Turn 3: Asking what changed in the last commit on Expression.java fetches & caches the commit diff
    gh_requests.clear()
    rag_env["state"]["groq_body"] = "Observed in [C1]: Added @Enumerated(EnumType.STRING)."
    t3 = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "what changed in the last commit on Expression.java", "conversation_id": conv_id},
        format="json",
    )
    assert t3.status_code == 201
    assert any("9dfe53b779d7" in path for path, _ in gh_requests)
    prompt3 = rag_env["state"]["captured_requests"][2]["messages"][-1]["content"]
    assert "@Enumerated(EnumType.STRING)" in prompt3
