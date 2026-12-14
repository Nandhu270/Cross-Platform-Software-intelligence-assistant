"""Tests for Cloudflare BGE-M3 embeddings, sparse encoder, Qdrant service, and tenant isolation."""

import os
from pathlib import Path

import httpx
import pytest
from django.contrib.auth import get_user_model
from dotenv import dotenv_values
from qdrant_client import QdrantClient, models
from rest_framework.test import APIClient

from apps.knowledge_base.models import VectorIndexEntry
from apps.knowledge_base.services.cloudflare_provider import (
    CloudflareBgeM3Provider,
    EmbeddingAPIError,
    EmbeddingAuthError,
    EmbeddingConfigError,
    EmbeddingRateLimitError,
)
from apps.knowledge_base.services.embedding_service import EmbeddingService
from apps.knowledge_base.services.qdrant_service import (
    QdrantAuthError,
    QdrantCollectionMismatchError,
    QdrantService,
    VectorChunkRecord,
)
from apps.knowledge_base.services.sparse_encoder import CodeAwareSparseEncoder
from apps.organizations.models import OrganizationRole

User = get_user_model()


def _make_deterministic_dense(seed_val: float, dim: int = 1024) -> list[float]:
    vec = [0.0] * dim
    vec[0] = seed_val
    vec[1] = 1.0 - abs(seed_val) * 0.1
    return vec


def _create_in_memory_gridlink_qdrant() -> QdrantClient:
    """Create an isolated in-memory Qdrant instance mirroring the gridlink schema for unit tests."""
    client = QdrantClient(":memory:")
    client.create_collection(
        collection_name="gridlink",
        vectors_config={
            "bge_m3_dense": models.VectorParams(
                size=1024,
                distance=models.Distance.COSINE,
                datatype=models.Datatype.FLOAT32,
                on_disk=True,
                hnsw_config=models.HnswConfigDiff(
                    m=0,
                    payload_m=24,
                    ef_construct=256,
                ),
            )
        },
        sparse_vectors_config={
            "bge_m3_sparse": models.SparseVectorParams(
                index=models.SparseIndexParams(on_disk=True)
            )
        },
    )
    client.create_payload_index(
        collection_name="gridlink",
        field_name="tenant_id",
        field_schema=models.KeywordIndexParams(
            type=models.KeywordIndexType.KEYWORD,
            on_disk=False,
            is_tenant=True,
        ),
    )
    client.create_payload_index(
        collection_name="gridlink",
        field_name="project_id",
        field_schema=models.KeywordIndexParams(
            type=models.KeywordIndexType.KEYWORD,
        ),
    )
    return client


def test_sparse_encoder_splits_code_identifiers_and_is_deterministic():
    encoder = CodeAwareSparseEncoder()
    v1 = encoder.encode("def authenticateUser(tenant_id): return check_jwt_token()")
    v2 = encoder.encode("def authenticateUser(tenant_id): return check_jwt_token()")

    assert v1 == v2
    assert len(v1.indices) > 0
    assert len(v1.indices) == len(v1.values)
    assert v1.indices == sorted(v1.indices)
    assert all(isinstance(i, int) and i >= 0 for i in v1.indices)
    assert all(isinstance(val, float) and val > 0 for val in v1.values)

    empty = encoder.encode("   ")
    assert empty.indices == []
    assert empty.values == []


