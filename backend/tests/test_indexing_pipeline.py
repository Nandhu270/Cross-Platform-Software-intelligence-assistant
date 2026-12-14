"""Phase 6 tests for end-to-end chunk embedding, Qdrant indexing, recovery, and filtering."""

import base64
import json

import httpx
import pytest
from django.contrib.auth import get_user_model
from qdrant_client import QdrantClient
from rest_framework.test import APIClient

from apps.knowledge_base.models import IndexingStatus, VectorIndexEntry
from apps.knowledge_base.services.cloudflare_provider import (
    CloudflareBgeM3Provider,
    EmbeddingError,
)
from apps.knowledge_base.services.embedding_service import EmbeddingService
from apps.knowledge_base.services.qdrant_service import QdrantConfigError, QdrantService
from apps.organizations.models import OrganizationRole
from core.ingestion.github_client import GitHubClient

User = get_user_model()


def _mock_github_factory(state: dict):
    def _factory(access_token: str | None) -> GitHubClient:
        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            repo_data = state["repo"]
            if path == "/repos/acme/indexed":
                return httpx.Response(
                    200,
                    json={
                        "full_name": "acme/indexed",
                        "html_url": "https://github.com/acme/indexed",
                        "default_branch": "main",
                        "private": False,
                    },
                )
            if path == "/repos/acme/indexed/branches/main":
                return httpx.Response(200, json={"commit": {"sha": repo_data["commit_sha"]}})
            if path == "/repos/acme/indexed/git/trees/" + repo_data["commit_sha"]:
                return httpx.Response(
                    200,
                    json={
                        "truncated": False,
                        "tree": [
                            {
                                "type": "blob",
                                "path": f["path"],
                                "sha": f["sha"],
                                "size": len(f["content"]),
                            }
                            for f in repo_data["files"]
                        ],
                    },
                )
            for f in repo_data["files"]:
                if path == f"/repos/acme/indexed/git/blobs/{f['sha']}":
                    return httpx.Response(
                        200,
                        json={
                            "encoding": "base64",
                            "content": base64.b64encode(f["content"]).decode("ascii"),
                        },
                    )
            return httpx.Response(404, json={"message": "Not Found"})

        return GitHubClient(
            access_token=access_token,
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )

    return _factory


def _keyword_dense(text: str, dim: int = 1024) -> list[float]:
    vec = [0.0] * dim
    lower = text.lower()
    vec[0] = 0.9 if "auth" in lower or "login" in lower or "token" in lower else 0.1
    vec[1] = 0.9 if "readme" in lower or "overview" in lower else 0.1
    vec[2] = 0.5
    return vec


def test_embedding_input_validation_and_collection_setup():
    provider = CloudflareBgeM3Provider(account_id="acct", api_key="key")
    with pytest.raises(EmbeddingError):
        provider.embed_texts([""])

    with pytest.raises(EmbeddingError):
        provider.embed_texts(["x" * 40000])

    mem_client = QdrantClient(":memory:")
    qdrant = QdrantService(collection_name="gridlink", client=mem_client)

    with pytest.raises(QdrantConfigError):
        qdrant.ensure_collection(allow_create=False)

    created = qdrant.ensure_collection(allow_create=True)
    assert created["ok"] is True
    assert created["created"] is True
    assert mem_client.collection_exists("gridlink") is True


