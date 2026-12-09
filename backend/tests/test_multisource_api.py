"""Phase 8 API integration tests for Jira, PR, Commit, PDF, OpenAPI, permissions, deduplication, and cross-source RAG."""

import base64
import json

import httpx
import pytest
from django.contrib.auth import get_user_model
from qdrant_client import QdrantClient
from rest_framework.test import APIClient

from apps.knowledge_base.models import DocumentChunk, ExternalSourceDocument
from apps.knowledge_base.services.embedding_service import EmbeddingService
from apps.knowledge_base.services.qdrant_service import QdrantService
from apps.knowledge_base.services.sparse_encoder import CodeAwareSparseEncoder
from apps.organizations.models import Membership, Organization, OrganizationRole
from apps.projects.models import Project
from core.rag.groq_adapter import GroqLLMProvider
from tests.test_multisource_parsing_chunking import _build_real_pdf_bytes

User = get_user_model()


class MultiSourceDeterministicEmbedder:
    """Deterministic test dense provider mapping domain concepts cleanly for unit/API tests."""

    def __init__(self, dim: int = 1024) -> None:
        self.dim = dim
        self.provider_name = "cloudflare"
        self.model_name = "@cf/baai/bge-m3"
        self.batch_size = 16

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            vec = [0.02] * self.dim
            low = text.lower()
            if "checkout" in low or "payment" in low or "orders" in low or "idempotency" in low:
                vec[0] = 1.0
            if "jira" in low or "proj-401" in low or "bug" in low:
                vec[1] = 1.0
            if "secret" in low or "incident" in low or "restricted" in low:
                vec[2] = 1.0
            vectors.append(vec)
        return vectors

    def embed_query(self, query: str) -> list[float]:
        return self.embed_texts([query])[0]


@pytest.fixture
def multisource_env(monkeypatch, settings, tmp_path):
    settings.LOCAL_STORAGE_ROOT = tmp_path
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
        dense_provider=MultiSourceDeterministicEmbedder(),
        sparse_encoder=CodeAwareSparseEncoder(),
    )

    def groq_handler(request: httpx.Request) -> httpx.Response:
        req = json.loads(request.read().decode("utf-8"))
        user_msg = req["messages"][-1]["content"]
        return httpx.Response(
            200,
            json={
                "model": req["model"],
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": (
                                "Observed across [C1] and [C2]: checkout idempotency is defined in OpenAPI "
                                "and tracked in Jira/PR records."
                            ),
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 110, "completion_tokens": 22, "total_tokens": 132},
            },
        )

    monkeypatch.setattr(
        "apps.knowledge_base.services.indexing_service.get_embedding_service",
        lambda: embedder,
    )
    monkeypatch.setattr(
        "apps.knowledge_base.services.indexing_service.get_qdrant_service",
        lambda: qdrant,
    )
    monkeypatch.setattr(
        "apps.knowledge_base.services.hybrid_search_service.get_embedding_service",
        lambda: embedder,
    )
    monkeypatch.setattr(
        "apps.knowledge_base.services.hybrid_search_service.get_qdrant_service",
        lambda: qdrant,
    )
    monkeypatch.setattr(
        "apps.assistant.services.rag_service.get_configured_llm_provider",
        lambda: GroqLLMProvider(
            api_key="gsk_test",
            base_url="https://api.groq.com/openai/v1",
            model="openai/gpt-oss-20b",
            http_client=httpx.Client(transport=httpx.MockTransport(groq_handler)),
        ),
    )
    return {"qdrant": qdrant, "embedder": embedder}


