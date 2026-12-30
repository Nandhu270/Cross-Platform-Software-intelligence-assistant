"""End-to-end tests for Jira URL parsing, ADF extraction, REST v3/v2 client, sync lifecycle, Knowledge Graph linking, and change-impact RAG."""

import json

import httpx
import pytest
from django.contrib.auth import get_user_model
from qdrant_client import QdrantClient
from rest_framework.test import APIClient

from apps.ingestion.models import JiraConnection, JiraSyncSource, Repository, RepositoryProvider, SourceFile
from apps.ingestion.services.jira_auth_service import resolve_jira_credentials
from apps.ingestion.services.jira_service import sync_jira_source
from apps.knowledge_base.models import (
    CacheTier,
    DocumentChunk,
    ExternalSourceDocument,
    ExternalSourceType,
    VectorIndexEntry,
)
from apps.knowledge_base.services import hybrid_search_service, indexing_service
from apps.knowledge_base.services.embedding_service import EmbeddingService
from apps.knowledge_base.services.indexing_service import index_repository_chunks
from apps.knowledge_base.services.multi_source_service import ingest_external_source
from apps.knowledge_base.services.qdrant_service import QdrantService
from apps.knowledge_base.services.sparse_encoder import CodeAwareSparseEncoder
from apps.knowledge_graph.models import EntityType, GraphEntity, GraphRelationship, RelationType
from apps.knowledge_graph.services.graph_builder import build_project_knowledge_graph
from apps.organizations.models import Membership, Organization, OrganizationRole
from apps.parsing.services.parsing_service import parse_repository_documents
from apps.projects.models import Project
from core.chunking.config import ChunkingConfig
from core.chunking.models import canonical_document_from_parse_result
from core.chunking.strategies.record_chunker import SoftwareRecordChunker
from core.chunking.tokenizer import TokenCounter
from core.ingestion.jira_client import (
    JiraClient,
    JiraForbiddenError,
    JiraNotFoundError,
    JiraRateLimitError,
    JiraUnauthorizedError,
    extract_adf_text,
)
from core.ingestion.jira_url import (
    InvalidJiraUrlError,
    extract_jira_issue_keys,
    extract_jira_urls,
    parse_jira_target,
)
from core.parsing.document_parsers.record_parsers import JiraIssueParser
from core.rag.groq_adapter import GroqLLMProvider
from core.storage.factory import get_storage_backend

User = get_user_model()


class JiraDeterministicEmbedder:
    """Deterministic unit-test embedding provider routing Jira/multipart vs PR/overflow concepts."""

    def __init__(self, dim: int = 1024) -> None:
        self.dimension = dim
        self.provider_name = "cloudflare"
        self.model_name = "@cf/baai/bge-m3"
        self.batch_size = 32

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            vec = [0.02] * self.dimension
            low = text.lower()
            if "multipart" in low or "routeservice" in low or "duplicate" in low or "pay-404" in low:
                vec[0] = 1.0
            if "overflow" in low or "dhis2-22726" in low or "integer" in low:
                vec[1] = 1.0
            vectors.append(vec)
        return vectors

    def embed_query(self, query: str) -> list[float]:
        return self.embed_texts([query])[0]


def test_parse_jira_target_variants_and_security():
    cloud = parse_jira_target("https://dhis2.atlassian.net/browse/DHIS2-22596")
    assert cloud.base_url == "https://dhis2.atlassian.net"
    assert cloud.target_type == "issue"
    assert cloud.issue_key == "DHIS2-22596"
    assert cloud.project_key == "DHIS2"

    board = parse_jira_target(
        "https://acme.atlassian.net/jira/software/projects/PAY/boards/4?selectedIssue=PAY-404"
    )
    assert board.base_url == "https://acme.atlassian.net"
    assert board.target_type == "issue"
    assert board.issue_key == "PAY-404"

    server_subpath = parse_jira_target("https://jira.example.org/jira/browse/CORE-77")
    assert server_subpath.base_url == "https://jira.example.org/jira"
    assert server_subpath.issue_key == "CORE-77"

    project_target = parse_jira_target(
        "https://acme.atlassian.net/jira/software/projects/PAY/issues"
    )
    assert project_target.target_type == "project"
    assert project_target.project_key == "PAY"
    assert 'project = "PAY"' in project_target.jql

    bare_key = parse_jira_target("PAY-404", default_base_url="https://acme.atlassian.net/")
    assert bare_key.issue_key == "PAY-404"
    assert bare_key.normalized_url == "https://acme.atlassian.net/browse/PAY-404"

    with pytest.raises(InvalidJiraUrlError):
        parse_jira_target("http://127.0.0.1:8080/browse/TEST-1")
    with pytest.raises(InvalidJiraUrlError):
        parse_jira_target("https://user:secret@acme.atlassian.net/browse/TEST-1")

    keys = extract_jira_issue_keys("Fix DHIS2-22596 using UTF-8 and SHA-256 plus PROJ-99")
    assert keys == ["DHIS2-22596", "PROJ-99"]
    assert extract_jira_urls("Check https://dhis2.atlassian.net/browse/DHIS2-22596.") == [
        "https://dhis2.atlassian.net/browse/DHIS2-22596"
    ]