def test_cloudflare_provider_parses_1024_dim_batch_and_validates_errors():
    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("Authorization", "")
        if auth == "Bearer bad-key":
            return httpx.Response(401, json={"success": False, "errors": [{"message": "Invalid token"}]})
        if auth == "Bearer rate-limit":
            return httpx.Response(429, json={"success": False})
        if auth == "Bearer wrong-dim":
            return httpx.Response(200, json={"success": True, "result": {"data": [[0.1, 0.2]]}})
        payload = request.read()
        import json

        texts = json.loads(payload)["text"]
        return httpx.Response(
            200,
            json={
                "success": True,
                "result": {
                    "data": [_make_deterministic_dense(0.5 + idx * 0.1) for idx, _ in enumerate(texts)],
                    "shape": [len(texts), 1024],
                    "pooling": "cls",
                },
            },
        )

    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    provider = CloudflareBgeM3Provider(
        account_id="acct-123",
        api_key="good-key",
        batch_size=2,
        http_client=mock_http,
    )

    vectors = provider.embed_texts(["chunk one", "chunk two", "chunk three"])
    assert len(vectors) == 3
    assert all(len(v) == 1024 for v in vectors)

    with pytest.raises(EmbeddingAuthError):
        CloudflareBgeM3Provider(
            account_id="acct-123", api_key="bad-key", http_client=mock_http
        ).embed_query("test")

    with pytest.raises(EmbeddingRateLimitError):
        CloudflareBgeM3Provider(
            account_id="acct-123", api_key="rate-limit", http_client=mock_http
        ).embed_query("test")

    with pytest.raises(EmbeddingAPIError):
        CloudflareBgeM3Provider(
            account_id="acct-123", api_key="wrong-dim", http_client=mock_http
        ).embed_query("test")

    with pytest.raises(EmbeddingConfigError):
        CloudflareBgeM3Provider(account_id="", api_key="").embed_query("test")

    def broken_transport(_request: httpx.Request):
        raise httpx.ConnectError("Network down")

    with pytest.raises(EmbeddingAPIError):
        CloudflareBgeM3Provider(
            account_id="acct-123",
            api_key="good-key",
            http_client=httpx.Client(transport=httpx.MockTransport(broken_transport)),
        ).embed_query("test")

    # Concurrent batch ordering & 429 retry backoff
    attempts = {"count": 0}

    def retry_and_concurrent_handler(request: httpx.Request) -> httpx.Response:
        import json

        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, json={"success": False})
        texts = json.loads(request.read())["text"]
        # Encode first char ordinal in dense[0] so ordering is verifiable across batches
        return httpx.Response(
            200,
            json={
                "success": True,
                "result": {
                    "data": [_make_deterministic_dense(float(ord(t[0]))) for t in texts],
                },
            },
        )

    retry_provider = CloudflareBgeM3Provider(
        account_id="acct-123",
        api_key="good-key",
        batch_size=1,
        concurrency=2,
        max_retries=1,
        http_client=httpx.Client(transport=httpx.MockTransport(retry_and_concurrent_handler)),
    )
    ordered = retry_provider.embed_texts(["Alpha", "Beta", "Gamma"])
    assert [v[0] for v in ordered] == [float(ord("A")), float(ord("B")), float(ord("G"))]
    assert attempts["count"] == 4


def test_cloudflare_provider_char_budget_batching_half_split_and_400_detail():
    import json

    batch_sizes_seen: list[int] = []

    def char_budget_handler(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.read())["text"]
        batch_sizes_seen.append(len(texts))
        return httpx.Response(
            200,
            json={
                "success": True,
                "result": {
                    "data": [_make_deterministic_dense(float(ord(t[0]))) for t in texts],
                },
            },
        )

    # 3 items of 300 chars each with max_batch_chars=650 must split into [2 items, 1 item]
    char_provider = CloudflareBgeM3Provider(
        account_id="acct-123",
        api_key="good-key",
        batch_size=40,
        max_batch_chars=650,
        http_client=httpx.Client(transport=httpx.MockTransport(char_budget_handler)),
    )
    items = ["A" * 300, "B" * 300, "C" * 300]
    vecs = char_provider.embed_texts(items)
    assert batch_sizes_seen == [2, 1]
    assert [v[0] for v in vecs] == [float(ord("A")), float(ord("B")), float(ord("C"))]

    # HTTP 400 code 8007 (Max context reached) automatically splits batch in half until it fits
    seen_calls: list[int] = []

    def context_split_handler(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.read())["text"]
        seen_calls.append(len(texts))
        if len(texts) > 2:
            return httpx.Response(
                400,
                json={
                    "success": False,
                    "errors": [
                        {
                            "code": 8007,
                            "message": "AiError: Max context reached 66100 tokens but model supports only 60000",
                        }
                    ],
                },
            )
        return httpx.Response(
            200,
            json={
                "success": True,
                "result": {
                    "data": [_make_deterministic_dense(float(ord(t[0]))) for t in texts],
                },
            },
        )

    split_provider = CloudflareBgeM3Provider(
        account_id="acct-123",
        api_key="good-key",
        batch_size=40,
        max_batch_chars=40000,
        http_client=httpx.Client(transport=httpx.MockTransport(context_split_handler)),
    )
    split_vecs = split_provider.embed_texts(["D", "E", "F", "G"])
    assert seen_calls == [4, 2, 2]
    assert [v[0] for v in split_vecs] == [
        float(ord("D")),
        float(ord("E")),
        float(ord("F")),
        float(ord("G")),
    ]

    # Single oversized / non-splittable 400 surfaces Cloudflare's actual error detail
    def single_400_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "success": False,
                "errors": [
                    {
                        "code": 8007,
                        "message": "AiError: Max context reached 66100 tokens",
                    }
                ],
            },
        )

    with pytest.raises(EmbeddingAPIError) as exc_info:
        CloudflareBgeM3Provider(
            account_id="acct-123",
            api_key="good-key",
            http_client=httpx.Client(transport=httpx.MockTransport(single_400_handler)),
        ).embed_query("too long")
    assert "Max context reached 66100 tokens" in str(exc_info.value)
    assert "8007" in str(exc_info.value)


