"""Phase 10 regression tests for audit logging, pipeline tracking, incremental caching, monitoring, and security."""

import json

import httpx
import pytest
from django.contrib.auth import get_user_model
from qdrant_client import QdrantClient
from rest_framework.test import APIClient

from apps.knowledge_base.services.cloudflare_provider import EmbeddingAPIError
from apps.knowledge_base.services.embedding_service import EmbeddingService
from apps.knowledge_base.services.qdrant_service import QdrantService
from apps.knowledge_base.services.sparse_encoder import CodeAwareSparseEncoder
from apps.operations.models import AuditLog, AuditOutcome, PipelineRun, PipelineStage, PipelineStatus
from apps.operations.services.monitoring_service import METRICS_COLLECTOR
from apps.organizations.models import Membership, Organization, OrganizationRole
from apps.projects.models import Project
from core.ingestion.github_client import GitHubClient
from core.rag.groq_adapter import GroqLLMProvider

User = get_user_model()


class DeterministicPhase10Embedder:
    provider_name = "cloudflare"
    model_name = "@cf/baai/bge-m3"
    batch_size = 16

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if self.fail:
            raise EmbeddingAPIError("Simulated Cloudflare outage")
        return [[0.5] + [0.01] * 1023 for _ in texts]

    def embed_query(self, query: str) -> list[float]:
        return self.embed_texts([query])[0]


def _make_repo_client_factory():
    def _factory(access_token: str | None) -> GitHubClient:
        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/repos/acme/ops-sample":
                return httpx.Response(
                    200,
                    json={
                        "full_name": "acme/ops-sample",
                        "html_url": "https://github.com/acme/ops-sample",
                        "default_branch": "main",
                        "private": False,
                    },
                )
            if path == "/repos/acme/ops-sample/branches/main":
                return httpx.Response(200, json={"commit": {"sha": "commit-ops-1"}})
            if path == "/repos/acme/ops-sample/git/trees/commit-ops-1":
                return httpx.Response(
                    200,
                    json={
                        "truncated": False,
                        "tree": [
                            {"type": "blob", "path": "app.py", "sha": "blob-1", "size": 32},
                        ],
                    },
                )
            if path == "/repos/acme/ops-sample/git/blobs/blob-1":
                import base64

                return httpx.Response(
                    200,
                    json={
                        "encoding": "base64",
                        "content": base64.b64encode(b"def ping():\n    return 'pong'\n").decode("ascii"),
                    },
                )
            return httpx.Response(404, json={"message": "Not Found"})

        return GitHubClient(
            access_token=access_token,
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )

    return _factory


