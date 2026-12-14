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

    # Zero-disk verification: no raw source files stored on disk and raw file content endpoint is disabled
    assert list(tmp_path.rglob("*")) == []
    py_file_id = by_path["src/app.py"]["id"]
    content_resp = client.get(f"/api/repositories/{repo['id']}/files/{py_file_id}/content/")
    assert content_resp.status_code == 404
    assert content_resp.json()["error"]["code"] == "source_file_not_stored"

    # Skipped binary file content is also not stored or served
    png_file_id = by_path["assets/logo.png"]["id"]
    png_resp = client.get(f"/api/repositories/{repo['id']}/files/{png_file_id}/content/")
    assert png_resp.status_code == 400
    assert png_resp.json()["error"]["code"] == "source_file_not_stored"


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


@pytest.mark.django_db
def test_single_request_tarball_ingestion_and_unchanged_commit_short_circuit(
    monkeypatch, settings, tmp_path, setup_org_project
):
    import io
    import tarfile

    settings.LOCAL_STORAGE_ROOT = tmp_path
    settings.INGESTION_USE_TARBALL = True
    settings.INGESTION_STORE_RAW_FILES = False

    def build_tar_bytes(entries: dict[str, bytes]) -> bytes:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for name, raw in entries.items():
                info = tarfile.TarInfo(name=f"acme-fast-{ 'commit1' }/{name}")
                info.size = len(raw)
                tf.addfile(info, io.BytesIO(raw))
        return buf.getvalue()

    tar_payload = build_tar_bytes(
        {
            ".git/HEAD": b"ref: refs/heads/main\n",
            "src/fast.py": b"def hello():\n    return 'fast'\n",
            "assets/icon.png": b"\x89PNG\x00",
        }
    )
    requests_seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        requests_seen.append(path)
        if path == "/repos/acme/fast":
            return httpx.Response(
                200,
                json={
                    "full_name": "acme/fast",
                    "html_url": "https://github.com/acme/fast",
                    "default_branch": "main",
                    "private": False,
                },
            )
        if path == "/repos/acme/fast/branches/main":
            return httpx.Response(200, json={"commit": {"sha": "tar-sha-1"}})
        if path == "/repos/acme/fast/tarball/tar-sha-1":
            return httpx.Response(200, content=tar_payload)
        if "/git/" in path:
            raise AssertionError(f"Unexpected fallback tree/blob call: {path}")
        return httpx.Response(404, json={"message": "Not Found"})

    def _factory(access_token: str | None) -> GitHubClient:
        return GitHubClient(
            access_token=access_token,
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )

    monkeypatch.setattr(
        "apps.ingestion.services.ingestion_service._default_github_client",
        _factory,
    )

    _, client, _, project_id = setup_org_project("tar@example.com")
    resp = client.post(
        f"/api/projects/{project_id}/repositories/",
        {"repository_url": "https://github.com/acme/fast"},
        format="json",
    )
    assert resp.status_code == 201
    repo_data = resp.json()["repository"]
    assert repo_data["connection_status"] == ConnectionStatus.SYNCED
    assert repo_data["stored_files"] == 1
    assert repo_data["skipped_files"] == 1
    assert repo_data["ignored_files_count"] == 1
    assert "/repos/acme/fast/tarball/tar-sha-1" in requests_seen
    assert list(tmp_path.rglob("*")) == []

    # Second sync with same commit SHA short-circuits without hitting /tarball/ again.
    requests_seen.clear()
    resync = client.post(f"/api/repositories/{repo_data['id']}/sync/")
    assert resync.status_code == 200
    assert "/repos/acme/fast/tarball/tar-sha-1" not in requests_seen


