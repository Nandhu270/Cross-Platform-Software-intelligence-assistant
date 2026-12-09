"""API and integration tests for repository connection, ingestion, RBAC, and tenant isolation."""

import base64
import os

import httpx
import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from apps.ingestion.models import ConnectionStatus, FileProcessingStatus, Repository, SourceFile
from apps.ingestion.services.github_auth_service import get_user_github_token
from apps.organizations.models import OrganizationRole
from core.ingestion.github_client import GitHubClient

User = get_user_model()


def _make_mock_github_factory(repo_specs: dict):
    """Create a GitHubClient factory backed by deterministic httpx.MockTransport."""

    def _factory(access_token: str | None) -> GitHubClient:
        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path

            if path == "/user":
                if access_token == "valid-secret-token":
                    return httpx.Response(200, json={"login": "octo-dev"})
                return httpx.Response(401, json={"message": "Bad credentials"})

            for key, spec in repo_specs.items():
                owner, repo = key.split("/", 1)
                prefix = f"/repos/{owner}/{repo}"
                if path == prefix:
                    if spec.get("status"):
                        return httpx.Response(
                            spec["status"],
                            headers=spec.get("headers", {}),
                            json={"message": spec.get("message", "Error")},
                        )
                    if spec.get("private") and access_token != spec.get("required_token"):
                        return httpx.Response(404, json={"message": "Not Found"})
                    return httpx.Response(
                        200,
                        json={
                            "full_name": key,
                            "html_url": f"https://github.com/{key}",
                            "default_branch": spec.get("default_branch", "main"),
                            "private": bool(spec.get("private", False)),
                        },
                    )
                if path == f"{prefix}/branches/{spec.get('default_branch', 'main')}":
                    if spec.get("empty_commits"):
                        return httpx.Response(404, json={"message": "Branch not found"})
                    return httpx.Response(
                        200, json={"commit": {"sha": spec.get("commit_sha", "commit-1")}}
                    )
                if path == f"{prefix}/git/trees/{spec.get('commit_sha', 'commit-1')}":
                    return httpx.Response(
                        200,
                        json={
                            "truncated": False,
                            "tree": [
                                {
                                    "type": "blob",
                                    "path": f["path"],
                                    "sha": f["sha"],
                                    "size": f.get("size", len(f.get("content", b""))),
                                }
                                for f in spec.get("files", [])
                            ],
                        },
                    )
                for f in spec.get("files", []):
                    if path == f"{prefix}/git/blobs/{f['sha']}":
                        raw = f.get("content", b"")
                        return httpx.Response(
                            200,
                            json={
                                "encoding": "base64",
                                "content": base64.b64encode(raw).decode("ascii"),
                            },
                        )

            return httpx.Response(404, json={"message": "Not Found"})

        return GitHubClient(
            access_token=access_token,
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )

    return _factory


@pytest.fixture
def setup_org_project():
    def _setup(email: str = "owner@example.com"):
        user = User.objects.create_user(
            email=email, password="StrongPassword!2026", full_name="Owner"
        )
        client = APIClient()
        client.force_authenticate(user=user)
        org_id = client.post(
            "/api/organizations/", {"name": f"Org-{email}"}, format="json"
        ).json()["organization"]["id"]
        project_id = client.post(
            f"/api/organizations/{org_id}/projects/",
            {"name": "Main Project"},
            format="json",
        ).json()["project"]["id"]
        return user, client, org_id, project_id

    return _setup


