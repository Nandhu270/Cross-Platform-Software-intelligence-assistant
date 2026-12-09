"""API and persistence tests for Phase 5 repository chunking without embeddings."""

import base64

import httpx
import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from apps.knowledge_base.models import DocumentChunk
from apps.organizations.models import OrganizationRole
from core.ingestion.github_client import GitHubClient

User = get_user_model()


def _mock_github_factory(files: list[dict]):
    def _factory(access_token: str | None) -> GitHubClient:
        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/repos/acme/chunkrepo":
                return httpx.Response(
                    200,
                    json={
                        "full_name": "acme/chunkrepo",
                        "html_url": "https://github.com/acme/chunkrepo",
                        "default_branch": "main",
                        "private": False,
                    },
                )
            if path == "/repos/acme/chunkrepo/branches/main":
                return httpx.Response(200, json={"commit": {"sha": "commit-chunk-1"}})
            if path == "/repos/acme/chunkrepo/git/trees/commit-chunk-1":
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
                            for f in files
                        ],
                    },
                )
            for f in files:
                if path == f"/repos/acme/chunkrepo/git/blobs/{f['sha']}":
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


@pytest.mark.django_db
def test_repository_chunking_endpoint_persists_chunks_and_enforces_isolation(
    monkeypatch, settings, tmp_path
):
    settings.LOCAL_STORAGE_ROOT = tmp_path

    # Ensure Phase 5 chunking NEVER triggers embedding calls.
    monkeypatch.setattr(
        "apps.knowledge_base.services.hybrid_search_service.get_embedding_service",
        lambda: (_ for _ in ()).throw(AssertionError("Embeddings must not run in Phase 5")),
    )

    files = [
        {
            "path": "auth.py",
            "sha": "s1",
            "content": (
                b"import jwt\n\n"
                b"class Authenticator:\n"
                b"    def verify(self, token):\n"
                b"        return jwt.decode(token)\n"
            ),
        },
        {
            "path": "README.md",
            "sha": "s2",
            "content": b"# Overview\n\nThis repository handles auth.\n",
        },
    ]
    monkeypatch.setattr(
        "apps.ingestion.services.ingestion_service._default_github_client",
        _mock_github_factory(files),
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
        "/api/organizations/", {"name": "Chunk Org"}, format="json"
    ).json()["organization"]["id"]
    owner_api.post(
        f"/api/organizations/{org_id}/members/",
        {"email": viewer.email, "role": OrganizationRole.VIEWER},
        format="json",
    )
    proj_id = owner_api.post(
        f"/api/organizations/{org_id}/projects/", {"name": "Chunk Proj"}, format="json"
    ).json()["project"]["id"]

    repo_id = owner_api.post(
        f"/api/projects/{proj_id}/repositories/",
        {"repository_url": "https://github.com/acme/chunkrepo"},
        format="json",
    ).json()["repository"]["id"]

    viewer_api = APIClient()
    viewer_api.force_authenticate(user=viewer)
    outsider_api = APIClient()
    outsider_api.force_authenticate(user=outsider)

    # Viewer cannot trigger chunking
    assert (
        viewer_api.post(f"/api/knowledge-base/repositories/{repo_id}/chunk/").status_code
        == 403
    )

    # Owner triggers chunking (automatically parses stored files if not parsed yet)
    chunk_resp = owner_api.post(f"/api/knowledge-base/repositories/{repo_id}/chunk/")
    assert chunk_resp.status_code == 200
    body = chunk_resp.json()
    assert body["chunks_count"] == 3
    first_ids = [c["chunk_id"] for c in body["chunks"]]

    # Verify viewer can list persisted chunks filtered by language
    list_resp = viewer_api.get(
        f"/api/knowledge-base/repositories/{repo_id}/chunks/?language=python"
    )
    assert list_resp.status_code == 200
    assert list_resp.json()["chunks_count"] == 2

    # Outsider cannot read chunks
    assert (
        outsider_api.get(f"/api/knowledge-base/repositories/{repo_id}/chunks/").status_code
        == 403
    )

    # Re-running chunking produces identical stable chunk_ids and no duplicates
    rerun_resp = owner_api.post(f"/api/knowledge-base/repositories/{repo_id}/chunk/")
    assert rerun_resp.status_code == 200
    assert [c["chunk_id"] for c in rerun_resp.json()["chunks"]] == first_ids
    assert DocumentChunk.objects.filter(repository_id=repo_id).count() == 3