def test_qdrant_service_upsert_dense_sparse_hybrid_update_delete_and_isolation():
    client = _create_in_memory_gridlink_qdrant()
    qdrant = QdrantService(collection_name="gridlink", client=client)
    encoder = CodeAwareSparseEncoder()

    # In-memory Qdrant may not populate payload_schema metadata identically to Qdrant Server,
    # so test vector operations + strict tenant & project isolation directly.
    records = [
        VectorChunkRecord(
            tenant_id="org_1",
            project_id="proj_1",
            chunk_id="c1",
            dense_vector=_make_deterministic_dense(0.95),
            sparse_vector=encoder.encode("def authenticate_user(email, password): verify_jwt()"),
            source_type="github",
            language="python",
            file_path="src/auth/login.py",
        ),
        VectorChunkRecord(
            tenant_id="org_1",
            project_id="proj_2",
            chunk_id="c2",
            dense_vector=_make_deterministic_dense(0.95),
            sparse_vector=encoder.encode("def authenticate_user(email, password): verify_jwt()"),
            source_type="github",
            language="python",
            file_path="src/other_project/login.py",
        ),
        VectorChunkRecord(
            tenant_id="org_2",
            project_id="proj_1",
            chunk_id="c3",
            dense_vector=_make_deterministic_dense(0.95),
            sparse_vector=encoder.encode("def authenticate_user(email, password): verify_jwt()"),
            source_type="github",
            language="python",
            file_path="src/other_tenant/login.py",
        ),
    ]
    point_ids = qdrant.upsert_chunks(records)
    assert len(point_ids) == 3

    # Dense search: only org_1 + proj_1 returned
    dense_hits = qdrant.search_dense(
        tenant_id="org_1",
        project_id="proj_1",
        query_dense=_make_deterministic_dense(0.95),
        limit=10,
    )
    assert [h["payload"]["chunk_id"] for h in dense_hits] == ["c1"]

    # Sparse search: only org_1 + proj_1 returned
    sparse_hits = qdrant.search_sparse(
        tenant_id="org_1",
        project_id="proj_1",
        query_sparse=encoder.encode("authenticate_user"),
        limit=10,
    )
    assert [h["payload"]["chunk_id"] for h in sparse_hits] == ["c1"]

    # Hybrid search: only org_1 + proj_1 returned
    hybrid_hits = qdrant.search_hybrid(
        tenant_id="org_1",
        project_id="proj_1",
        query_dense=_make_deterministic_dense(0.95),
        query_sparse=encoder.encode("authenticate_user"),
        limit=10,
    )
    assert [h["payload"]["chunk_id"] for h in hybrid_hits] == ["c1"]

    # Update vector & payload for c1
    qdrant.update_chunk_vectors(
        [
            VectorChunkRecord(
                tenant_id="org_1",
                project_id="proj_1",
                chunk_id="c1",
                dense_vector=_make_deterministic_dense(0.85),
                sparse_vector=encoder.encode("def refresh_jwt_token(): pass"),
                source_type="github",
                language="python",
                file_path="src/auth/refresh.py",
            )
        ]
    )
    retrieved = qdrant.retrieve_chunks(tenant_id="org_1", project_id="proj_1")
    assert len(retrieved) == 1
    assert retrieved[0]["payload"]["file_path"] == "src/auth/refresh.py"

    # Deleting c1 in org_1/proj_1 does NOT touch org_2/proj_1 or org_1/proj_2
    qdrant.delete_chunks(tenant_id="org_1", project_id="proj_1", chunk_ids=["c1"])
    assert qdrant.retrieve_chunks(tenant_id="org_1", project_id="proj_1") == []
    assert len(qdrant.retrieve_chunks(tenant_id="org_1", project_id="proj_2")) == 1
    assert len(qdrant.retrieve_chunks(tenant_id="org_2", project_id="proj_1")) == 1

    # Missing tenant_id or project_id is always rejected
    with pytest.raises(ValueError):
        qdrant.build_tenant_filter(tenant_id="", project_id="proj_1")