@pytest.mark.django_db
def test_phase10_audit_logs_pipeline_runs_incremental_skip_and_monitoring(
    monkeypatch, settings, tmp_path
):
    settings.LOCAL_STORAGE_ROOT = tmp_path
    METRICS_COLLECTOR.reset()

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
        dense_provider=DeterministicPhase10Embedder(),
        sparse_encoder=CodeAwareSparseEncoder(),
    )

    monkeypatch.setattr(
        "apps.ingestion.services.ingestion_service._default_github_client",
        _make_repo_client_factory(),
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
        "apps.knowledge_base.services.qdrant_service.get_qdrant_service",
        lambda: qdrant,
    )

    owner = User.objects.create_user(email="ops_owner@example.com", password="Password123!")
    viewer = User.objects.create_user(email="ops_viewer@example.com", password="Password123!")
    org = Organization.objects.create(name="Ops Org", slug="ops-org", owner=owner)
    Membership.objects.create(organization=org, user=owner, role=OrganizationRole.OWNER)
    Membership.objects.create(organization=org, user=viewer, role=OrganizationRole.VIEWER)
    project = Project.objects.create(organization=org, name="Ops Project", created_by=owner)

    anon = APIClient()
    liveness = anon.get("/api/ops/health/")
    assert liveness.status_code == 200
    assert "X-Request-ID" in liveness.headers

    # Failed login generates an audit log without leaking password
    bad_login = anon.post(
        "/api/auth/login/",
        {"email": owner.email, "password": "WrongPassword!"},
        format="json",
    )
    assert bad_login.status_code == 401
    failed_audit = AuditLog.objects.filter(action="auth.login_failed").first()
    assert failed_audit is not None
    assert failed_audit.outcome == AuditOutcome.DENIED
    assert "WrongPassword!" not in json.dumps(failed_audit.details)

    owner_api = APIClient()
    owner_api.force_authenticate(user=owner)
    viewer_api = APIClient()
    viewer_api.force_authenticate(user=viewer)

    # Readiness check hides backend secret keys
    readiness = owner_api.get("/api/ops/readiness/")
    assert readiness.status_code == 200
    assert readiness.json()["database"]["ok"] is True
    assert readiness.json()["storage"]["ok"] is True
    body_dump = json.dumps(readiness.json())
    assert "GROQ_API_KEY" not in body_dump

    # Connect repo & run first index (populates ingestion, parsing, chunking, indexing runs)
    repo_id = owner_api.post(
        f"/api/projects/{project.id}/repositories/",
        {"repository_url": "https://github.com/acme/ops-sample"},
        format="json",
    ).json()["repository"]["id"]
    first_index = owner_api.post(f"/api/knowledge-base/repositories/{repo_id}/index/")
    assert first_index.status_code == 200
    assert first_index.json()["indexed_count"] >= 1

    # Re-running chunk & index incrementally skips unchanged docs & chunks cleanly
    second_chunk = owner_api.post(f"/api/knowledge-base/repositories/{repo_id}/chunk/")
    assert second_chunk.status_code == 200
    latest_chunk_run = PipelineRun.objects.filter(
        project=project, stage=PipelineStage.CHUNKING
    ).first()
    assert latest_chunk_run.status == PipelineStatus.COMPLETED
    assert latest_chunk_run.items_skipped >= 1
    assert latest_chunk_run.items_processed == 0

    second_index = owner_api.post(f"/api/knowledge-base/repositories/{repo_id}/index/")
    assert second_index.status_code == 200
    assert second_index.json()["indexed_count"] == 0
    assert second_index.json()["skipped_count"] >= 1

    # Build knowledge graph & verify PipelineRun + AuditLog
    assert owner_api.post(f"/api/graph/projects/{project.id}/build/").status_code == 200

    # Denied access by Viewer to org audit logs creates a security.access_denied audit record
    denied_audit_resp = viewer_api.get(f"/api/ops/organizations/{org.id}/audit-logs/")
    assert denied_audit_resp.status_code == 403
    assert AuditLog.objects.filter(action="security.access_denied", outcome=AuditOutcome.DENIED).exists()

    # Owner can view organization audit logs & project pipeline runs
    org_logs = owner_api.get(f"/api/ops/organizations/{org.id}/audit-logs/").json()["logs"]
    actions = {entry["action"] for entry in org_logs}
    assert {"repo.synced", "indexing.completed", "graph.built"}.issubset(actions)

    runs = viewer_api.get(f"/api/ops/projects/{project.id}/pipeline-runs/").json()["runs"]
    assert {"ingestion", "parsing", "chunking", "indexing", "graph_build"}.issubset(
        {r["stage"] for r in runs}
    )

    # Seed project AI assistant chat + repo-linked external source before disconnect
    from apps.assistant.models import ChatMessage, Conversation
    from apps.knowledge_base.models import ExternalSourceDocument, ExternalSourceType

    conv = Conversation.objects.create(project=project, user=owner, title="Repo chat")
    ChatMessage.objects.create(conversation=conv, role="user", content="Explain auth")
    ext_doc = ExternalSourceDocument.objects.create(
        project=project,
        repository_id=repo_id,
        source_type=ExternalSourceType.COMMIT,
        external_id="commit:abc",
        title="Commit abc",
        file_path="commits/abc",
        language="text",
        document_type="commit",
        content_hash="abc123",
    )

    # Disconnecting repository cleans up Qdrant vectors, AI assistant chat data, external source docs, & writes audit log
    del_repo = owner_api.delete(f"/api/repositories/{repo_id}/")
    assert del_repo.status_code == 200
    assert AuditLog.objects.filter(action="repo.deleted", project=project).exists()
    assert not Conversation.objects.filter(project=project).exists()
    assert not ChatMessage.objects.filter(conversation_id=conv.id).exists()
    assert not ExternalSourceDocument.objects.filter(pk=ext_doc.id).exists()

    # Failure tracking: simulate embedding outage and confirm FAILED PipelineRun persists
    failing_embedder = EmbeddingService(
        dense_provider=DeterministicPhase10Embedder(fail=True),
        sparse_encoder=CodeAwareSparseEncoder(),
    )
    monkeypatch.setattr(
        "apps.knowledge_base.services.indexing_service.get_embedding_service",
        lambda: failing_embedder,
    )
    repo2_id = owner_api.post(
        f"/api/projects/{project.id}/repositories/",
        {"repository_url": "https://github.com/acme/ops-sample"},
        format="json",
    ).json()["repository"]["id"]
    fail_resp = owner_api.post(f"/api/knowledge-base/repositories/{repo2_id}/index/")
    assert fail_resp.status_code == 502
    failed_run = PipelineRun.objects.filter(
        project=project, stage=PipelineStage.INDEXING, status=PipelineStatus.FAILED
    ).first()
    assert failed_run is not None
    assert "Simulated Cloudflare outage" in failed_run.error_message

    # Metrics endpoint tracks total requests, 4xx/5xx error rate, and latency percentiles
    metrics = owner_api.get("/api/ops/metrics/").json()
    assert metrics["total_requests"] >= 8
    assert metrics["error_4xx"] >= 2
    assert metrics["error_5xx"] >= 1
    assert metrics["latency_ms"]["p95"] >= 0.0