def test_adf_extraction_and_jira_parser_chunker():
    adf_doc = {
        "type": "doc",
        "version": 1,
        "content": [
            {"type": "heading", "attrs": {"level": 2}, "content": [{"type": "text", "text": "Problem"}]},
            {
                "type": "paragraph",
                "content": [
                    {"type": "text", "text": "Multipart uploads fail in "},
                    {
                        "type": "text",
                        "text": "RouteService",
                        "marks": [{"type": "link", "attrs": {"href": "https://example.com/RouteService"}}],
                    },
                ],
            },
            {
                "type": "codeBlock",
                "attrs": {"language": "java"},
                "content": [{"type": "text", "text": "DataBufferUtils.readInputStream(...)"}],
            },
            {
                "type": "bulletList",
                "content": [
                    {"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Part sent twice"}]}]}
                ],
            },
        ],
    }
    text = extract_adf_text(adf_doc)
    assert "## Problem" in text
    assert "[RouteService](https://example.com/RouteService)" in text
    assert "```java\nDataBufferUtils.readInputStream(...)\n```" in text
    assert "- Part sent twice" in text

    issue_payload = {
        "key": "PAY-101",
        "id": "10101",
        "url": "https://acme.atlassian.net/browse/PAY-101",
        "fields": {
            "summary": "Fix duplicate multipart file part forwarding",
            "description": adf_doc,
            "status": {"name": "Open"},
            "priority": {"name": "High"},
            "issuetype": {"name": "Bug"},
            "labels": ["routing", "multipart"],
            "components": [{"name": "Route API"}],
            "fixVersions": [{"name": "v2.42"}],
            "assignee": {"displayName": "Alice Dev"},
            "reporter": {"displayName": "Bob QA"},
            "created": "2026-12-01T10:00:00Z",
            "updated": "2026-12-02T12:00:00Z",
            "comment": {
                "comments": [
                    {
                        "id": "c1",
                        "author": {"displayName": "Alice Dev"},
                        "created": "2026-12-02T11:00:00Z",
                        "body": {
                            "type": "doc",
                            "content": [
                                {"type": "paragraph", "content": [{"type": "text", "text": "Check RouteService.java line 42."}]}
                            ],
                        },
                    }
                ]
            },
        },
    }
    parsed = JiraIssueParser().parse(
        document_id="doc-1",
        file_path="jira/PAY-101.json",
        content=json.dumps(issue_payload),
        language="json",
        document_type="jira_issue",
    )
    assert parsed.status == "parsed"
    assert parsed.source_metadata["components"] == ["Route API"]
    assert "Check RouteService.java line 42." in parsed.source_metadata["comments"][0]["body"]

    canonical = canonical_document_from_parse_result(
        parsed,
        project_id="proj-1",
        organization_id="org-1",
        repository_id="repo-1",
        content=json.dumps(issue_payload),
    )
    chunks = SoftwareRecordChunker().chunk(
        canonical, config=ChunkingConfig(), token_counter=TokenCounter()
    )
    assert len(chunks) >= 2
    assert any("Route API" in c.content for c in chunks)
    assert any("Check RouteService.java line 42." in c.content for c in chunks)


def test_jira_client_v3_v2_fallback_and_errors():
    seen_headers = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        path = request.url.path
        if "/rest/api/3/issue/AUTH-1" in path:
            return httpx.Response(401, json={"errorMessages": ["Unauthorized"]})
        if "/rest/api/3/issue/FORB-1" in path:
            return httpx.Response(403, json={"errorMessages": ["Forbidden"]})
        if "/rest/api/3/issue/RATE-1" in path:
            return httpx.Response(429, json={"errorMessages": ["Rate limited"]})
        if "/rest/api/3/issue/HTML-1" in path:
            return httpx.Response(200, text="<html><body>Sign in to Jira</body></html>", headers={"content-type": "text/html"})
        if "/rest/api/3/issue/V2ONLY-1" in path:
            return httpx.Response(404, json={"message": "No v3 endpoint"})
        if "/rest/api/2/issue/V2ONLY-1" in path:
            return httpx.Response(200, json={"key": "V2ONLY-1", "fields": {"summary": "Server v2 issue"}})
        if "/rest/api/3/issue/MISS-1" in path or "/rest/api/2/issue/MISS-1" in path:
            return httpx.Response(404, json={"errorMessages": ["Issue does not exist"]})
        return httpx.Response(200, json={"key": "OK-1", "fields": {"summary": "Cloud v3 issue"}})

    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(transport=transport)

    basic_client = JiraClient(
        base_url="https://acme.atlassian.net",
        email="alice@acme.com",
        api_token="tok-123",
        auth_type="basic",
        max_retries=0,
        client=http_client,
    )
    ok = basic_client.get_issue("OK-1")
    assert ok["key"] == "OK-1"
    assert ok["url"] == "https://acme.atlassian.net/browse/OK-1"
    assert seen_headers[-1]["authorization"].startswith("Basic ")

    v2 = basic_client.get_issue("V2ONLY-1")
    assert v2["fields"]["summary"] == "Server v2 issue"

    with pytest.raises(JiraUnauthorizedError):
        basic_client.get_issue("AUTH-1")
    with pytest.raises(JiraForbiddenError):
        basic_client.get_issue("FORB-1")
    with pytest.raises(JiraRateLimitError):
        basic_client.get_issue("RATE-1")
    with pytest.raises(JiraUnauthorizedError):
        basic_client.get_issue("HTML-1")
    with pytest.raises(JiraNotFoundError):
        basic_client.get_issue("MISS-1")

    bearer_client = JiraClient(
        base_url="https://jira.example.org",
        api_token="pat-xyz",
        auth_type="bearer",
        max_retries=0,
        client=http_client,
    )
    bearer_client.get_issue("OK-1")
    assert seen_headers[-1]["authorization"] == "Bearer pat-xyz"