@pytest.mark.django_db
def test_jira_pr_commit_pdf_openapi_ingestion_dedup_permissions_and_cross_source_rag(
    multisource_env,
):
    owner = User.objects.create_user(email="owner8@example.com", password="Password123!")
    viewer = User.objects.create_user(email="viewer8@example.com", password="Password123!")
    org = Organization.objects.create(name="Phase8 Org", slug="phase8-org", owner=owner)
    Membership.objects.create(organization=org, user=owner, role=OrganizationRole.OWNER)
    Membership.objects.create(organization=org, user=viewer, role=OrganizationRole.VIEWER)
    project = Project.objects.create(organization=org, name="Checkout Platform", created_by=owner)

    owner_api = APIClient()
    owner_api.force_authenticate(user=owner)
    viewer_api = APIClient()
    viewer_api.force_authenticate(user=viewer)

    # 1. Ingest OpenAPI YAML spec (auto_index=True)
    openapi_resp = owner_api.post(
        f"/api/knowledge-base/projects/{project.id}/sources/ingest/",
        {
            "source_type": "openapi",
            "external_id": "checkout-api-v1",
            "file_path": "api/checkout.yaml",
            "source_url": "https://api.example.com/docs",
            "version": "1.2.0",
            "auto_index": True,
            "content": (
                "openapi: 3.0.3\n"
                "info:\n  title: Checkout API\n  version: 1.2.0\n"
                "paths:\n"
                "  /v1/checkout:\n"
                "    post:\n"
                "      operationId: processCheckout\n"
                "      summary: Execute payment checkout with idempotency key\n"
                "      responses:\n        '200':\n          description: Payment succeeded\n"
            ),
        },
        format="json",
    )
    assert openapi_resp.status_code == 201, openapi_resp.content
    assert openapi_resp.json()["duplicate"] is False
    assert openapi_resp.json()["indexed_count"] >= 1

    # 2. Ingest Jira issue (public to project)
    jira_resp = owner_api.post(
        f"/api/knowledge-base/projects/{project.id}/sources/ingest/",
        {
            "source_type": "jira_issue",
            "external_id": "PROJ-401",
            "source_url": "https://jira.example.com/browse/PROJ-401",
            "auto_index": True,
            "record": {
                "key": "PROJ-401",
                "fields": {
                    "summary": "Enforce idempotency key during payment checkout",
                    "description": "Prevent double charges when checkout retries.",
                    "status": {"name": "In Progress"},
                    "priority": {"name": "High"},
                    "created": "2026-10-01T10:00:00Z",
                    "updated": "2026-10-02T12:00:00Z",
                    "comment": {
                        "comments": [
                            {"id": "c1", "author": {"displayName": "Alice"}, "body": "Verify OpenAPI /v1/checkout schema."}
                        ]
                    },
                },
            },
        },
        format="json",
    )
    assert jira_resp.status_code == 201
    assert jira_resp.json()["chunks_count"] == 2  # overview + 1 comment

    # 3. Ingest Pull Request
    pr_resp = owner_api.post(
        f"/api/knowledge-base/projects/{project.id}/sources/ingest/",
        {
            "source_type": "pull_request",
            "external_id": "PR-88",
            "auto_index": True,
            "record": {
                "number": 88,
                "title": "Add idempotency header check to checkout",
                "state": "merged",
                "html_url": "https://github.com/acme/checkout/pull/88",
                "base": {"ref": "main"},
                "head": {"ref": "feat/idempotency"},
                "merge_commit_sha": "deadbeef123456",
                "changed_files": [
                    {
                        "filename": "src/checkout.py",
                        "status": "modified",
                        "patch": "+def validate_idempotency(key): return bool(key)",
                    }
                ],
                "review_comments": [{"author": "Bob", "body": "Looks solid."}],
            },
        },
        format="json",
    )
    assert pr_resp.status_code == 201
    assert pr_resp.json()["chunks_count"] >= 2

    # 4. Ingest Commit record
    commit_resp = owner_api.post(
        f"/api/knowledge-base/projects/{project.id}/sources/ingest/",
        {
            "source_type": "commit",
            "external_id": "deadbeef123456",
            "auto_index": True,
            "record": {
                "sha": "deadbeef123456",
                "html_url": "https://github.com/acme/checkout/commit/deadbeef123456",
                "commit": {
                    "message": "Enforce checkout idempotency key validation",
                    "author": {"name": "Alice", "date": "2026-10-03T09:00:00Z"},
                },
                "files": [{"filename": "src/checkout.py", "patch": "+check_key()"}],
            },
        },
        format="json",
    )
    assert commit_resp.status_code == 201

    # 5. Ingest PDF via base64 + duplicate content detection
    pdf_bytes = _build_real_pdf_bytes(
        [["Checkout Runbook", "Step 1: Verify payment idempotency token."]],
        title="Checkout Runbook",
    )
    pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")
    pdf_resp = owner_api.post(
        f"/api/knowledge-base/projects/{project.id}/sources/ingest/",
        {
            "source_type": "pdf",
            "external_id": "runbook-v1",
            "file_path": "docs/runbook.pdf",
            "content_base64": pdf_b64,
            "auto_index": True,
        },
        format="json",
    )
    assert pdf_resp.status_code == 201

    # Submitting exact same PDF under another external_id detects duplicate content
    dup_pdf_resp = owner_api.post(
        f"/api/knowledge-base/projects/{project.id}/sources/ingest/",
        {
            "source_type": "pdf",
            "external_id": "runbook-copy",
            "file_path": "docs/runbook-copy.pdf",
            "content_base64": pdf_b64,
        },
        format="json",
    )
    assert dup_pdf_resp.status_code == 200
    assert dup_pdf_resp.json()["duplicate"] is True
    assert dup_pdf_resp.json()["ingestion_status"] == "duplicate_content"

    # 6. Restricted Jira issue visible ONLY to owner/admin, hidden from viewer
    restricted_resp = owner_api.post(
        f"/api/knowledge-base/projects/{project.id}/sources/ingest/",
        {
            "source_type": "jira_issue",
            "external_id": "SEC-999",
            "auto_index": True,
            "permissions": {"visibility": "restricted", "allowed_roles": ["owner", "admin"]},
            "record": {
                "key": "SEC-999",
                "fields": {
                    "summary": "Restricted incident response secret key rotation",
                    "description": "Confidential incident mitigation steps.",
                    "status": {"name": "Open"},
                },
            },
        },
        format="json",
    )
    assert restricted_resp.status_code == 201

    # Viewer cannot ingest sources (403)
    assert (
        viewer_api.post(
            f"/api/knowledge-base/projects/{project.id}/sources/ingest/",
            {"source_type": "markdown", "external_id": "m1", "content": "# Hi"},
            format="json",
        ).status_code
        == 403
    )

    # Viewer listing excludes SEC-999 while Owner sees all 6 sources
    owner_list = owner_api.get(f"/api/knowledge-base/projects/{project.id}/sources/").json()["sources"]
    viewer_list = viewer_api.get(f"/api/knowledge-base/projects/{project.id}/sources/").json()["sources"]
    assert {s["external_id"] for s in owner_list} == {
        "checkout-api-v1",
        "PROJ-401",
        "PR-88",
        "deadbeef123456",
        "runbook-v1",
        "SEC-999",
    }
    assert "SEC-999" not in {s["external_id"] for s in viewer_list}

    # 7. Cross-source Qdrant retrieval returns OpenAPI + Jira + PR + Commit + PDF from single collection
    cross_search = owner_api.post(
        f"/api/knowledge-base/projects/{project.id}/search/",
        {"query": "payment checkout idempotency", "mode": "hybrid", "limit": 20},
        format="json",
    )
    assert cross_search.status_code == 200
    found_doc_types = {h["payload"]["document_type"] for h in cross_search.json()["results"]}
    assert {"api_spec", "jira_issue", "pull_request", "commit", "documentation"}.issubset(
        found_doc_types
    )

    # Restricted source permission check during search: Viewer must NEVER see SEC-999
    viewer_secret_search = viewer_api.post(
        f"/api/knowledge-base/projects/{project.id}/search/",
        {"query": "restricted incident secret key rotation", "mode": "hybrid", "limit": 10},
        format="json",
    )
    assert viewer_secret_search.status_code == 200
    assert all(
        h["payload"].get("issue_key") != "SEC-999"
        for h in viewer_secret_search.json()["results"]
    )

    # Owner CAN retrieve SEC-999
    owner_secret_search = owner_api.post(
        f"/api/knowledge-base/projects/{project.id}/search/",
        {"query": "restricted incident secret key rotation", "mode": "hybrid", "limit": 10},
        format="json",
    )
    assert any(
        h["payload"].get("issue_key") == "SEC-999"
        for h in owner_secret_search.json()["results"]
    )

    # 8. Cross-source RAG chat returns multi-source citations including endpoint, issue_key, etc.
    chat_resp = owner_api.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "How is payment checkout idempotency designed and tracked?"},
        format="json",
    )
    assert chat_resp.status_code == 201
    citations = chat_resp.json()["assistant_message"]["citations"]
    assert len(citations) >= 2
    assert any(c.get("source_type") in {"openapi", "jira_issue", "pull_request", "pdf", "commit"} for c in citations)

    # Delete a source and confirm DB + Qdrant cleanup
    proj_401_id = next(s["id"] for s in owner_list if s["external_id"] == "PROJ-401")
    del_resp = owner_api.delete(
        f"/api/knowledge-base/projects/{project.id}/sources/{proj_401_id}/"
    )
    assert del_resp.status_code == 200
    assert ExternalSourceDocument.objects.filter(id=proj_401_id).count() == 0
    assert DocumentChunk.objects.filter(external_source_id=proj_401_id).count() == 0
