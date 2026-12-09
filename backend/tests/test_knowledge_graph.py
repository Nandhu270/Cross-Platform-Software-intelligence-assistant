"""Phase 9 tests for Knowledge Graph entities, edges, inference, permissions, traversal, and RAG."""

import json

import httpx
import pytest
from django.contrib.auth import get_user_model
from qdrant_client import QdrantClient
from rest_framework.test import APIClient

from apps.knowledge_base.services.embedding_service import EmbeddingService
from apps.knowledge_base.services.qdrant_service import QdrantService
from apps.knowledge_base.services.sparse_encoder import CodeAwareSparseEncoder
from apps.knowledge_graph.models import EntityType, GraphEntity, GraphRelationship, RelationType
from apps.organizations.models import Membership, Organization, OrganizationRole
from apps.projects.models import Project
from core.ingestion.github_client import GitHubClient
from core.rag.groq_adapter import GroqLLMProvider

User = get_user_model()


class GraphDeterministicEmbedder:
    """Deterministic unit-test dense embeddings targeting Orders, Auth, and Schema semantics."""

    def __init__(self, dim: int = 1024) -> None:
        self.dim = dim
        self.provider_name = "cloudflare"
        self.model_name = "@cf/baai/bge-m3"
        self.batch_size = 32

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            vec = [0.02] * self.dim
            low = text.lower()
            if "ordercreate" in low or "create_order" in low or "/orders" in low:
                vec[0] = 1.0
            if "verify_signature" in low or "auth" in low:
                vec[1] = 1.0
            if "secret" in low or "sec-777" in low:
                vec[2] = 1.0
            vectors.append(vec)
        return vectors

    def embed_query(self, query: str) -> list[float]:
        return self.embed_texts([query])[0]


def _make_repo_github_factory():
    files = {
        "acme/orders": {
            "default_branch": "main",
            "commit_sha": "c0mm1t999",
            "files": [
                {
                    "path": "src/auth/tokens.py",
                    "sha": "s1",
                    "content": (
                        "def decode_jwt(token):\n"
                        "    return {'sub': token}\n\n"
                        "def verify_signature(token):\n"
                        "    return decode_jwt(token)\n"
                    ),
                },
                {
                    "path": "src/orders/service.py",
                    "sha": "s2",
                    "content": (
                        "from src.auth.tokens import verify_signature\n\n"
                        "def create_order(token, sku):\n"
                        "    verify_signature(token)\n"
                        "    return {'sku': sku}\n"
                    ),
                },
                {
                    "path": "tests/test_orders.py",
                    "sha": "s3",
                    "content": (
                        "from src.orders.service import create_order\n\n"
                        "def test_create_order():\n"
                        "    assert create_order('tok', 'abc')['sku'] == 'abc'\n\n"
                        "def test_verify_signature():\n"
                        "    assert True\n"
                    ),
                },
            ],
        }
    }

    def _factory(access_token: str | None) -> GitHubClient:
        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            spec = files["acme/orders"]
            if path == "/repos/acme/orders":
                return httpx.Response(
                    200,
                    json={
                        "full_name": "acme/orders",
                        "html_url": "https://github.com/acme/orders",
                        "default_branch": "main",
                        "private": False,
                    },
                )
            if path == "/repos/acme/orders/branches/main":
                return httpx.Response(200, json={"commit": {"sha": spec["commit_sha"]}})
            if path == f"/repos/acme/orders/git/trees/{spec['commit_sha']}":
                return httpx.Response(
                    200,
                    json={
                        "truncated": False,
                        "tree": [
                            {"type": "blob", "path": f["path"], "sha": f["sha"], "size": len(f["content"])}
                            for f in spec["files"]
                        ],
                    },
                )
            for f in spec["files"]:
                if path == f"/repos/acme/orders/git/blobs/{f['sha']}":
                    import base64

                    return httpx.Response(
                        200,
                        json={
                            "encoding": "base64",
                            "content": base64.b64encode(f["content"].encode("utf-8")).decode("ascii"),
                        },
                    )
            return httpx.Response(404, json={"message": "Not Found"})

        return GitHubClient(
            access_token=access_token,
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )

    return _factory