@pytest.mark.django_db
def test_jira_api_connection_sync_cleanup_and_knowledge_graph_impact(monkeypatch, tmp_path, settings):
    settings.LOCAL_STORAGE_ROOT = str(tmp_path / "storage")
    settings.INGESTION_AUTO_INDEX_ON_SYNC = True
    settings.GROQ_API_KEY = "gsk_test"
    settings.GROQ_MODEL = "openai/gpt-oss-20b"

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
        dense_provider=JiraDeterministicEmbedder(),
        sparse_encoder=CodeAwareSparseEncoder(),
    )

    monkeypatch.setattr(hybrid_search_service, "get_embedding_service", lambda: embedder)
    monkeypatch.setattr(hybrid_search_service, "get_qdrant_service", lambda: qdrant)
    monkeypatch.setattr(indexing_service, "get_embedding_service", lambda: embedder)
    monkeypatch.setattr(indexing_service, "get_qdrant_service", lambda: qdrant)

    user = User.objects.create_user(
        email="jira_dev@example.com",
        password="StrongPassword123!",
    )
    org = Organization.objects.create(name="Acme Org", slug="acme-org", owner=user)
    Membership.objects.create(user=user, organization=org, role=OrganizationRole.OWNER)
    project = Project.objects.create(
        organization=org, name="Route App", created_by=user
    )

    # 1. Seed a connected GitHub repo with production file + test file
    repo = Repository.objects.create(
        project=project,
        connected_by=user,
        provider=RepositoryProvider.GITHUB,
        repository_url="https://github.com/acme/route-app",
        repository_identifier="acme/route-app",
        default_branch="main",
        latest_commit_sha="deadbeef1234",
        connection_status="synced",
    )
    storage = get_storage_backend(backend_name="local", local_root=str(tmp_path / "storage"))
    code_files = [
        (
            "src/route/RouteService.py",
            "RouteService.py",
            "class RouteService:\n"
            "    def forward_multipart(self, parts):\n"
            "        # Bug area: duplicates multipart part if buffered twice\n"
            "        return [p for p in parts for _ in (1, 2)]\n",
        ),
        (
            "tests/test_route_service.py",
            "test_route_service.py",
            "from src.route.RouteService import RouteService\n\n"
            "def test_forward_multipart():\n"
            "    svc = RouteService()\n"
            "    assert svc.forward_multipart(['a']) == ['a']\n",
        ),
    ]
    for fpath, fname, content in code_files:
        storage.save(f"repos/{repo.id}/{fpath}", content.encode("utf-8"))
        sf = SourceFile.objects.create(
            repository=repo,
            file_path=fpath,
            file_name=fname,
            extension="py",
            detected_language="python",
            storage_key=f"repos/{repo.id}/{fpath}",
            source_commit_sha="deadbeef1234",
            processing_status="stored",
        )
    parse_repository_documents(user=user, repository_id=repo.id, storage=storage)

    index_repository_chunks(
        user=user,
        repository_id=repo.id,
        storage=storage,
        embedding_service=embedder,
        qdrant_service=qdrant,
    )

    # 2. Save Jira credentials via API and verify token encryption & zero leakage
    client = APIClient()
    client.force_authenticate(user=user)

    def mock_jira_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/myself"):
            return httpx.Response(200, json={"displayName": "Jira Dev", "emailAddress": "jira_dev@example.com"})
        if request.url.path.endswith("/issue/PAY-404"):
            return httpx.Response(
                200,
                json={
                    "key": "PAY-404",
                    "id": "40400",
                    "fields": {
                        "summary": "RouteService duplicates multipart parts on upload",
                        "description": {
                            "type": "doc",
                            "content": [
                                {
                                    "type": "paragraph",
                                    "content": [
                                        {
                                            "type": "text",
                                            "text": "When forwarding files in RouteService.py via forward_multipart, each part arrives twice.",
                                        }
                                    ],
                                }
                            ],
                        },
                        "status": {"name": "To Do"},
                        "priority": {"name": "High"},
                        "issuetype": {"name": "Bug"},
                        "labels": ["multipart"],
                        "components": [{"name": "Routing"}],
                        "created": "2026-12-18T10:00:00Z",
                        "updated": "2026-12-18T10:05:00Z",
                        "comment": {"comments": []},
                    },
                },
            )
        if request.url.path.endswith("/issue/DHIS2-22726"):
            return httpx.Response(
                200,
                json={
                    "key": "DHIS2-22726",
                    "id": "22726",
                    "fields": {
                        "summary": "Do not cap ADE integer values",
                        "description": "Integer overflow when capping analytics values.",
                        "status": {"name": "Open"},
                        "issuetype": {"name": "Bug"},
                        "created": "2026-12-10T08:00:00Z",
                        "updated": "2026-12-10T09:00:00Z",
                        "comment": {"comments": []},
                    },
                },
            )
        return httpx.Response(404, json={"errorMessages": ["Not found"]})

    mock_http = httpx.Client(transport=httpx.MockTransport(mock_jira_handler))
    monkeypatch.setattr(
        "apps.ingestion.services.jira_auth_service.JiraClient",
        lambda **kwargs: JiraClient(**kwargs, client=mock_http),
    )
    monkeypatch.setattr(
        "apps.ingestion.services.jira_service.JiraClient",
        lambda **kwargs: JiraClient(**kwargs, client=mock_http),
    )
    monkeypatch.setattr(
        "apps.assistant.services.jira_impact_service.JiraClient",
        lambda **kwargs: JiraClient(**kwargs, client=mock_http),
    )

    conn_res = client.post(
        "/api/ingestion/jira/connections/",
        {
            "base_url": "https://acme.atlassian.net",
            "email": "jira_dev@example.com",
            "api_token": "super-secret-jira-token",
            "auth_type": "basic",
        },
        format="json",
    )
    assert conn_res.status_code == 201
    assert "super-secret-jira-token" not in json.dumps(conn_res.data)
    assert conn_res.data["connection"]["has_token"] is True
    resolved = resolve_jira_credentials(user=user, base_url="https://acme.atlassian.net")
    assert resolved["api_token"] == "super-secret-jira-token"

    # 3. Sync new Jira issue link via API (no PR fixes PAY-404 yet!)
    sync_res = client.post(
        f"/api/projects/{project.id}/jira/sources/",
        {"jira_url": "https://acme.atlassian.net/browse/PAY-404"},
        format="json",
    )
    assert sync_res.status_code == 201
    assert sync_res.data["source"]["issue_key"] == "PAY-404"
    assert sync_res.data["source"]["connection_status"] == "synced"
    assert sync_res.data["graph_summary"]["entities_count"] >= 4

    # Verify Knowledge Graph automatically linked PAY-404 -> RouteService.py (inferred!) and tests
    issue_ent = GraphEntity.objects.get(
        project=project,
        entity_type=EntityType.ISSUE,
        canonical_key="ext:jira_issue:jira:PAY-404",
    )
    inferred_edges = GraphRelationship.objects.filter(
        project=project,
        source_entity=issue_ent,
        is_inferred=True,
    )
    assert inferred_edges.exists()
    assert any(rel.target_entity.name == "RouteService.py" for rel in inferred_edges)

    # 4. Ask AI Assistant what files to change & what to modify for PAY-404
    captured_prompts = []

    def groq_handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        captured_prompts.append(payload)
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-oss-20b",
                "choices": [
                    {
                        "message": {
                            "content": (
                                "Observed in [C1]: Jira issue PAY-404 reports duplicate multipart parts in RouteService.py.\n"
                                "Inference based on [C2] and [C3]: Change forward_multipart in src/route/RouteService.py so each part is forwarded once, and update tests/test_route_service.py."
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 200, "completion_tokens": 50, "total_tokens": 250},
            },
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

    chat_res = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "For PAY-404, which file needs to change and what change is needed?"},
        format="json",
    )
    assert chat_res.status_code in {200, 201}
    prompt_user_msg = captured_prompts[-1]["messages"][-1]["content"]
    assert "PAY-404" in prompt_user_msg
    assert "RouteService.py" in prompt_user_msg
    assert "test_route_service.py" in prompt_user_msg
    assert "No PR or commit fixing PAY-404" in prompt_user_msg
    assert len(chat_res.data["assistant_message"]["citations"]) >= 1

    # 5. Seed PR referencing DHIS2-22726 and paste Jira URL directly in chat (on-demand Jira fetch!)
    pr_payload = json.dumps(
        {
            "number": 26636,
            "title": "fix: Do not cap ADE integer values [DHIS2-22726]",
            "body": "Fixes DHIS2-22726 integer overflow.",
            "state": "open",
            "head_branch": "fix/DHIS2-22726-ade-integer-overflow",
            "base_branch": "master",
            "changed_files": [],
        }
    ).encode("utf-8")
    ingest_external_source(
        user=user,
        project_id=project.id,
        source_type=ExternalSourceType.PULL_REQUEST,
        external_id="pr:acme/route-app#26636",
        raw_bytes=pr_payload,
        file_path="github/PR-26636.json",
        title="PR #26636: fix: Do not cap ADE integer values [DHIS2-22726]",
        source_url="https://github.com/acme/route-app/pull/26636",
        repository_id=repo.id,
        auto_index=True,
        extra_metadata={"pr_number": "26636", "head_branch": "fix/DHIS2-22726-ade-integer-overflow"},
        embedding_service=embedder,
        qdrant_service=qdrant,
    )

    ondemand_res = client.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Check https://dhis2.atlassian.net/browse/DHIS2-22726 and tell me if any PR links to it"},
        format="json",
    )
    assert ondemand_res.status_code in {200, 201}
    assert ExternalSourceDocument.objects.filter(
        project=project,
        source_type=ExternalSourceType.JIRA_ISSUE,
        external_id="jira:DHIS2-22726",
    ).exists()
    dhis_ent = GraphEntity.objects.get(
        project=project,
        entity_type=EntityType.ISSUE,
        canonical_key="ext:jira_issue:jira:DHIS2-22726",
    )
    assert GraphRelationship.objects.filter(
        project=project,
        target_entity=dhis_ent,
        is_inferred=False,
        relation_type__in=[RelationType.FIXES, RelationType.REFERENCES],
    ).exists()

    # 6. Disconnect Jira source cleans up ExternalSourceDocument + DocumentChunk + JiraSyncSource + Qdrant vectors
    pay_chunk_ids = set(
        DocumentChunk.objects.filter(
            project=project, external_source__external_id="jira:PAY-404"
        ).values_list("chunk_id", flat=True)
    )
    assert len(pay_chunk_ids) >= 1
    before_points = qdrant.retrieve_chunks(
        tenant_id=str(org.id), project_id=str(project.id), limit=100
    )
    assert {p["payload"]["chunk_id"] for p in before_points} & pay_chunk_ids == pay_chunk_ids

    src_id = sync_res.data["source"]["id"]
    del_res = client.delete(f"/api/projects/{project.id}/jira/sources/{src_id}/")
    assert del_res.status_code == 200
    assert not JiraSyncSource.objects.filter(id=src_id).exists()
    assert not ExternalSourceDocument.objects.filter(
        project=project, external_id="jira:PAY-404"
    ).exists()
    after_points = qdrant.retrieve_chunks(
        tenant_id=str(org.id), project_id=str(project.id), limit=100
    )
    assert not ({p["payload"]["chunk_id"] for p in after_points} & pay_chunk_ids)