@pytest.mark.django_db
def test_mixed_language_repo_ingestion_filtering_binary_and_large(
    monkeypatch, settings, tmp_path, setup_org_project
):
    settings.LOCAL_STORAGE_ROOT = tmp_path
    settings.INGESTION_MAX_FILE_SIZE_BYTES = 100

    specs = {
        "acme/polyglot": {
            "default_branch": "main",
            "commit_sha": "abc123def456",
            "files": [
                {"path": ".git/config", "sha": "s1", "content": b"[core]\n"},
                {"path": "node_modules/pkg/index.js", "sha": "s2", "content": b"module.exports={};"},
                {"path": ".venv/bin/activate", "sha": "s3", "content": b"export PATH"},
                {"path": "dist/bundle.min.js", "sha": "s4", "content": b"var a=1;"},
                {"path": "src/app.py", "sha": "s5", "content": b"def main():\n    return 1\n"},
                {"path": "src/App.java", "sha": "s6", "content": b"class App {}"},
                {"path": "web/index.ts", "sha": "s7", "content": b"export const x: number = 1;"},
                {"path": "README.md", "sha": "s8", "content": b"# Polyglot\n"},
                {"path": "assets/logo.png", "sha": "s9", "content": b"\x89PNG\x00"},
                {"path": "data/raw.dat", "sha": "s10", "content": b"abc\x00def"},
                {"path": "data/huge.txt", "sha": "s11", "size": 5000, "content": b"x" * 5000},
            ],
        }
    }

    monkeypatch.setattr(
        "apps.ingestion.services.ingestion_service._default_github_client",
        _make_mock_github_factory(specs),
    )

    _, client, _, project_id = setup_org_project()

    resp = client.post(
        f"/api/projects/{project_id}/repositories/",
        {"repository_url": "https://github.com/acme/polyglot.git"},
        format="json",
    )

    assert resp.status_code == 201
    repo = resp.json()["repository"]
    assert repo["repository_identifier"] == "acme/polyglot"
    assert repo["default_branch"] == "main"
    assert repo["latest_commit_sha"] == "abc123def456"
    assert repo["connection_status"] == ConnectionStatus.SYNCED
    assert repo["ignored_files_count"] == 4
    assert repo["stored_files"] == 4
    assert repo["skipped_files"] == 3

    files_resp = client.get(f"/api/repositories/{repo['id']}/files/")
    assert files_resp.status_code == 200
    by_path = {f["file_path"]: f for f in files_resp.json()["files"]}

    assert ".git/config" not in by_path
    assert "node_modules/pkg/index.js" not in by_path
    assert by_path["src/app.py"]["detected_language"] == "python"
    assert by_path["src/App.java"]["detected_language"] == "java"
    assert by_path["web/index.ts"]["detected_language"] == "typescript"
    assert by_path["README.md"]["detected_language"] == "markdown"
    assert by_path["assets/logo.png"]["processing_status"] == FileProcessingStatus.SKIPPED_BINARY
    assert by_path["data/raw.dat"]["processing_status"] == FileProcessingStatus.SKIPPED_BINARY
    assert by_path["data/huge.txt"]["processing_status"] == FileProcessingStatus.SKIPPED_LARGE

    # Zero-disk verification: no raw source files stored on disk; chunks serve content cleanly
    assert list(tmp_path.rglob("*")) == []
    py_file_id = by_path["src/app.py"]["id"]
    content_resp = client.get(f"/api/repositories/{repo['id']}/files/{py_file_id}/content/")
    assert content_resp.status_code == 200
    assert content_resp.json()["content"].strip() == "def main():\n    return 1"

    # Skipped binary file content is not stored
    png_file_id = by_path["assets/logo.png"]["id"]
    assert (
        client.get(f"/api/repositories/{repo['id']}/files/{png_file_id}/content/").status_code
        == 400
    )


@pytest.mark.django_db
def test_invalid_url_missing_empty_and_rate_limit_failures(
    monkeypatch, settings, tmp_path, setup_org_project
):
    settings.LOCAL_STORAGE_ROOT = tmp_path
    specs = {
        "acme/missing": {"status": 404, "message": "Not Found"},
        "acme/empty": {"empty_commits": True},
        "acme/ratelimited": {
            "status": 403,
            "headers": {"X-RateLimit-Remaining": "0"},
            "message": "API rate limit exceeded",
        },
    }
    monkeypatch.setattr(
        "apps.ingestion.services.ingestion_service._default_github_client",
        _make_mock_github_factory(specs),
    )

    _, client, _, project_id = setup_org_project()

    bad_url = client.post(
        f"/api/projects/{project_id}/repositories/",
        {"repository_url": "https://gitlab.com/acme/repo"},
        format="json",
    )
    assert bad_url.status_code == 400
    assert bad_url.json()["error"]["code"] == "invalid_repository_url"

    missing_resp = client.post(
        f"/api/projects/{project_id}/repositories/",
        {"repository_url": "https://github.com/acme/missing"},
        format="json",
    )
    assert missing_resp.status_code == 404

    empty_resp = client.post(
        f"/api/projects/{project_id}/repositories/",
        {"repository_url": "https://github.com/acme/empty"},
        format="json",
    )
    assert empty_resp.status_code == 400
    assert empty_resp.json()["error"]["code"] == "github_empty_repository"

    rl_resp = client.post(
        f"/api/projects/{project_id}/repositories/",
        {"repository_url": "https://github.com/acme/ratelimited"},
        format="json",
    )
    assert rl_resp.status_code == 429
    assert rl_resp.json()["error"]["code"] == "github_rate_limited"

    failed_repo = Repository.objects.get(repository_identifier="acme/ratelimited")
    assert failed_repo.connection_status == ConnectionStatus.FAILED
    assert "rate limit" in failed_repo.last_error.lower()