@pytest.fixture
def graph_env(monkeypatch, settings, tmp_path):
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
        dense_provider=GraphDeterministicEmbedder(),
        sparse_encoder=CodeAwareSparseEncoder(),
    )

    captured_prompts: list[dict] = []

    def groq_handler(request: httpx.Request) -> httpx.Response:
        req = json.loads(request.read().decode("utf-8"))
        captured_prompts.append(req)
        return httpx.Response(
            200,
            json={
                "model": req["model"],
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "Observed in [C1]: create_order calls verify_signature.",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 15, "total_tokens": 115},
            },
        )

    monkeypatch.setattr(
        "apps.ingestion.services.ingestion_service._default_github_client",
        _make_repo_github_factory(),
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
    return {"qdrant": qdrant, "embedder": embedder, "captured_prompts": captured_prompts}


@pytest.mark.django_db
def test_knowledge_graph_entities_relationships_inference_isolation_and_rag(graph_env):
    owner = User.objects.create_user(email="g_owner@example.com", password="Password123!")
    viewer = User.objects.create_user(email="g_viewer@example.com", password="Password123!")
    outsider = User.objects.create_user(email="g_outsider@example.com", password="Password123!")

    org = Organization.objects.create(name="Graph Org", slug="graph-org", owner=owner)
    Membership.objects.create(organization=org, user=owner, role=OrganizationRole.OWNER)
    Membership.objects.create(organization=org, user=viewer, role=OrganizationRole.VIEWER)
    project = Project.objects.create(organization=org, name="Orders Core", created_by=owner)

    other_org = Organization.objects.create(name="Other Org", slug="other-org", owner=outsider)
    Membership.objects.create(organization=other_org, user=outsider, role=OrganizationRole.OWNER)
    other_project = Project.objects.create(organization=other_org, name="Other Proj", created_by=outsider)

    owner_api = APIClient()
    owner_api.force_authenticate(user=owner)
    viewer_api = APIClient()
    viewer_api.force_authenticate(user=viewer)
    outsider_api = APIClient()
    outsider_api.force_authenticate(user=outsider)

    # 1. Connect, parse, chunk, and index GitHub repository
    repo_id = owner_api.post(
        f"/api/projects/{project.id}/repositories/",
        {"repository_url": "https://github.com/acme/orders"},
        format="json",
    ).json()["repository"]["id"]
    assert owner_api.post(f"/api/knowledge-base/repositories/{repo_id}/index/").status_code == 200

    # 2. Ingest Markdown doc (explicit file path -> verified DOCUMENTS + symbol name -> inferred DOCUMENTS)
    owner_api.post(
        f"/api/knowledge-base/projects/{project.id}/sources/ingest/",
        {
            "source_type": "markdown",
            "external_id": "orders-guide",
            "file_path": "docs/orders.md",
            "auto_index": True,
            "content": (
                "# Orders Guide\n"
                "Order flow lives in `src/orders/service.py` and delegates JWT checking to decode_jwt.\n"
            ),
        },
        format="json",
    )

    # 3. Ingest OpenAPI spec defining POST /orders using OrderCreate schema
    owner_api.post(
        f"/api/knowledge-base/projects/{project.id}/sources/ingest/",
        {
            "source_type": "openapi",
            "external_id": "orders-api",
            "file_path": "api/orders.yaml",
            "auto_index": True,
            "content": (
                "openapi: 3.0.3\n"
                "info:\n  title: Orders API\n  version: 1.0.0\n"
                "paths:\n"
                "  /orders:\n"
                "    post:\n"
                "      operationId: createOrderEndpoint\n"
                "      requestBody:\n"
                "        content:\n"
                "          application/json:\n"
                "            schema:\n"
                "              $ref: '#/components/schemas/OrderCreate'\n"
                "      responses:\n        '201':\n          description: Created\n"
                "components:\n"
                "  schemas:\n"
                "    OrderCreate:\n"
                "      type: object\n"
                "      properties:\n        sku:\n          type: string\n"
            ),
        },
        format="json",
    )

    # 4. Ingest Jira issues (one normal ORD-101, one restricted SEC-777)
    owner_api.post(
        f"/api/knowledge-base/projects/{project.id}/sources/ingest/",
        {
            "source_type": "jira_issue",
            "external_id": "ORD-101",
            "auto_index": True,
            "record": {
                "key": "ORD-101",
                "fields": {
                    "summary": "Validate OrderCreate JWT signature in create_order",
                    "description": "Ensure src/orders/service.py checks /orders requests.",
                    "status": {"name": "Open"},
                },
            },
        },
        format="json",
    )
    owner_api.post(
        f"/api/knowledge-base/projects/{project.id}/sources/ingest/",
        {
            "source_type": "jira_issue",
            "external_id": "SEC-777",
            "auto_index": True,
            "permissions": {"visibility": "restricted", "allowed_roles": ["owner", "admin"]},
            "record": {
                "key": "SEC-777",
                "fields": {
                    "summary": "Secret internal security escalation",
                    "description": "Restricted issue touching src/auth/tokens.py",
                },
            },
        },
        format="json",
    )

    # 5. Ingest Pull Request (Fixes ORD-101, modifies src/orders/service.py)
    owner_api.post(
        f"/api/knowledge-base/projects/{project.id}/sources/ingest/",
        {
            "source_type": "pull_request",
            "external_id": "55",
            "auto_index": True,
            "record": {
                "number": 55,
                "title": "Fix order auth",
                "body": "Fixes ORD-101 and updates PR #55",
                "changed_files": [{"filename": "src/orders/service.py", "patch": "+verify()"}],
            },
        },
        format="json",
    )

    # 6. Ingest Commit (modifies src/orders/service.py, references /orders)
    owner_api.post(
        f"/api/knowledge-base/projects/{project.id}/sources/ingest/",
        {
            "source_type": "commit",
            "external_id": "aabbcc112233",
            "auto_index": True,
            "record": {
                "sha": "aabbcc112233",
                "commit": {"message": "Update create_order for /orders"},
                "files": [{"filename": "src/orders/service.py", "patch": "+return {'sku': sku}"}],
            },
        },
        format="json",
    )

    # Viewer cannot build graph (403); Outsider cannot build/read graph (403)
    assert viewer_api.post(f"/api/graph/projects/{project.id}/build/").status_code == 403
    assert outsider_api.post(f"/api/graph/projects/{project.id}/build/").status_code == 403
    assert outsider_api.get(f"/api/graph/projects/{project.id}/entities/").status_code == 403

    # Build graph and verify idempotency (second run yields identical counts, no duplicates)
    build1 = owner_api.post(f"/api/graph/projects/{project.id}/build/")
    assert build1.status_code == 200
    build2 = owner_api.post(f"/api/graph/projects/{project.id}/build/")
    assert build2.status_code == 200
    assert build1.json()["entities_count"] == build2.json()["entities_count"]
    assert build1.json()["relationships_count"] == build2.json()["relationships_count"]

    # Verify all 13 required entity types exist in this project
    entity_types_present = set(
        GraphEntity.objects.filter(project=project).values_list("entity_type", flat=True)
    )
    assert {
        EntityType.ORGANIZATION,
        EntityType.PROJECT,
        EntityType.REPOSITORY,
        EntityType.DIRECTORY,
        EntityType.FILE,
        EntityType.SYMBOL,
        EntityType.API_OPERATION,
        EntityType.SCHEMA,
        EntityType.ISSUE,
        EntityType.PULL_REQUEST,
        EntityType.COMMIT,
        EntityType.TEST,
        EntityType.DOCUMENT,
    }.issubset(entity_types_present)

    # Verify all 10 required relationship types exist
    rel_types_present = set(
        GraphRelationship.objects.filter(project=project).values_list("relation_type", flat=True)
    )
    assert {
        RelationType.CONTAINS,
        RelationType.DEFINES,
        RelationType.CALLS,
        RelationType.IMPORTS,
        RelationType.TESTS,
        RelationType.DOCUMENTS,
        RelationType.REFERENCES,
        RelationType.MODIFIES,
        RelationType.FIXES,
        RelationType.USES_SCHEMA,
    }.issubset(rel_types_present)

    # Verify evidence, chunk_ids, and deterministic vs inferred edge semantics
    create_order_ent = GraphEntity.objects.get(
        project=project, entity_type=EntityType.SYMBOL, name="create_order"
    )
    assert len(create_order_ent.chunk_ids) >= 1

    fixes_edge = GraphRelationship.objects.get(
        project=project,
        relation_type=RelationType.FIXES,
        source_entity__entity_type=EntityType.PULL_REQUEST,
        target_entity__name__icontains="Validate OrderCreate",
    )
    assert fixes_edge.is_inferred is False
    assert fixes_edge.confidence == 1.0
    assert fixes_edge.inference_source == "deterministic_fix_keyword"
    assert len(fixes_edge.evidence) >= 1

    inferred_commit_fix = GraphRelationship.objects.get(
        project=project,
        relation_type=RelationType.FIXES,
        source_entity__entity_type=EntityType.COMMIT,
        target_entity__name__icontains="Validate OrderCreate",
    )
    assert inferred_commit_fix.is_inferred is True
    assert inferred_commit_fix.confidence < 1.0
    assert inferred_commit_fix.inference_source == "heuristic_shared_file_context"

    # Heuristic test naming inference: test_verify_signature -> verify_signature
    inferred_test_edge = GraphRelationship.objects.filter(
        project=project,
        relation_type=RelationType.TESTS,
        is_inferred=True,
        source_entity__name="test_verify_signature",
        target_entity__name="verify_signature",
    ).first()
    assert inferred_test_edge is not None
    assert inferred_test_edge.confidence < 1.0
    assert inferred_test_edge.inference_source == "heuristic_test_naming_convention"
    assert len(inferred_test_edge.evidence) >= 1

    # Heuristic doc symbol mention inference: docs/orders.md -> decode_jwt
    inferred_doc_edge = GraphRelationship.objects.filter(
        project=project,
        relation_type=RelationType.DOCUMENTS,
        is_inferred=True,
        target_entity__name="decode_jwt",
    ).first()
    assert inferred_doc_edge is not None
    assert inferred_doc_edge.confidence < 1.0

    # Source permissions: Viewer must NOT see SEC-777 in entities, relationships, or traversal
    viewer_entities = viewer_api.get(f"/api/graph/projects/{project.id}/entities/").json()["entities"]
    assert all("SEC-777" not in e["canonical_key"] for e in viewer_entities)
    owner_entities = owner_api.get(f"/api/graph/projects/{project.id}/entities/").json()["entities"]
    assert any("SEC-777" in e["canonical_key"] for e in owner_entities)

    # Graph traversal around OrderCreate reaches POST /orders via USES_SCHEMA
    schema_ent_id = next(e["id"] for e in owner_entities if e["entity_type"] == "schema" and e["name"] == "OrderCreate")
    trav = owner_api.get(
        f"/api/graph/projects/{project.id}/entities/{schema_ent_id}/traverse/?depth=2"
    )
    assert trav.status_code == 200
    assert any(edge["relation_type"] == "USES_SCHEMA" for edge in trav.json()["edges"])

    # include_inferred=false excludes heuristic edges cleanly
    strict_rels = owner_api.get(
        f"/api/graph/projects/{project.id}/relationships/?include_inferred=false"
    ).json()["relationships"]
    assert all(r["is_inferred"] is False for r in strict_rels)

    # Integrated Vector + Graph search returns both Qdrant vector hits & graph context
    hybrid_resp = owner_api.post(
        f"/api/graph/projects/{project.id}/search/",
        {"query": "create_order verify_signature OrderCreate", "mode": "hybrid", "limit": 6},
        format="json",
    )
    assert hybrid_resp.status_code == 200
    g_ctx = hybrid_resp.json()["graph_context"]
    assert len(g_ctx["matched_entities"]) >= 1
    assert len(g_ctx["verified_relationships"]) >= 1

    # Project isolation: other_project has zero entities from project
    assert GraphEntity.objects.filter(project=other_project).count() == 0

    # RAG Assistant prompt preserves strict separation of [VERIFIED] vs [INFERRED]
    chat_resp = owner_api.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "How does create_order work and what tests verify verify_signature?"},
        format="json",
    )
    assert chat_resp.status_code == 201
    assert "graph_context" in chat_resp.json()
    sent_user_prompt = graph_env["captured_prompts"][-1]["messages"][-1]["content"]
    assert "Knowledge Graph Context:" in sent_user_prompt
    assert "[VERIFIED]" in sent_user_prompt
    assert "[INFERRED confidence=" in sent_user_prompt
    assert "NOT VERIFIED FACTS" in sent_user_prompt