@pytest.mark.django_db
def test_ondemand_pr_discovery_for_jira_issue_uses_real_github_client(monkeypatch, settings):
    settings.GITHUB_ON_DEMAND_LOOKUP_ENABLED = True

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
        dense_provider=JiraDeterministicEmbedder(),
        sparse_encoder=CodeAwareSparseEncoder(),
    )

    user = User.objects.create_user(email="gh_jira@example.com", password="StrongPassword123!")
    org = Organization.objects.create(name="GH Org", slug="gh-org", owner=user)
    Membership.objects.create(user=user, organization=org, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="GH Jira App", created_by=user)
    Repository.objects.create(
        project=project,
        connected_by=user,
        provider=RepositoryProvider.GITHUB,
        repository_url="https://github.com/acme/dhis-app",
        repository_identifier="acme/dhis-app",
        default_branch="master",
        connection_status="synced",
    )

    def github_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/search/issues":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "number": 26700,
                            "title": "fix: Handle DHIS2-22799 gracefully",
                            "state": "open",
                            "html_url": "https://github.com/acme/dhis-app/pull/26700",
                            "pull_request": {"url": "https://api.github.com/repos/acme/dhis-app/pulls/26700"},
                        }
                    ]
                },
            )
        if path == "/repos/acme/dhis-app/pulls/26700":
            return httpx.Response(
                200,
                json={
                    "number": 26700,
                    "title": "fix: Handle DHIS2-22799 gracefully",
                    "body": "Fixes DHIS2-22799.",
                    "state": "open",
                    "html_url": "https://github.com/acme/dhis-app/pull/26700",
                    "created_at": "2026-12-18T10:00:00Z",
                    "updated_at": "2026-12-18T11:00:00Z",
                    "user": {"login": "alice"},
                    "head": {"ref": "fix/DHIS2-22799"},
                    "base": {"ref": "master"},
                },
            )
        if path == "/repos/acme/dhis-app/pulls/26700/files":
            return httpx.Response(
                200,
                json=[
                    {
                        "filename": "src/App.java",
                        "status": "modified",
                        "additions": 2,
                        "deletions": 1,
                        "patch": "@@ -1,2 +1,3 @@\n+ // fixed",
                    }
                ],
            )
        if path in {
            "/repos/acme/dhis-app/pulls/26700/comments",
            "/repos/acme/dhis-app/issues/26700/comments",
        }:
            return httpx.Response(200, json=[])
        return httpx.Response(404, json={})

    from core.ingestion.github_client import GitHubClient

    mock_http = httpx.Client(transport=httpx.MockTransport(github_handler))
    monkeypatch.setattr(
        "apps.assistant.services.jira_impact_service.GitHubClient",
        lambda **kwargs: GitHubClient(**kwargs, http_client=mock_http),
    )

    from apps.assistant.services.jira_impact_service import _fetch_pr_mentions_for_issue_ondemand

    mutated, notes = _fetch_pr_mentions_for_issue_ondemand(
        user=user,
        project=project,
        issue_key="DHIS2-22799",
        embedding_service=embedder,
        qdrant_service=qdrant,
    )
    assert mutated is True
    assert any("PR #26700" in n for n in notes)
    assert ExternalSourceDocument.objects.filter(
        project=project,
        source_type=ExternalSourceType.PULL_REQUEST,
        external_id="ondemand:pr-26700",
    ).exists()