def test_qdrant_verify_collection_config_with_mocked_info():
    class _DummyClient:
        def get_collection(self, collection_name):
            from types import SimpleNamespace

            return SimpleNamespace(
                status="green",
                points_count=0,
                config=SimpleNamespace(
                    hnsw_config=models.HnswConfig(
                        m=0,
                        payload_m=24,
                        ef_construct=256,
                        full_scan_threshold=10000,
                        max_indexing_threads=0,
                    ),
                    params=SimpleNamespace(
                        vectors={
                            "bge_m3_dense": models.VectorParams(
                                size=1024,
                                distance=models.Distance.COSINE,
                                datatype=models.Datatype.FLOAT32,
                                on_disk=True,
                            )
                        },
                        sparse_vectors={
                            "bge_m3_sparse": models.SparseVectorParams(
                                index=models.SparseIndexParams(on_disk=True)
                            )
                        },
                    ),
                ),
                payload_schema={
                    "tenant_id": SimpleNamespace(data_type=models.PayloadSchemaType.KEYWORD),
                    "project_id": SimpleNamespace(data_type=models.PayloadSchemaType.KEYWORD),
                },
            )

    qdrant = QdrantService(collection_name="gridlink", client=_DummyClient())
    report = qdrant.verify_collection_config()
    assert report["ok"] is True
    assert report["collection_name"] == "gridlink"
    assert set(report["payload_indexes"]) == {"tenant_id", "project_id"}

    class _BadClient(_DummyClient):
        def get_collection(self, collection_name):
            info = super().get_collection(collection_name)
            info.config.params.vectors["bge_m3_dense"].size = 768
            return info

    with pytest.raises(QdrantCollectionMismatchError):
        QdrantService(collection_name="gridlink", client=_BadClient()).verify_collection_config()

    class _ForbiddenClient:
        def get_collection(self, collection_name):
            raise RuntimeError("Unexpected Response: 403 (Forbidden)")

    with pytest.raises(QdrantAuthError):
        QdrantService(collection_name="gridlink", client=_ForbiddenClient()).verify_collection_config()


