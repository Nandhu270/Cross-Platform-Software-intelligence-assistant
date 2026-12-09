"""API and DB persistence tests for Phase 4 repository parsing endpoints."""

import base64

import httpx
import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from apps.organizations.models import OrganizationRole
from apps.parsing.models import ParseStatus, ParsedDocument
from core.ingestion.github_client import GitHubClient

User = get_user_model()


def _mock_github_factory(files: list[dict]):
    def _factory(access_token: str | None) -> GitHubClient:
        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/repos/acme/sample":
                return httpx.Response(
                    200,
                    json={
                        "full_name": "acme/sample",
                        "html_url": "https://github.com/acme/sample",
                        "default_branch": "main",
                        "private": False,
                    },
                )
            if path == "/repos/acme/sample/branches/main":
                return httpx.Response(200, json={"commit": {"sha": "commit-sha-1"}})
            if path == "/repos/acme/sample/git/trees/commit-sha-1":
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
                if path == f"/repos/acme/sample/git/blobs/{f['sha']}":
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
def test_repository_parsing_persistence_permissions_and_isolation(
    monkeypatch, settings, tmp_path
):
    settings.LOCAL_STORAGE_ROOT = tmp_path
    files = [
        {
            "path": "app.py",
            "sha": "s1",
            "content": b"import os\n\nclass App:\n    def run(self):\n        return os.name\n",
        },
        {
            "path": "broken.js",
            "sha": "s2",
            "content": b"export function ok() { return 1; }\nfunction bad( {\n",
        },
        {
            "path": "notes.rs",
            "sha": "s3",
            "content": b"pub fn compute() -> i32 { 42 }\n",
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
        "/api/organizations/", {"name": "Parse Org"}, format="json"
    ).json()["organization"]["id"]
    owner_api.post(
        f"/api/organizations/{org_id}/members/",
        {"email": viewer.email, "role": OrganizationRole.VIEWER},
        format="json",
    )
    proj_id = owner_api.post(
        f"/api/organizations/{org_id}/projects/", {"name": "Parse Proj"}, format="json"
    ).json()["project"]["id"]

    repo_id = owner_api.post(
        f"/api/projects/{proj_id}/repositories/",
        {"repository_url": "https://github.com/acme/sample"},
        format="json",
    ).json()["repository"]["id"]

    viewer_api = APIClient()
    viewer_api.force_authenticate(user=viewer)
    outsider_api = APIClient()
    outsider_api.force_authenticate(user=outsider)

    # Viewer cannot trigger repository parsing
    assert (
        viewer_api.post(f"/api/parsing/repositories/{repo_id}/parse/").status_code
        == 403
    )

    # Owner triggers parsing
    parse_resp = owner_api.post(f"/api/parsing/repositories/{repo_id}/parse/")
    assert parse_resp.status_code == 200
    assert parse_resp.json()["parsed_count"] == 3

    by_path = {d["file_path"]: d for d in parse_resp.json()["documents"]}
    assert by_path["app.py"]["status"] == ParseStatus.PARSED
    assert by_path["app.py"]["parser_name"] == "tree_sitter_python"
    assert by_path["broken.js"]["status"] == ParseStatus.PARTIAL
    assert by_path["broken.js"]["errors_count"] >= 1
    assert by_path["notes.rs"]["status"] == ParseStatus.FALLBACK
    assert by_path["notes.rs"]["parser_name"] == "generic_fallback_parser"

    # Viewer can read parsed document details
    doc_id = by_path["app.py"]["id"]
    detail_resp = viewer_api.get(f"/api/parsing/documents/{doc_id}/")
    assert detail_resp.status_code == 200
    payload = detail_resp.json()["document"]["parsed_payload"]
    assert payload["file_path"] == "app.py"
    assert payload["source_metadata"]["source_commit_sha"] == "commit-sha-1"
    assert any(s["qualified_name"] == "App.run" for s in payload["symbols"])

    # Cross-tenant outsider is blocked
    assert (
        outsider_api.get(f"/api/parsing/repositories/{repo_id}/documents/").status_code
        == 403
    )
    assert outsider_api.get(f"/api/parsing/documents/{doc_id}/").status_code == 403

    # Re-running parse is idempotent and preserves the same DB count
    second_resp = owner_api.post(f"/api/parsing/repositories/{repo_id}/parse/")
    assert second_resp.status_code == 200
    assert ParsedDocument.objects.filter(repository_id=repo_id).count() == 3

    # Registry inspection endpoint lists supported parsers
    parsers_resp = owner_api.get("/api/parsing/parsers/")
    assert parsers_resp.status_code == 200
    names = {p["name"] for p in parsers_resp.json()["parsers"]}
    assert {
        "tree_sitter_python",
        "tree_sitter_javascript",
        "tree_sitter_java",
        "tree_sitter_cpp",
        "generic_fallback_parser",
    }.issubset(names)