@pytest.mark.django_db
def test_multiturn_jira_followup_with_typo_fetches_missing_files_from_github(monkeypatch, settings):
    """Reproduces the DHIS2-22801 multi-turn failure:
    Turn 1 asks for summary of DHIS2-22801;
    Turn 2 asks a >10 word typo followup 'In whuch file i need to do the change in my project'
    without naming DHIS2-22801 or DorisSqlBuilder.java directly, while DorisSqlBuilder.java and
    AnalyticsTable.java were NOT in the initial 1,000 synced files (only AnalyticsTableHook.java was).
    """
    settings.GITHUB_ON_DEMAND_LOOKUP_ENABLED = True
    settings.INGESTION_AUTO_INDEX_ON_SYNC = True
    settings.GROQ_API_KEY = "gsk_test"
    settings.GROQ_MODEL = "openai/gpt-oss-20b"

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
        dense_provider=JiraDeterministicEmbedder(),
        sparse_encoder=CodeAwareSparseEncoder(),
    )
    monkeypatch.setattr(hybrid_search_service, "get_embedding_service", lambda: embedder)
    monkeypatch.setattr(hybrid_search_service, "get_qdrant_service", lambda: qdrant)
    monkeypatch.setattr(indexing_service, "get_embedding_service", lambda: embedder)
    monkeypatch.setattr(indexing_service, "get_qdrant_service", lambda: qdrant)

    user = User.objects.create_user(email="doris_dev@example.com", password="StrongPassword123!")
    org = Organization.objects.create(name="DHIS Org", slug="dhis-org", owner=user)
    Membership.objects.create(user=user, organization=org, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="DHIS2 Core", created_by=user)
    repo = Repository.objects.create(
        project=project,
        connected_by=user,
        provider=RepositoryProvider.GITHUB,
        repository_url="https://github.com/dhis2/dhis2-core",
        repository_identifier="dhis2/dhis2-core",
        default_branch="master",
        latest_commit_sha="abc12345",
        connection_status="synced",
    )

    # Seed ONLY decoy local files (AnalyticsTableHook.java & README.md), NOT DorisSqlBuilder.java or AnalyticsTable.java
    ingest_external_source(
        user=user,
        project_id=project.id,
        source_type=ExternalSourceType.MARKDOWN,
        external_id="README.md",
        file_path="README.md",
        title="README.md",
        raw_bytes=b"# DHIS2 Core\nAnalytics platform project in Java.",
        repository_id=repo.id,
        auto_index=True,
        embedding_service=embedder,
        qdrant_service=qdrant,
    )
    ingest_external_source(
        user=user,
        project_id=project.id,
        source_type=ExternalSourceType.MARKDOWN,
        external_id="hook-stub",
        file_path="dhis-2/dhis-api/src/main/java/org/hisp/dhis/analytics/AnalyticsTableHook.java",
        title="AnalyticsTableHook.java",
        raw_bytes=b"public interface AnalyticsTableHook { void executeAnalyticsTableSql(); }",
        repository_id=repo.id,
        auto_index=True,
        embedding_service=embedder,
        qdrant_service=qdrant,
    )

    # Seed DHIS2-22801 Jira issue referencing DorisSqlBuilder.toPartitionString & AnalyticsTable.toTablePartition
    ingest_external_source(
        user=user,
        project_id=project.id,
        source_type=ExternalSourceType.JIRA_ISSUE,
        external_id="jira:DHIS2-22801",
        file_path="jira/DHIS2-22801.json",
        title="DHIS2-22801: Doris analytics partitions have the wrong year and keep the staging suffix",
        source_url="https://dhis2.atlassian.net/browse/DHIS2-22801",
        raw_bytes=json.dumps(
            {
                "key": "DHIS2-22801",
                "id": "22801",
                "fields": {
                    "summary": "Doris analytics partitions have the wrong year and keep the staging suffix",
                    "description": (
                        "1. DorisSqlBuilder.toPartitionString creates the partition for year Y with values less than (Y).\n"
                        "2. AnalyticsTable.toTablePartition uses the staging name analytics_event_x_2025_temp.\n"
                        "Fix: Use the year plus one as the partition bound and use the main partition name."
                    ),
                    "status": {"name": "Open"},
                    "issuetype": {"name": "Bug"},
                    "components": [{"name": "[API] Analytics"}],
                },
            }
        ).encode("utf-8"),
        auto_index=True,
        extra_metadata={"issue_key": "DHIS2-22801"},
        embedding_service=embedder,
        qdrant_service=qdrant,
    )

    doris_java = (
        "package org.hisp.dhis.db.sql;\n"
        "public class DorisSqlBuilder {\n"
        "  public String toPartitionString(AnalyticsTablePartition partition) {\n"
        "    return \"PARTITION \" + partition.getName() + \" VALUES LESS THAN (\\\"\" + partition.getYear() + \"\\\")\";\n"
        "  }\n"
        "}\n"
    )
    table_java = (
        "package org.hisp.dhis.analytics.table.model;\n"
        "public class AnalyticsTable {\n"
        "  public static String toTablePartition(String tableName, int year) {\n"
        "    return tableName + \"_\" + year;\n"
        "  }\n"
        "}\n"
    )

    def gh_tree_and_blob_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "/git/trees/" in path:
            return httpx.Response(
                200,
                json={
                    "truncated": False,
                    "tree": [
                        {
                            "path": "dhis-2/dhis-support/dhis-support-db-migration/src/main/java/org/hisp/dhis/db/sql/DorisSqlBuilder.java",
                            "type": "blob",
                            "sha": "s1",
                            "size": len(doris_java),
                        },
                        {
                            "path": "dhis-2/dhis-services/dhis-service-analytics/src/main/java/org/hisp/dhis/analytics/table/model/AnalyticsTable.java",
                            "type": "blob",
                            "sha": "s2",
                            "size": len(table_java),
                        },
                    ],
                },
            )
        if path.endswith("DorisSqlBuilder.java"):
            import base64

            return httpx.Response(
                200,
                json={
                    "type": "file",
                    "encoding": "base64",
                    "content": base64.b64encode(doris_java.encode("utf-8")).decode("ascii"),
                    "html_url": "https://github.com/dhis2/dhis2-core/blob/abc12345/dhis-2/dhis-support/dhis-support-db-migration/src/main/java/org/hisp/dhis/db/sql/DorisSqlBuilder.java",
                },
            )
        if path.endswith("AnalyticsTable.java"):
            import base64

            return httpx.Response(
                200,
                json={
                    "type": "file",
                    "encoding": "base64",
                    "content": base64.b64encode(table_java.encode("utf-8")).decode("ascii"),
                    "html_url": "https://github.com/dhis2/dhis2-core/blob/abc12345/dhis-2/dhis-services/dhis-service-analytics/src/main/java/org/hisp/dhis/analytics/table/model/AnalyticsTable.java",
                },
            )
        return httpx.Response(404, json={})

    from core.ingestion.github_client import GitHubClient

    gh_http = httpx.Client(transport=httpx.MockTransport(gh_tree_and_blob_handler))
    monkeypatch.setattr(
        "apps.assistant.services.jira_impact_service.GitHubClient",
        lambda **kwargs: GitHubClient(**kwargs, http_client=gh_http),
    )

    captured_prompts = []

    def groq_handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        captured_prompts.append(payload)
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-oss-20b",
                "choices": [{"message": {"content": "Observed in [C1], [C2], [C3]: update DorisSqlBuilder.toPartitionString and AnalyticsTable.toTablePartition."}}],
                "usage": {"prompt_tokens": 220, "completion_tokens": 40, "total_tokens": 260},
            },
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

    api = APIClient()
    api.force_authenticate(user=user)

    # Turn 1: Summary of DHIS2-22801 must ALWAYS include DHIS2-22801 overview even if giant code files exist
    t1 = api.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Give me the summary of this issue DHIS2-22801"},
        format="json",
    )
    assert t1.status_code == 201
    turn1_prompt = captured_prompts[-1]["messages"][-1]["content"]
    assert "Doris analytics partitions have the wrong year" in turn1_prompt
    conv_id = t1.data["conversation"]["id"]

    # Turn 2: >10 word follow-up with typo "whuch" & no literal issue key / "this issue"
    t2 = api.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {
            "conversation_id": conv_id,
            "question": "In whuch file i need to do the change in my project",
        },
        format="json",
    )
    assert t2.status_code == 201
    assert t2.data["assistant_message"]["retrieved_chunk_count"] >= 3
    turn2_prompt = captured_prompts[-1]["messages"][-1]["content"]
    assert "DHIS2-22801" in turn2_prompt
    assert "DorisSqlBuilder.java" in turn2_prompt
    assert "AnalyticsTable.java" in turn2_prompt
    assert "toPartitionString" in turn2_prompt
    assert "toTablePartition" in turn2_prompt

    # Verify files were persisted in Tier-2 cache & linked in Knowledge Graph
    assert DocumentChunk.objects.filter(
        project=project,
        file_path__endswith="DorisSqlBuilder.java",
    ).exists()
    assert DocumentChunk.objects.filter(
        project=project,
        file_path__endswith="AnalyticsTable.java",
    ).exists()
    dhis_ent = GraphEntity.objects.get(
        project=project,
        entity_type=EntityType.ISSUE,
        canonical_key="ext:jira_issue:jira:DHIS2-22801",
    )
    assert GraphRelationship.objects.filter(
        project=project,
        source_entity=dhis_ent,
        target_entity__name="DorisSqlBuilder.java",
    ).exists()

    # Turn 3: Switching to an unrelated standalone topic must NOT pollute query with DHIS2-22801
    t3 = api.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {
            "conversation_id": conv_id,
            "question": "Explain how JWT token authentication works in this project",
        },
        format="json",
    )
    assert t3.status_code == 201
    turn3_prompt = captured_prompts[-1]["messages"][-1]["content"]
    assert "Question:\nExplain how JWT token authentication works in this project" in turn3_prompt
    assert "Active Jira Issue(s): DHIS2-22801" not in turn3_prompt