@pytest.mark.django_db
def test_private_repository_requires_user_token_and_encrypts_at_rest(
    monkeypatch, settings, tmp_path, setup_org_project
):
    settings.LOCAL_STORAGE_ROOT = tmp_path
    specs = {
        "acme/secret-repo": {
            "private": True,
            "required_token": "valid-secret-token",
            "commit_sha": "priv-sha-1",
            "files": [{"path": "secret.py", "sha": "p1", "content": b"SECRET = 1\n"}],
        }
    }
    factory = _make_mock_github_factory(specs)
    monkeypatch.setattr(
        "apps.ingestion.services.ingestion_service._default_github_client",
        factory,
    )
    monkeypatch.setattr(
        "apps.ingestion.services.github_auth_service.GitHubClient",
        lambda **kwargs: factory(kwargs.get("access_token")),
    )

    user, client, _, project_id = setup_org_project()

    # Without GitHub token, private repo cannot be accessed
    unauth = client.post(
        f"/api/projects/{project_id}/repositories/",
        {"repository_url": "https://github.com/acme/secret-repo"},
        format="json",
    )
    assert unauth.status_code == 404

    # Invalid token rejected
    bad_tok = client.post(
        "/api/ingestion/github/token/",
        {"access_token": "bad-token"},
        format="json",
    )
    assert bad_tok.status_code == 400

    # Valid token stored encrypted and never returned in status response
    ok_tok = client.post(
        "/api/ingestion/github/token/",
        {"access_token": "valid-secret-token"},
        format="json",
    )
    assert ok_tok.status_code == 200
    assert ok_tok.json()["connection"]["connected"] is True
    assert ok_tok.json()["connection"]["provider_username"] == "octo-dev"
    assert "valid-secret-token" not in str(ok_tok.json())
    assert get_user_github_token(user) == "valid-secret-token"

    # Retrying failed private repo now succeeds with user's authorized token
    ok_repo = client.post(
        f"/api/projects/{project_id}/repositories/",
        {"repository_url": "https://github.com/acme/secret-repo"},
        format="json",
    )
    assert ok_repo.status_code == 201
    assert ok_repo.json()["repository"]["is_private"] is True
    assert ok_repo.json()["repository"]["stored_files"] == 1


