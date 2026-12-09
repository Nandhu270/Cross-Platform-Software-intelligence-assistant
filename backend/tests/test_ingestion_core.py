"""Unit tests for core storage safety, GitHub URL validation, filters, and GitHub client."""

import base64
import json

import httpx
import pytest

from core.ingestion.filters import (
    UnsafeRepositoryPathError,
    detect_language,
    has_binary_extension,
    is_binary_content,
    is_ignored_path,
    sanitize_relative_path,
)
from core.ingestion.github_client import (
    GitHubClient,
    GitHubEmptyRepositoryError,
    GitHubNotFoundError,
    GitHubRateLimitError,
    GitHubUnauthorizedError,
)
from core.ingestion.github_url import (
    InvalidRepositoryUrlError,
    parse_github_repository_url,
)
from core.storage.base import StorageSecurityError
from core.storage.factory import get_storage_backend
from core.storage.local import LocalStorageBackend


def test_local_storage_saves_reads_and_blocks_path_traversal(tmp_path):
    storage = LocalStorageBackend(tmp_path)
    saved_key = storage.save("repositories/repo-1/src/main.py", b"print('ok')\n")

    assert saved_key == "repositories/repo-1/src/main.py"
    assert storage.exists(saved_key) is True
    assert storage.read(saved_key) == b"print('ok')\n"

    for unsafe in ["../secret.txt", "/etc/passwd", "C:\\Windows\\win.ini", "a/../../b", "bad\x00key"]:
        with pytest.raises(StorageSecurityError):
            storage.save(unsafe, b"x")

    storage.delete_prefix("repositories/repo-1")
    assert storage.exists(saved_key) is False


def test_storage_factory_rejects_unimplemented_s3_explicitly(tmp_path):
    with pytest.raises(NotImplementedError):
        get_storage_backend(backend_name="s3", local_root=tmp_path)


@pytest.mark.parametrize(
    "raw_url,expected_id",
    [
        ("https://github.com/octocat/Hello-World", "octocat/Hello-World"),
        ("https://github.com/octocat/Hello-World.git", "octocat/Hello-World"),
        ("https://www.github.com/octocat/Hello-World/", "octocat/Hello-World"),
    ],
)
def test_parse_github_repository_url_valid(raw_url, expected_id):
    ref = parse_github_repository_url(raw_url)
    assert ref.identifier == expected_id
    assert ref.canonical_url == f"https://github.com/{expected_id}"


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "not-a-url",
        "ftp://github.com/octocat/Hello-World",
        "https://gitlab.com/octocat/Hello-World",
        "https://github.com/octocat",
        "https://github.com/octocat/Hello-World/tree/main",
        "https://user:pass@github.com/octocat/Hello-World",
        "https://github.com/octocat/..%2Fsecret",
    ],
)
def test_parse_github_repository_url_invalid(bad_url):
    with pytest.raises(InvalidRepositoryUrlError):
        parse_github_repository_url(bad_url)


def test_path_sanitization_ignored_binary_and_language_detection():
    assert sanitize_relative_path("src\\app\\main.py") == "src/app/main.py"
    with pytest.raises(UnsafeRepositoryPathError):
        sanitize_relative_path("../../etc/passwd")

    assert is_ignored_path(".git/config") is True
    assert is_ignored_path("frontend/node_modules/react/index.js") is True
    assert is_ignored_path("backend/.venv/Lib/site.py") is True
    assert is_ignored_path("dist/app.min.js") is True
    assert is_ignored_path("src/service.py") is False

    assert has_binary_extension("assets/logo.png") is True
    assert is_binary_content(b"\x89PNG\r\n\x1a\n\x00\x00") is True
    assert is_binary_content(b"def hello():\n    return 'world'\n") is False

    assert detect_language("src/main.py") == "python"
    assert detect_language("src/Main.java") == "java"
    assert detect_language("src/index.ts") == "typescript"
    assert detect_language("cmd/server.go") == "go"
    assert detect_language("Dockerfile") == "dockerfile"


def test_github_client_handles_rate_limit_404_auth_and_paginated_tree():
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/repos/missing/repo":
            return httpx.Response(404, json={"message": "Not Found"})
        if path == "/repos/rate/limit":
            return httpx.Response(
                403,
                headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "999999"},
                json={"message": "API rate limit exceeded"},
            )
        if path == "/repos/private/repo":
            return httpx.Response(401, json={"message": "Bad credentials"})
        if path == "/repos/empty/repo":
            return httpx.Response(
                200,
                json={"full_name": "empty/repo", "default_branch": "main", "private": False},
            )
        if path == "/repos/empty/repo/branches/main":
            return httpx.Response(404, json={"message": "Branch not found"})
        if path == "/repos/org/truncated/git/trees/sha123":
            return httpx.Response(200, json={"truncated": True, "tree": []})
        if path == "/repos/org/truncated/contents":
            return httpx.Response(
                200,
                json=[
                    {"type": "dir", "path": "src"},
                    {"type": "file", "path": "README.md", "sha": "b1", "size": 10},
                ],
            )
        if path == "/repos/org/truncated/contents/src":
            return httpx.Response(
                200,
                json=[
                    {"type": "file", "path": "src/app.py", "sha": "b2", "size": 25},
                ],
            )
        if path == "/repos/org/truncated/git/blobs/b2":
            encoded = base64.b64encode(b"print('hello')\n").decode()
            return httpx.Response(200, json={"encoding": "base64", "content": encoded})
        return httpx.Response(500, json={"message": "Unhandled test route"})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = GitHubClient(http_client=http_client)

    with pytest.raises(GitHubNotFoundError):
        client.get_repository("missing", "repo")

    with pytest.raises(GitHubRateLimitError):
        client.get_repository("rate", "limit")

    with pytest.raises(GitHubUnauthorizedError):
        client.get_repository("private", "repo")

    empty_meta = client.get_repository("empty", "repo")
    with pytest.raises(GitHubEmptyRepositoryError):
        client.get_branch_commit_sha("empty", "repo", empty_meta.default_branch)

    entries = client.get_tree_entries("org", "truncated", "sha123")
    assert [e.path for e in entries] == ["README.md", "src/app.py"]
    assert client.get_blob_bytes("org", "truncated", "b2") == b"print('hello')\n"