def test_parse_jira_target_prefers_jql_over_selected_issue():
    url = (
        "https://dhis2.atlassian.net/jira/software/c/projects/DHIS2/list"
        "?jql=project%20%3D%20DHIS2%20ORDER%20BY%20created%20DESC"
        "&selectedIssue=DHIS2-22874&issueViewVariant=modern"
    )
    target = parse_jira_target(url)
    assert target.target_type == "jql"
    assert target.base_url == "https://dhis2.atlassian.net"
    assert target.project_key == "DHIS2"
    assert target.issue_key == ""
    assert target.jql == "project = DHIS2 ORDER BY created DESC"


def test_detect_jira_recency_intent_and_timestamp_sorting():
    from apps.assistant.services.jira_impact_service import detect_jira_recency_intent
    from apps.ingestion.services.jira_service import parse_jira_timestamp

    assert detect_jira_recency_intent("Give me the top recently created issue in jira") == "created"
    assert detect_jira_recency_intent("What is the newest jira ticket?") == "created"
    assert detect_jira_recency_intent("Show recently updated Jira issues") == "updated"
    assert detect_jira_recency_intent("What is the latest GitHub PR?") is None
    assert detect_jira_recency_intent("Summarize DHIS2-22801") is None

    # Compact +0100 offsets must parse cleanly to UTC
    dt_old = parse_jira_timestamp("2026-12-15T12:28:17.912+0100")
    dt_new = parse_jira_timestamp("2026-12-29T18:00:00.000+00:00")
    assert dt_old is not None and dt_new is not None and dt_new > dt_old