@pytest.mark.django_db
def test_knowledge_base_api_enforces_auth_and_tenant_isolation(monkeypatch):
    client = _create_in_memory_gridlink_qdrant()
    qdrant = QdrantService(collection_name="gridlink", client=client)

    def cf_handler(request: httpx.Request) -> httpx.Response:
        import json

        texts = json.loads(request.read())["text"]
        return httpx.Response(
            200,
            json={
                "success": True,
                "result": {
                    "data": [_make_deterministic_dense(0.75) for _ in texts],
                },
            },
        )

    embedder = EmbeddingService(
        dense_provider=CloudflareBgeM3Provider(
            account_id="acct",
            api_key="key",
            http_client=httpx.Client(transport=httpx.MockTransport(cf_handler)),
        )
    )
    monkeypatch.setattr(
        "apps.knowledge_base.services.hybrid_search_service.get_embedding_service",
        lambda: embedder,
    )
    monkeypatch.setattr(
        "apps.knowledge_base.services.hybrid_search_service.get_qdrant_service",
        lambda: qdrant,
    )

    alice = User.objects.create_user(
        email="alice@example.com", password="StrongPassword!2026", full_name="Alice"
    )
    bob = User.objects.create_user(
        email="bob@example.com", password="StrongPassword!2026", full_name="Bob"
    )

    alice_api = APIClient()
    alice_api.force_authenticate(user=alice)
    bob_api = APIClient()
    bob_api.force_authenticate(user=bob)

    org_a = alice_api.post("/api/organizations/", {"name": "Org A"}, format="json").json()["organization"]["id"]
    proj_a = alice_api.post(
        f"/api/organizations/{org_a}/projects/", {"name": "Proj A"}, format="json"
    ).json()["project"]["id"]

    # Index chunk in Alice's project
    upsert_resp = alice_api.post(
        f"/api/knowledge-base/projects/{proj_a}/chunks/",
        {
            "chunks": [
                {
                    "chunk_id": "chunk_1",
                    "content": "def verify_oauth_state(state): return True",
                    "source_type": "github",
                    "language": "python",
                    "file_path": "apps/ingestion/oauth.py",
                }
            ]
        },
        format="json",
    )
    assert upsert_resp.status_code == 201
    assert VectorIndexEntry.objects.filter(project_id=proj_a, chunk_id="chunk_1").exists()

    # Alice searches and finds her chunk (even if client sends a bogus tenant_id, backend ignores it!)
    search_resp = alice_api.post(
        f"/api/knowledge-base/projects/{proj_a}/search/",
        {"query": "verify_oauth_state", "mode": "hybrid", "tenant_id": "forged_tenant"},
        format="json",
    )
    assert search_resp.status_code == 200
    hits = search_resp.json()["results"]
    assert len(hits) == 1
    assert hits[0]["payload"]["tenant_id"] == org_a
    assert hits[0]["payload"]["project_id"] == proj_a

    # Bob (outside Org A) is rejected with 403
    assert (
        bob_api.post(
            f"/api/knowledge-base/projects/{proj_a}/search/",
            {"query": "verify_oauth_state"},
            format="json",
        ).status_code
        == 403
    )

    # Viewer inside Org A can search, cannot upsert/delete
    viewer = User.objects.create_user(
        email="viewer@example.com", password="StrongPassword!2026", full_name="Viewer"
    )
    alice_api.post(
        f"/api/organizations/{org_a}/members/",
        {"email": viewer.email, "role": OrganizationRole.VIEWER},
        format="json",
    )
    viewer_api = APIClient()
    viewer_api.force_authenticate(user=viewer)
    assert (
        viewer_api.post(
            f"/api/knowledge-base/projects/{proj_a}/search/",
            {"query": "verify_oauth_state"},
            format="json",
        ).status_code
        == 200
    )
    assert (
        viewer_api.post(
            f"/api/knowledge-base/projects/{proj_a}/chunks/",
            {"chunks": [{"chunk_id": "x", "content": "blocked"}]},
            format="json",
        ).status_code
        == 403
    )


def _load_backend_dotenv() -> dict[str, str]:
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if env_path.exists():
        return {k: (v or "").strip() for k, v in dotenv_values(env_path).items()}
    return {}


@pytest.mark.skipif(
    os.getenv("RUN_LIVE_EMBEDDING_TESTS") != "1",
    reason="Set RUN_LIVE_EMBEDDING_TESTS=1 to run live Cloudflare BGE-M3 API test.",
)
def test_live_cloudflare_bge_m3_embedding_generation():
    env = _load_backend_dotenv()
    provider = CloudflareBgeM3Provider(
        account_id=env.get("CLOUDFLARE_ACCOUNT_ID", ""),
        api_key=env.get("EMBEDDING_API_KEY", ""),
        model=env.get("EMBEDDING_MODEL", "@cf/baai/bge-m3"),
    )
    embedder = EmbeddingService(dense_provider=provider)
    results = embedder.embed_documents(
        [
            "def authenticate_user(email, password): return True",
            "Qdrant hybrid search combines dense and sparse vectors.",
        ]
    )
    assert len(results) == 2
    assert all(len(r.dense) == 1024 for r in results)
    assert all(len(r.sparse.indices) > 0 for r in results)