@pytest.mark.django_db
def test_background_connect_and_sync_endpoints_return_202(
    monkeypatch, setup_org_project
):
    from unittest.mock import MagicMock

    mock_thread = MagicMock()
    monkeypatch.setattr("apps.ingestion.services.ingestion_service.threading.Thread", mock_thread)

    _, client, _, project_id = setup_org_project("bg@example.com")
    resp = client.post(
        f"/api/projects/{project_id}/repositories/",
        {"repository_url": "https://github.com/acme/async-repo", "background": True},
        format="json",
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["background"] is True
    repo_id = body["repository"]["id"]
    assert body["repository"]["connection_status"] == ConnectionStatus.SYNCING
    assert body["repository"]["sync_progress"]["stage"] == "queued"
    assert mock_thread.called

    # Clear in-memory job slot so manual retry sync can test 202 recovery as well.
    from apps.ingestion.services.ingestion_service import unregister_repository_job

    unregister_repository_job(repo_id)
    resync_resp = client.post(
        f"/api/repositories/{repo_id}/sync/",
        {"background": True},
        format="json",
    )
    assert resync_resp.status_code == 202
    assert resync_resp.json()["background"] is True
    unregister_repository_job(repo_id)


@pytest.mark.django_db
def test_full_github_context_ingestion_metadata_commits_prs_issues_branches_releases(
    monkeypatch, settings, tmp_path, setup_org_project
):
    settings.LOCAL_STORAGE_ROOT = tmp_path
    settings.INGESTION_USE_TARBALL = False

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/repos/acme/rich":
            return httpx.Response(
                200,
                json={
                    "full_name": "acme/rich",
                    "html_url": "https://github.com/acme/rich",
                    "default_branch": "master",
                    "private": False,
                    "description": "Rich GitHub test repo",
                    "language": "Python",
                    "topics": ["rag", "ai"],
                    "stargazers_count": 42,
                    "forks_count": 7,
                    "open_issues_count": 3,
                    "license": {"spdx_id": "MIT", "name": "MIT License"},
                    "pushed_at": "2026-12-09T18:30:00Z",
                },
            )
        if path == "/repos/acme/rich/branches/master":
            return httpx.Response(
                200,
                json={
                    "name": "master",
                    "commit": {
                        "sha": "4b9d9476661b9999999999999999999999999999",
                        "html_url": "https://github.com/acme/rich/commit/4b9d9476661b",
                        "commit": {
                            "message": "feat: add commit timestamp capture",
                            "author": {"name": "Alice Dev", "date": "2026-12-09T18:25:00Z"},
                            "committer": {"name": "Alice Dev", "date": "2026-12-09T18:30:00Z"},
                        },
                    },
                },
            )
        if path == "/repos/acme/rich/git/trees/4b9d9476661b9999999999999999999999999999":
            return httpx.Response(
                200,
                json={
                    "truncated": False,
                    "tree": [{"type": "blob", "path": "main.py", "sha": "b1", "size": 12}],
                },
            )
        if path == "/repos/acme/rich/git/blobs/b1":
            return httpx.Response(
                200,
                json={"encoding": "base64", "content": base64.b64encode(b"x = 1\n").decode("ascii")},
            )
        if path == "/repos/acme/rich/branches":
            return httpx.Response(
                200,
                json=[{"name": "master", "commit": {"sha": "4b9d9476661b"}, "protected": True}],
            )
        if path == "/repos/acme/rich/commits":
            return httpx.Response(
                200,
                json=[
                    {
                        "sha": "4b9d9476661b9999999999999999999999999999",
                        "html_url": "https://github.com/acme/rich/commit/4b9d9476661b",
                        "commit": {
                            "message": "feat: add commit timestamp capture",
                            "author": {"name": "Alice Dev", "date": "2026-12-09T18:25:00Z"},
                            "committer": {"name": "Alice Dev", "date": "2026-12-09T18:30:00Z"},
                        },
                    }
                ],
            )
        if path == "/repos/acme/rich/pulls":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 901,
                        "number": 12,
                        "title": "Improve ingestion",
                        "body": "Uses single tarball stream",
                        "state": "closed",
                        "merged_at": "2026-12-09T17:00:00Z",
                        "updated_at": "2026-12-09T17:00:00Z",
                        "user": {"login": "alice"},
                        "base": {"ref": "master"},
                        "head": {"ref": "feat/tarball"},
                        "html_url": "https://github.com/acme/rich/pull/12",
                    }
                ],
            )
        if path == "/repos/acme/rich/issues":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 501,
                        "number": 12,
                        "title": "Improve ingestion PR shadow item",
                        "pull_request": {"url": "https://api.github.com/repos/acme/rich/pulls/12"},
                    },
                    {
                        "id": 502,
                        "number": 15,
                        "title": "Bug: missing commit timestamps",
                        "body": "Please store commit dates from GitHub API",
                        "state": "open",
                        "labels": [{"name": "bug"}],
                        "user": {"login": "bob"},
                        "created_at": "2026-12-08T10:00:00Z",
                        "updated_at": "2026-12-09T12:00:00Z",
                        "html_url": "https://github.com/acme/rich/issues/15",
                    },
                ],
            )
        if path == "/repos/acme/rich/releases":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 1,
                        "tag_name": "v1.2.0",
                        "name": "Release 1.2.0",
                        "published_at": "2026-12-01T00:00:00Z",
                        "html_url": "https://github.com/acme/rich/releases/tag/v1.2.0",
                    }
                ],
            )
        if path == "/repos/acme/rich/commits/4b9d9476661b9999999999999999999999999999":
            return httpx.Response(
                200,
                json={
                    "sha": "4b9d9476661b9999999999999999999999999999",
                    "files": [
                        {
                            "filename": "main.py",
                            "status": "modified",
                            "additions": 3,
                            "deletions": 1,
                            "patch": "@@ -1 +1 @@\n-x = 0\n+x = 1",
                        }
                    ],
                },
            )
        if path == "/repos/acme/rich/pulls/12/files":
            return httpx.Response(
                200,
                json=[
                    {
                        "filename": "auth.py",
                        "status": "modified",
                        "additions": 5,
                        "deletions": 2,
                        "patch": "@@ -1,2 +1,5 @@\n+def verify(): return True",
                    }
                ],
            )
        if path == "/repos/acme/rich/pulls/12/comments":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 77,
                        "user": {"login": "reviewer1"},
                        "body": "Looks great and handles empty tokens cleanly.",
                        "path": "auth.py",
                        "created_at": "2026-12-09T16:40:00Z",
                    }
                ],
            )
        if path == "/repos/acme/rich/issues/15/comments":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 88,
                        "user": {"login": "alice"},
                        "body": "Confirmed reproducing on master branch.",
                        "created_at": "2026-12-09T11:00:00Z",
                    }
                ],
            )
        if path == "/repos/acme/rich/languages":
            return httpx.Response(200, json={"Python": 8500, "JavaScript": 1500})
        if path == "/repos/acme/rich/contributors":
            return httpx.Response(
                200,
                json=[
                    {
                        "login": "alice",
                        "contributions": 140,
                        "html_url": "https://github.com/alice",
                    }
                ],
            )
        if path == "/repos/acme/rich/actions/runs":
            return httpx.Response(
                200,
                json={
                    "workflow_runs": [
                        {
                            "id": 301,
                            "name": "CI Tests",
                            "display_title": "Run pytest & vitest",
                            "status": "completed",
                            "conclusion": "success",
                            "head_branch": "master",
                            "head_sha": "4b9d9476661b",
                            "updated_at": "2026-12-09T18:32:00Z",
                            "html_url": "https://github.com/acme/rich/actions/runs/301",
                        }
                    ]
                },
            )
        return httpx.Response(404, json={"message": "Not Found"})

    monkeypatch.setattr(
        "apps.ingestion.services.ingestion_service._default_github_client",
        lambda token: GitHubClient(
            access_token=token,
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        ),
    )

    _, client, _, project_id = setup_org_project("richgh@example.com")
    resp = client.post(
        f"/api/projects/{project_id}/repositories/",
        {"repository_url": "https://github.com/acme/rich"},
        format="json",
    )
    assert resp.status_code == 201
    repo = resp.json()["repository"]
    assert repo["latest_commit_author"] == "Alice Dev"
    assert repo["latest_commit_message"] == "feat: add commit timestamp capture"
    assert repo["latest_commit_date"].startswith("2026-12-09T18:30:00")
    assert repo["github_metadata"]["stargazers_count"] == 42
    assert repo["github_metadata"]["license_name"] == "MIT"
    assert len(repo["github_metadata"]["recent_commits"]) == 1
    assert len(repo["github_metadata"]["recent_pull_requests"]) == 1
    assert len(repo["github_metadata"]["recent_issues"]) == 1  # PR item filtered out
    assert repo["github_metadata"]["recent_issues"][0]["number"] == 15

    from apps.knowledge_base.models import DocumentChunk, ExternalSourceDocument, ExternalSourceType

    assert ExternalSourceDocument.objects.filter(
        repository_id=repo["id"], source_type=ExternalSourceType.COMMIT
    ).count() == 1
    assert ExternalSourceDocument.objects.filter(
        repository_id=repo["id"], source_type=ExternalSourceType.PULL_REQUEST
    ).count() == 1
    assert ExternalSourceDocument.objects.filter(
        repository_id=repo["id"], source_type=ExternalSourceType.GITHUB_ISSUE
    ).count() == 1
    assert DocumentChunk.objects.filter(
        repository_id=repo["id"], external_source__isnull=False
    ).count() >= 3

    # Verify detailed commit diff, PR diff + review comment, issue comment, & repo insights were chunked!
    assert repo["github_metadata"]["languages"][0]["language"] == "Python"
    assert repo["github_metadata"]["languages"][0]["percentage"] == 85.0
    assert repo["github_metadata"]["contributors"][0]["login"] == "alice"
    assert repo["github_metadata"]["workflow_runs"][0]["conclusion"] == "success"
    all_ext_text = "\n".join(
        DocumentChunk.objects.filter(
            repository_id=repo["id"], external_source__isnull=False
        ).values_list("content", flat=True)
    )
    assert "Looks great and handles empty tokens cleanly." in all_ext_text
    assert "def verify(): return True" in all_ext_text
    assert "CI Tests" in all_ext_text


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