@pytest.mark.django_db
def test_live_jira_recency_query_fetches_newest_created_issue(monkeypatch, settings):
    settings.INGESTION_AUTO_INDEX_ON_SYNC = True
    settings.GROQ_API_KEY = "gsk_test"
    settings.GROQ_MODEL = "openai/gpt-oss-20b"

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
        dense_provider=JiraDeterministicEmbedder(),
        sparse_encoder=CodeAwareSparseEncoder(),
    )
    monkeypatch.setattr(hybrid_search_service, "get_embedding_service", lambda: embedder)
    monkeypatch.setattr(hybrid_search_service, "get_qdrant_service", lambda: qdrant)
    monkeypatch.setattr(indexing_service, "get_embedding_service", lambda: embedder)
    monkeypatch.setattr(indexing_service, "get_qdrant_service", lambda: qdrant)

    user = User.objects.create_user(email="recency@example.com", password="StrongPassword123!")
    org = Organization.objects.create(name="DHIS Recency", slug="dhis-recency", owner=user)
    Membership.objects.create(user=user, organization=org, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name="DHIS2 Tracker", created_by=user)

    # Existing synced JiraSource pointing at DHIS2
    JiraSyncSource.objects.create(
        project=project,
        connected_by=user,
        source_key="https://dhis2.atlassian.net::project::DHIS2",
        source_url="https://dhis2.atlassian.net/jira/software/projects/DHIS2/issues",
        base_url="https://dhis2.atlassian.net",
        target_type="project",
        project_key="DHIS2",
        jql='project = "DHIS2" ORDER BY updated DESC',
        synced_issue_keys=["DHIS2-22764"],
        issues_synced_count=1,
        connection_status="synced",
    )

    # Seed stale older issue (created Dec 15, updated Dec 30 — later UPDATED than new issue!)
    ingest_external_source(
        user=user,
        project_id=project.id,
        source_type=ExternalSourceType.JIRA_ISSUE,
        external_id="jira:DHIS2-22764",
        file_path="jira/DHIS2-22764.json",
        title="DHIS2-22764: Old visualization title bug",
        source_url="https://dhis2.atlassian.net/browse/DHIS2-22764",
        source_timestamp="2026-12-30T05:00:00+00:00",
        raw_bytes=json.dumps(
            {
                "key": "DHIS2-22764",
                "id": "22764",
                "fields": {
                    "summary": "Old visualization title bug",
                    "description": "Translated name missing.",
                    "status": {"name": "Need Product Input"},
                    "priority": {"name": "No Priority"},
                    "issuetype": {"name": "Bug"},
                    "created": "2026-12-15T12:28:17.912+0100",
                    "updated": "2026-12-30T05:00:00.000+0000",
                },
            }
        ).encode("utf-8"),
        auto_index=True,
        extra_metadata={"issue_key": "DHIS2-22764"},
        embedding_service=embedder,
        qdrant_service=qdrant,
    )

    captured_jql = []

    def mock_jira_search(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/search/jql"):
            body = json.loads(request.content.decode("utf-8"))
            captured_jql.append(body.get("jql", ""))
            return httpx.Response(
                200,
                json={
                    "issues": [
                        {
                            "key": "DHIS2-22874",
                            "id": "22874",
                            "fields": {
                                "summary": "Newly created issue 16 hours ago",
                                "description": "Fresh bug filed yesterday.",
                                "status": {"name": "Open"},
                                "priority": {"name": "Medium"},
                                "issuetype": {"name": "Bug"},
                                "created": "2026-12-29T18:00:00.000+0000",
                                "updated": "2026-12-29T18:10:00.000+0000",
                                "comment": {"comments": []},
                            },
                        }
                    ],
                    "isLast": True,
                },
            )
        return httpx.Response(404, json={})

    mock_http = httpx.Client(transport=httpx.MockTransport(mock_jira_search))
    monkeypatch.setattr(
        "apps.assistant.services.jira_impact_service.JiraClient",
        lambda **kwargs: JiraClient(**kwargs, client=mock_http),
    )

    captured_prompts = []

    def groq_handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        captured_prompts.append(payload)
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-oss-20b",
                "choices": [{"message": {"content": "Observed in [C1]: DHIS2-22874 is the newest created issue."}}],
                "usage": {"prompt_tokens": 180, "completion_tokens": 30, "total_tokens": 210},
            },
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

    api = APIClient()
    api.force_authenticate(user=user)
    res = api.post(
        f"/api/assistant/projects/{project.id}/chat/",
        {"question": "Give me the top recently created issue in jira"},
        format="json",
    )
    assert res.status_code == 201
    assert captured_jql == ['project = "DHIS2" ORDER BY created DESC']
    assert ExternalSourceDocument.objects.filter(
        project=project,
        source_type=ExternalSourceType.JIRA_ISSUE,
        external_id="jira:DHIS2-22874",
    ).exists()

    prompt_text = captured_prompts[-1]["messages"][-1]["content"]
    assert "Latest Jira Issues Ordered by `created` DESC" in prompt_text
    # DHIS2-22874 must appear as rank #1 BEFORE DHIS2-22764 even though DHIS2-22764 has a newer updated timestamp
    assert prompt_text.index("1. DHIS2-22874") < prompt_text.index("2. DHIS2-22764")
    assert "[C1] jira/DHIS2-22874.json" in prompt_text