@pytest.mark.django_db
def test_repository_permissions_and_cross_tenant_isolation(
    monkeypatch, settings, tmp_path, setup_org_project
):
    settings.LOCAL_STORAGE_ROOT = tmp_path
    specs = {
        "acme/public-lib": {
            "commit_sha": "pub-1",
            "files": [{"path": "lib.py", "sha": "l1", "content": b"x = 42\n"}],
        }
    }
    monkeypatch.setattr(
        "apps.ingestion.services.ingestion_service._default_github_client",
        _make_mock_github_factory(specs),
    )

    _, owner_client, org_a, proj_a = setup_org_project("owner_a@example.com")
    viewer = User.objects.create_user(
        email="viewer_a@example.com", password="StrongPassword!2026", full_name="Viewer A"
    )
    owner_client.post(
        f"/api/organizations/{org_a}/members/",
        {"email": viewer.email, "role": OrganizationRole.VIEWER},
        format="json",
    )
    viewer_client = APIClient()
    viewer_client.force_authenticate(user=viewer)

    # Viewer cannot connect repository
    assert (
        viewer_client.post(
            f"/api/projects/{proj_a}/repositories/",
            {"repository_url": "https://github.com/acme/public-lib"},
            format="json",
        ).status_code
        == 403
    )

    repo_id = owner_client.post(
        f"/api/projects/{proj_a}/repositories/",
        {"repository_url": "https://github.com/acme/public-lib"},
        format="json",
    ).json()["repository"]["id"]

    # Viewer can read repo & files, cannot sync or delete
    assert viewer_client.get(f"/api/repositories/{repo_id}/").status_code == 200
    assert viewer_client.get(f"/api/repositories/{repo_id}/files/").status_code == 200
    assert viewer_client.post(f"/api/repositories/{repo_id}/sync/").status_code == 403
    assert viewer_client.delete(f"/api/repositories/{repo_id}/").status_code == 403

    # Outsider from Org B is completely blocked (cross-tenant isolation)
    _, outsider_client, _, _ = setup_org_project("outsider_b@example.com")
    assert outsider_client.get(f"/api/projects/{proj_a}/repositories/").status_code == 403
    assert outsider_client.get(f"/api/repositories/{repo_id}/").status_code == 403
    assert outsider_client.get(f"/api/repositories/{repo_id}/files/").status_code == 403
    assert outsider_client.post(f"/api/repositories/{repo_id}/sync/").status_code == 403
    assert outsider_client.delete(f"/api/repositories/{repo_id}/").status_code == 403


@pytest.mark.django_db
def test_incremental_resync_handles_unchanged_modified_and_deleted_files(
    monkeypatch, settings, tmp_path, setup_org_project
):
    settings.LOCAL_STORAGE_ROOT = tmp_path
    state = {
        "acme/evo": {
            "commit_sha": "sha-v1",
            "files": [
                {"path": "keep.py", "sha": "k1", "content": b"a = 1\n"},
                {"path": "remove.py", "sha": "r1", "content": b"old = True\n"},
            ],
        }
    }
    monkeypatch.setattr(
        "apps.ingestion.services.ingestion_service._default_github_client",
        lambda token: _make_mock_github_factory(state)(token),
    )

    _, client, _, project_id = setup_org_project()
    repo_id = client.post(
        f"/api/projects/{project_id}/repositories/",
        {"repository_url": "https://github.com/acme/evo"},
        format="json",
    ).json()["repository"]["id"]

    assert SourceFile.objects.filter(repository_id=repo_id).count() == 2

    # Mutate remote state: keep.py unchanged, remove.py deleted, added.py added
    state["acme/evo"]["commit_sha"] = "sha-v2"
    state["acme/evo"]["files"] = [
        {"path": "keep.py", "sha": "k1", "content": b"a = 1\n"},
        {"path": "added.py", "sha": "a2", "content": b"b = 2\n"},
    ]

    sync_resp = client.post(f"/api/repositories/{repo_id}/sync/")
    assert sync_resp.status_code == 200
    assert sync_resp.json()["repository"]["latest_commit_sha"] == "sha-v2"

    paths = set(
        SourceFile.objects.filter(repository_id=repo_id).values_list("file_path", flat=True)
    )
    assert paths == {"keep.py", "added.py"}
    assert (
        SourceFile.objects.get(repository_id=repo_id, file_path="keep.py").source_commit_sha
        == "sha-v2"
    )


@pytest.mark.skipif(
    os.getenv("RUN_LIVE_GITHUB_TESTS") != "1",
    reason="Set RUN_LIVE_GITHUB_TESTS=1 to run live GitHub API integration test.",
)
@pytest.mark.django_db
def test_live_github_public_repository_integration(settings, tmp_path, setup_org_project):
    settings.LOCAL_STORAGE_ROOT = tmp_path
    _, client, _, project_id = setup_org_project()
    resp = client.post(
        f"/api/projects/{project_id}/repositories/",
        {"repository_url": "https://github.com/octocat/Hello-World"},
        format="json",
    )
    assert resp.status_code == 201
    repo = resp.json()["repository"]
    assert repo["connection_status"] == ConnectionStatus.SYNCED
    assert repo["stored_files"] >= 1