@pytest.mark.skipif(
    os.getenv("RUN_LIVE_QDRANT_TESTS") != "1",
    reason="Set RUN_LIVE_QDRANT_TESTS=1 to run live Qdrant Cloud integration test.",
)
def test_live_qdrant_collection_verification_and_roundtrip():
    env = _load_backend_dotenv()
    qdrant = QdrantService(
        url=env.get("QDRANT_URL", ""),
        api_key=env.get("QDRANT_API_KEY", ""),
        collection_name=env.get("QDRANT_COLLECTION_NAME", "gridlink"),
    )
    report = qdrant.verify_collection_config()
    assert report["ok"] is True
    assert report["collection_name"] == "gridlink"

    provider = CloudflareBgeM3Provider(
        account_id=env.get("CLOUDFLARE_ACCOUNT_ID", ""),
        api_key=env.get("EMBEDDING_API_KEY", ""),
        model=env.get("EMBEDDING_MODEL", "@cf/baai/bge-m3"),
    )
    embedder = EmbeddingService(dense_provider=provider)
    docs = [
        "def authenticate_user(email, password): verify_jwt_signature()",
        "def authenticate_user(email, password): verify_jwt_signature()",
        "def authenticate_user(email, password): verify_jwt_signature()",
    ]
    embeddings = embedder.embed_documents(docs)

    test_records = [
        VectorChunkRecord(
            tenant_id="live_test_org_a",
            project_id="live_test_proj_1",
            chunk_id="live_c1",
            dense_vector=embeddings[0].dense,
            sparse_vector=embeddings[0].sparse,
            source_type="github",
            language="python",
            file_path="src/auth/login.py",
        ),
        VectorChunkRecord(
            tenant_id="live_test_org_a",
            project_id="live_test_proj_2",
            chunk_id="live_c2",
            dense_vector=embeddings[1].dense,
            sparse_vector=embeddings[1].sparse,
            source_type="github",
            language="python",
            file_path="src/other/login.py",
        ),
        VectorChunkRecord(
            tenant_id="live_test_org_b",
            project_id="live_test_proj_1",
            chunk_id="live_c3",
            dense_vector=embeddings[2].dense,
            sparse_vector=embeddings[2].sparse,
            source_type="github",
            language="python",
            file_path="src/tenant_b/login.py",
        ),
    ]

    try:
        qdrant.upsert_chunks(test_records)

        query_emb = embedder.embed_query("verify_jwt_signature authenticate_user")
        dense_hits = qdrant.search_dense(
            tenant_id="live_test_org_a",
            project_id="live_test_proj_1",
            query_dense=query_emb.dense,
            limit=5,
        )
        assert [h["payload"]["chunk_id"] for h in dense_hits] == ["live_c1"]

        sparse_hits = qdrant.search_sparse(
            tenant_id="live_test_org_a",
            project_id="live_test_proj_1",
            query_sparse=query_emb.sparse,
            limit=5,
        )
        assert [h["payload"]["chunk_id"] for h in sparse_hits] == ["live_c1"]

        hybrid_hits = qdrant.search_hybrid(
            tenant_id="live_test_org_a",
            project_id="live_test_proj_1",
            query_dense=query_emb.dense,
            query_sparse=query_emb.sparse,
            limit=5,
            metadata_filters={"language": "python"},
        )
        assert [h["payload"]["chunk_id"] for h in hybrid_hits] == ["live_c1"]

        mismatch_filter_hits = qdrant.search_hybrid(
            tenant_id="live_test_org_a",
            project_id="live_test_proj_1",
            query_dense=query_emb.dense,
            query_sparse=query_emb.sparse,
            limit=5,
            metadata_filters={"language": "java"},
        )
        assert mismatch_filter_hits == []
    finally:
        qdrant.delete_chunks(
            tenant_id="live_test_org_a", project_id="live_test_proj_1", chunk_ids=["live_c1"]
        )
        qdrant.delete_chunks(
            tenant_id="live_test_org_a", project_id="live_test_proj_2", chunk_ids=["live_c2"]
        )
        qdrant.delete_chunks(
            tenant_id="live_test_org_b", project_id="live_test_proj_1", chunk_ids=["live_c3"]
        )

        assert (
            qdrant.retrieve_chunks(
                tenant_id="live_test_org_a", project_id="live_test_proj_1"
            )
            == []
        )