@pytest.mark.django_db
def test_repository_indexing_pipeline_filtering_idempotency_deletion_and_recovery(
    monkeypatch, settings, tmp_path
):
    settings.LOCAL_STORAGE_ROOT = tmp_path

    repo_state = {
        "repo": {
            "commit_sha": "sha-100",
            "files": [
                {
                    "path": "src/auth.py",
                    "sha": "b1",
                    "content": (
                        b"def verify_login_token(token):\n"
                        b"    return bool(token)\n\n"
                        b"def refresh_session(cookie):\n"
                        b"    return cookie\n"
                    ),
                },
                {
                    "path": "README.md",
                    "sha": "b2",
                    "content": b"# Overview\n\nAuthentication architecture guide.\n",
                },
            ],
        }
    }
    monkeypatch.setattr(
        "apps.ingestion.services.ingestion_service._default_github_client",
        _mock_github_factory(repo_state),
    )

    mem_client = QdrantClient(":memory:")
    qdrant = QdrantService(collection_name="gridlink", client=mem_client)
    qdrant.ensure_collection(allow_create=True)

    fail_state = {"fail_cf": True}
    batch_sizes_seen: list[int] = []

    def cf_handler(request: httpx.Request) -> httpx.Response:
        if fail_state["fail_cf"]:
            return httpx.Response(503, json={"success": False, "errors": [{"message": "Down"}]})
        texts = json.loads(request.read())["text"]
        batch_sizes_seen.append(len(texts))
        return httpx.Response(
            200,
            json={
                "success": True,
                "result": {"data": [_keyword_dense(t) for t in texts]},
            },
        )

    embedder = EmbeddingService(
        dense_provider=CloudflareBgeM3Provider(
            account_id="acct",
            api_key="key",
            batch_size=2,
            http_client=httpx.Client(transport=httpx.MockTransport(cf_handler)),
        )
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

    owner = User.objects.create_user(
        email="owner@example.com", password="StrongPassword!2026", full_name="Owner"
    )
    viewer = User.objects.create_user(
        email="viewer@example.com", password="StrongPassword!2026", full_name="Viewer"
    )
    outsider = User.objects.create_user(
        email="outsider@example.com", password="StrongPassword!2026", full_name="Outsider"
    )

    owner_api = APIClient()
    owner_api.force_authenticate(user=owner)
    org_id = owner_api.post(
        "/api/organizations/", {"name": "Vector Org"}, format="json"
    ).json()["organization"]["id"]
    owner_api.post(
        f"/api/organizations/{org_id}/members/",
        {"email": viewer.email, "role": OrganizationRole.VIEWER},
        format="json",
    )
    proj_id = owner_api.post(
        f"/api/organizations/{org_id}/projects/", {"name": "Vector Proj"}, format="json"
    ).json()["project"]["id"]

    repo_id = owner_api.post(
        f"/api/projects/{proj_id}/repositories/",
        {"repository_url": "https://github.com/acme/indexed"},
        format="json",
    ).json()["repository"]["id"]

    # 1. Failure handling & status tracking: provider fails -> returns 502 and records FAILED
    fail_resp = owner_api.post(f"/api/knowledge-base/repositories/{repo_id}/index/")
    assert fail_resp.status_code == 502

    status_resp = owner_api.get(f"/api/knowledge-base/repositories/{repo_id}/index-status/")
    assert status_resp.status_code == 200
    assert status_resp.json()["failed_count"] >= 1
    assert status_resp.json()["indexed_count"] == 0

    # 2. Failure recovery: provider recovers -> re-running index succeeds in batches of 2 and clears failed status
    from apps.ingestion.models import ConnectionStatus, Repository

    Repository.objects.filter(pk=repo_id).update(
        connection_status=ConnectionStatus.FAILED, last_error="Previous error"
    )
    fail_state["fail_cf"] = False
    ok_resp = owner_api.post(f"/api/knowledge-base/repositories/{repo_id}/index/")
    assert ok_resp.status_code == 200
    body = ok_resp.json()
    assert body["indexed_count"] == 3
    assert body["failed_count"] == 0
    assert batch_sizes_seen == [2, 1]
    refreshed_repo = Repository.objects.get(pk=repo_id)
    assert refreshed_repo.connection_status == ConnectionStatus.SYNCED
    assert refreshed_repo.last_error == ""

    # Every indexed entry traces back to source document and file location
    for entry in body["entries"]:
        assert entry["indexing_status"] == IndexingStatus.INDEXED
        assert entry["document_id"]
        assert entry["source_location"]["file_path"] in {"src/auth.py", "README.md"}
        assert entry["source_location"]["source_commit_sha"] == "sha-100"

    # 3. Duplicate / idempotent re-run skips unchanged chunks and index-status aggregates multi-chunk counts accurately
    rerun_resp = owner_api.post(f"/api/knowledge-base/repositories/{repo_id}/index/")
    assert rerun_resp.status_code == 200
    assert rerun_resp.json()["indexed_count"] == 0
    assert rerun_resp.json()["skipped_count"] == 3
    agg_status = owner_api.get(f"/api/knowledge-base/repositories/{repo_id}/index-status/")
    assert agg_status.status_code == 200
    assert agg_status.json()["indexed_count"] == 3
    assert agg_status.json()["total_entries"] == 3

    # 4. Metadata filtering & RBAC on search
    viewer_api = APIClient()
    viewer_api.force_authenticate(user=viewer)
    py_search = viewer_api.post(
        f"/api/knowledge-base/projects/{proj_id}/search/",
        {"query": "verify_login_token", "mode": "hybrid", "language": "python"},
        format="json",
    )
    assert py_search.status_code == 200
    hits = py_search.json()["results"]
    assert len(hits) >= 1
    assert all(h["payload"]["language"] == "python" for h in hits)
    assert all(h["payload"]["document_id"] for h in hits)

    # Viewer cannot trigger indexing; outsider cannot view index status or search
    assert viewer_api.post(f"/api/knowledge-base/repositories/{repo_id}/index/").status_code == 403
    outsider_api = APIClient()
    outsider_api.force_authenticate(user=outsider)
    assert outsider_api.get(f"/api/knowledge-base/repositories/{repo_id}/index-status/").status_code == 403
    assert outsider_api.post(
        f"/api/knowledge-base/projects/{proj_id}/search/", {"query": "auth"}, format="json"
    ).status_code == 403

    # 5. Stale chunk deletion on repository sync + re-index
    repo_state["repo"]["commit_sha"] = "sha-200"
    repo_state["repo"]["files"] = [repo_state["repo"]["files"][0]]  # Remove README.md
    owner_api.post(f"/api/repositories/{repo_id}/sync/")
    resync_index = owner_api.post(f"/api/knowledge-base/repositories/{repo_id}/index/")
    assert resync_index.status_code == 200
    assert VectorIndexEntry.objects.filter(repository_id=repo_id, file_path="README.md").count() == 0
    assert qdrant.retrieve_chunks(
        tenant_id=org_id, project_id=proj_id, metadata_filters={"file_path": "README.md"}
    ) == []


@pytest.mark.django_db
def test_streamlined_github_connect_chunks_in_memory_and_indexes_to_qdrant_without_disk_files(
    monkeypatch, settings, tmp_path
):
    settings.LOCAL_STORAGE_ROOT = tmp_path
    settings.INGESTION_STORE_RAW_FILES = False
    settings.INGESTION_AUTO_INDEX_ON_SYNC = True

    repo_state = {
        "repo": {
            "commit_sha": "sha-direct-1",
            "files": [
                {
                    "path": "src/service.py",
                    "sha": "b1",
                    "content": b"def compute_total(a, b):\n    return a + b\n",
                }
            ],
        }
    }
    monkeypatch.setattr(
        "apps.ingestion.services.ingestion_service._default_github_client",
        _mock_github_factory(repo_state),
    )

    qdrant_client = QdrantClient(":memory:")
    qdrant = QdrantService(
        url="http://localhost:6333",
        api_key="",
        collection_name="gridlink",
        client=qdrant_client,
    )
    qdrant.ensure_collection(allow_create=True)
    def cf_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.read().decode("utf-8"))
        return httpx.Response(
            200,
            json={"success": True, "result": {"data": [_keyword_dense(t) for t in body["text"]]}},
        )

    embedder = EmbeddingService(
        dense_provider=CloudflareBgeM3Provider(
            account_id="acct",
            api_key="key",
            http_client=httpx.Client(transport=httpx.MockTransport(cf_handler)),
        ),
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

    owner = User.objects.create_user(email="stream@example.com", password="Password123!")
    api = APIClient()
    api.force_authenticate(user=owner)
    org_id = api.post("/api/organizations/", {"name": "Stream Org"}, format="json").json()["organization"]["id"]
    proj_id = api.post(
        f"/api/organizations/{org_id}/projects/", {"name": "Stream Proj"}, format="json"
    ).json()["project"]["id"]

    connect_resp = api.post(
        f"/api/projects/{proj_id}/repositories/",
        {"repository_url": "https://github.com/acme/indexed"},
        format="json",
    )
    assert connect_resp.status_code == 201
    repo_id = connect_resp.json()["repository"]["id"]

    # Zero raw files written to disk
    assert list(tmp_path.rglob("*")) == []

    # Already parsed, chunked, AND indexed in Qdrant in one step
    status_resp = api.get(f"/api/knowledge-base/repositories/{repo_id}/index-status/")
    assert status_resp.status_code == 200
    status_body = status_resp.json()
    assert status_body["total_entries"] >= 1
    assert status_body["indexed_count"] == status_body["total_entries"]
    assert "entries" not in status_body
    assert "on_demand_count" in status_body
    full_status_resp = api.get(
        f"/api/knowledge-base/repositories/{repo_id}/index-status/?include_entries=true"
    )
    assert full_status_resp.status_code == 200
    assert len(full_status_resp.json()["entries"]) == status_body["total_entries"]
    assert VectorIndexEntry.objects.filter(repository_id=repo_id, indexing_status=IndexingStatus.INDEXED).exists()

    # Slim Qdrant payload check: full chunk 'content' is NOT duplicated in Qdrant points
    stored_points = qdrant.retrieve_chunks(tenant_id=org_id, project_id=proj_id)
    assert len(stored_points) >= 1
    assert all("content" not in pt["payload"] for pt in stored_points)

    # Search still returns full chunk 'content' hydrated from MySQL DocumentChunk
    search_resp = api.post(
        f"/api/knowledge-base/projects/{proj_id}/search/",
        {"query": "compute_total", "mode": "hybrid"},
        format="json",
    )
    assert search_resp.status_code == 200
    results = search_resp.json()["results"]
    assert len(results) >= 1
    assert any("compute_total" in r["payload"].get("content", "") for r in results)


@pytest.mark.django_db
def test_two_tier_on_demand_lru_eviction_keeps_core_pinned_and_retains_mysql_text(
    monkeypatch, settings
):
    from datetime import timedelta
    from django.utils import timezone
    from apps.knowledge_base.models import CacheTier, DocumentChunk, ExternalSourceDocument, ExternalSourceType
    from apps.knowledge_base.services.indexing_service import (
        evict_stale_on_demand_vectors,
        index_chunk_collection,
    )
    from apps.knowledge_base.services.hybrid_search_service import search_project_knowledge
    from apps.organizations.models import Membership, Organization
    from apps.projects.models import Project

    settings.QDRANT_ON_DEMAND_MAX_CHUNKS = 2
    settings.QDRANT_ON_DEMAND_TTL_DAYS = 14
    settings.QDRANT_STORE_CONTENT = False

    user = User.objects.create_user(email="tier@example.com", password="Password123!")
    org = Organization.objects.create(name="Tier Org", slug="tier-org", owner=user)
    Membership.objects.create(organization=org, user=user, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="Tier Proj", created_by=user)

    mem_client = QdrantClient(":memory:")
    qdrant = QdrantService(collection_name="gridlink", client=mem_client)
    qdrant.ensure_collection(allow_create=True)

    def cf_handler(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.read().decode("utf-8"))["text"]
        return httpx.Response(
            200,
            json={"success": True, "result": {"data": [_keyword_dense(t) for t in texts]}},
        )

    embedder = EmbeddingService(
        dense_provider=CloudflareBgeM3Provider(
            account_id="acct",
            api_key="key",
            http_client=httpx.Client(transport=httpx.MockTransport(cf_handler)),
        )
    )

    core_src = ExternalSourceDocument.objects.create(
        project=project,
        source_type=ExternalSourceType.MARKDOWN,
        external_id="core-doc-1",
        title="Core Arch",
        file_path="docs/arch.md",
        language="markdown",
        document_type="documentation",
        content_hash="core-h1",
    )
    core_chunk = DocumentChunk.objects.create(
        project=project,
        external_source=core_src,
        chunk_id="core-c1",
        document_type="documentation",
        language="markdown",
        file_path="docs/arch.md",
        start_line=1,
        end_line=5,
        content="Core architecture login overview",
        content_hash="core-c1-h",
        source_location={"file_path": "docs/arch.md", "start_line": 1, "end_line": 5},
    )
    index_chunk_collection(
        project=project,
        chunks=[core_chunk],
        external_source=core_src,
        embedding_service=embedder,
        qdrant_service=qdrant,
        cache_tier=CacheTier.CORE,
    )

    def _make_ondemand(idx: int, text: str) -> tuple[ExternalSourceDocument, DocumentChunk]:
        src = ExternalSourceDocument.objects.create(
            project=project,
            source_type=ExternalSourceType.COMMIT,
            external_id=f"ondemand:commit-{idx}",
            title=f"Commit {idx}",
            file_path=f"github/commits/c{idx}.json",
            language="commit",
            document_type="commit",
            content_hash=f"od-h-{idx}",
        )
        ch = DocumentChunk.objects.create(
            project=project,
            external_source=src,
            chunk_id=f"od-c-{idx}",
            document_type="commit",
            language="commit",
            file_path=f"github/commits/c{idx}.json",
            start_line=1,
            end_line=3,
            content=text,
            content_hash=f"od-ch-{idx}",
            source_location={"file_path": f"github/commits/c{idx}.json", "start_line": 1, "end_line": 3},
        )
        return src, ch

    s1, c1 = _make_ondemand(1, "Old commit auth fix")
    s2, c2 = _make_ondemand(2, "Database schema migration")
    index_chunk_collection(
        project=project, chunks=[c1], external_source=s1, embedding_service=embedder, qdrant_service=qdrant, cache_tier=CacheTier.ON_DEMAND
    )
    index_chunk_collection(
        project=project, chunks=[c2], external_source=s2, embedding_service=embedder, qdrant_service=qdrant, cache_tier=CacheTier.ON_DEMAND
    )

    # Simulate c2 and c1 both being older initially, then c1 being refreshed by a search hit
    VectorIndexEntry.objects.filter(chunk_id__in=["od-c-1", "od-c-2"]).update(
        last_accessed_at=timezone.now() - timedelta(hours=3)
    )
    hits = search_project_knowledge(
        user=user,
        project_id=project.id,
        query="auth fix",
        limit=1,
        embedding_service=embedder,
        qdrant_service=qdrant,
    )
    assert [h["payload"]["chunk_id"] for h in hits] == ["od-c-1"]
    assert VectorIndexEntry.objects.get(chunk_id="od-c-1").access_count >= 2

    # Adding 3rd on_demand chunk (cap = 2) must evict LRU (od-c-2) from Qdrant while keeping core-c1 and MySQL row!
    s3, c3 = _make_ondemand(3, "Newest PR discussion")
    index_chunk_collection(
        project=project, chunks=[c3], external_source=s3, embedding_service=embedder, qdrant_service=qdrant, cache_tier=CacheTier.ON_DEMAND
    )

    assert VectorIndexEntry.objects.get(chunk_id="core-c1").indexing_status == IndexingStatus.INDEXED
    assert VectorIndexEntry.objects.get(chunk_id="od-c-1").indexing_status == IndexingStatus.INDEXED
    assert VectorIndexEntry.objects.get(chunk_id="od-c-3").indexing_status == IndexingStatus.INDEXED
    assert VectorIndexEntry.objects.get(chunk_id="od-c-2").indexing_status == IndexingStatus.EVICTED
    assert DocumentChunk.objects.filter(chunk_id="od-c-2").exists()
    qdrant_ids = {p["payload"]["chunk_id"] for p in qdrant.retrieve_chunks(tenant_id=str(org.id), project_id=str(project.id))}
    assert "core-c1" in qdrant_ids
    assert "od-c-3" in qdrant_ids
    assert "od-c-2" not in qdrant_ids

    # TTL eviction also clears expired on_demand vectors without touching core
    VectorIndexEntry.objects.filter(chunk_id="od-c-1").update(
        last_accessed_at=timezone.now() - timedelta(days=20)
    )
    evict_res = evict_stale_on_demand_vectors(project=project, incoming_count=0, qdrant_service=qdrant)
    assert evict_res["evicted_vectors"] == 1
    assert VectorIndexEntry.objects.get(chunk_id="od-c-1").indexing_status == IndexingStatus.EVICTED
    assert VectorIndexEntry.objects.get(chunk_id="core-c1").indexing_status == IndexingStatus.INDEXED


@pytest.mark.django_db
def test_chunk_repository_documents_preserves_external_source_chunks_and_heals_missing(
    monkeypatch, settings, tmp_path
):
    from apps.ingestion.models import Repository, RepositoryProvider
    from apps.knowledge_base.models import (
        DocumentChunk,
        ExternalSourceDocument,
        ExternalSourceType,
        IndexingStatus,
        VectorIndexEntry,
    )
    from apps.knowledge_base.services.chunking_service import chunk_repository_documents
    from apps.knowledge_base.services.indexing_service import index_repository_chunks
    from apps.knowledge_base.services.multi_source_service import ingest_external_source
    from apps.organizations.models import Membership, Organization, OrganizationRole
    from apps.projects.models import Project

    settings.LOCAL_STORAGE_ROOT = tmp_path
    settings.INGESTION_STORE_RAW_FILES = False

    user = User.objects.create_user(email="extpreserve@example.com", password="Password123!")
    org = Organization.objects.create(name="Ext Org", slug="ext-org", owner=user)
    Membership.objects.create(organization=org, user=user, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="Ext Proj", created_by=user)
    repo = Repository.objects.create(
        project=project,
        provider=RepositoryProvider.GITHUB,
        repository_url="https://github.com/acme/ext",
        repository_identifier="acme/ext",
        default_branch="main",
    )

    pr_payload = {
        "source_type": "pull_request",
        "title": "PR #55: Merge auth branch",
        "fields": {
            "pr_id": "55",
            "pr_number": 55,
            "state": "closed",
            "author": "alice",
            "head_branch": "feat/auth-fix",
            "base_branch": "main",
            "merged_at": "2026-12-12T10:00:00Z",
            "description": "Merged auth fix into main",
            "changed_files": [],
            "review_comments": [],
        },
    }
    res = ingest_external_source(
        user=user,
        project_id=project.id,
        repository_id=repo.id,
        source_type=ExternalSourceType.PULL_REQUEST,
        external_id="pr-55",
        file_path="github/pulls/PR-55.json",
        title="PR #55: Merge auth branch",
        raw_bytes=json.dumps(pr_payload).encode("utf-8"),
        auto_index=False,
    )
    assert res["chunks_count"] == 1
    ext_doc = res["source"]

    # Running chunk_repository_documents must NOT delete external_source chunks
    chunk_repository_documents(user=user, repository_id=repo.id)
    assert DocumentChunk.objects.filter(external_source=ext_doc).count() == 1

    # Also if external_source chunks were previously missing, index_repository_chunks heals & indexes them
    DocumentChunk.objects.filter(external_source=ext_doc).delete()
    assert DocumentChunk.objects.filter(external_source=ext_doc).count() == 0

    mem_client = QdrantClient(":memory:")
    qdrant = QdrantService(collection_name="gridlink", client=mem_client)
    qdrant.ensure_collection(allow_create=True)

    def cf_handler(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.read())["text"]
        return httpx.Response(
            200, json={"success": True, "result": {"data": [_keyword_dense(t) for t in texts]}}
        )

    embedder = EmbeddingService(
        dense_provider=CloudflareBgeM3Provider(
            account_id="acct",
            api_key="key",
            batch_size=10,
            http_client=httpx.Client(transport=httpx.MockTransport(cf_handler)),
        )
    )
    idx_res = index_repository_chunks(
        user=user,
        repository_id=repo.id,
        embedding_service=embedder,
        qdrant_service=qdrant,
    )
    assert idx_res["indexed_count"] == 1
    assert DocumentChunk.objects.filter(external_source=ext_doc, document_type="pull_request").count() == 1
    assert VectorIndexEntry.objects.filter(
        external_source=ext_doc, indexing_status=IndexingStatus.INDEXED
    ).exists()
