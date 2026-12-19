"""GitHub REST API client with pagination, rate-limit handling, and size safety."""

import base64
import tarfile
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable, Iterator

import httpx


class GitHubClientError(Exception):
    """Base error for GitHub API failures."""


class GitHubNotFoundError(GitHubClientError):
    """Raised when a repository, branch, or resource is missing (or private without auth)."""


class GitHubUnauthorizedError(GitHubClientError):
    """Raised when GitHub rejects authentication or private access is unauthorized."""


class GitHubRateLimitError(GitHubClientError):
    """Raised when GitHub API rate limiting blocks a request."""


class GitHubEmptyRepositoryError(GitHubClientError):
    """Raised when a repository has no commits or empty tree."""


class GitHubAPIError(GitHubClientError):
    """Raised on unexpected GitHub HTTP or transport errors."""


class GitHubTarballUnavailableError(GitHubClientError):
    """Raised when repository tarball streaming is unavailable (HTTP 404) so tree/blob fallback may run."""


@dataclass(frozen=True)
class GitHubRepositoryMetadata:
    """Normalized metadata returned by GitHub /repos/<owner>/<repo>."""

    identifier: str
    html_url: str
    default_branch: str
    is_private: bool
    is_empty: bool
    description: str = ""
    primary_language: str = ""
    topics: tuple[str, ...] = field(default_factory=tuple)
    stargazers_count: int = 0
    forks_count: int = 0
    open_issues_count: int = 0
    license_name: str = ""
    pushed_at: str = ""
    created_at: str = ""
    updated_at: str = ""


@dataclass(frozen=True)
class GitHubBranchMetadata:
    """Normalized head commit metadata returned by GitHub /repos/<owner>/<repo>/branches/<branch>."""

    name: str
    sha: str
    commit_date: str = ""
    author_name: str = ""
    author_email: str = ""
    message: str = ""
    html_url: str = ""


@dataclass(frozen=True)
class GitHubTreeEntry:
    """Normalized file entry inside a GitHub repository tree."""

    path: str
    sha: str
    size: int
    entry_type: str


class GitHubClient:
    """Synchronous GitHub REST API client using httpx."""

    def __init__(
        self,
        *,
        access_token: str | None = None,
        base_url: str = "https://api.github.com",
        timeout_seconds: int = 20,
        http_client: httpx.Client | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.access_token = access_token.strip() if access_token else None
        self.timeout_seconds = timeout_seconds
        self._external_client = http_client
        self._owned_client: httpx.Client | None = None

    def _get_client(self) -> httpx.Client:
        if self._external_client is not None:
            return self._external_client
        if self._owned_client is None:
            self._owned_client = httpx.Client(
                timeout=self.timeout_seconds,
                follow_redirects=True,
            )
        return self._owned_client

    def close(self) -> None:
        """Close the underlying pooled HTTP client if owned by this instance."""
        if self._owned_client is not None:
            self._owned_client.close()
            self._owned_client = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "Universal-Software-Intelligence-Assistant/1.0",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"
        return headers

    def _build_url(self, path_or_url: str) -> str:
        return (
            path_or_url
            if path_or_url.startswith("http://") or path_or_url.startswith("https://")
            else f"{self.base_url}{path_or_url}"
        )

    def _request(self, method: str, path_or_url: str, params: dict | None = None):
        url = self._build_url(path_or_url)
        client = self._get_client()

        try:
            response = client.request(
                method, url, headers=self._headers(), params=params
            )
        except httpx.RequestError as exc:
            raise GitHubAPIError(
                f"Failed to communicate with GitHub API: {exc}"
            ) from exc

        self._raise_for_status(response)
        return response

    def _raise_for_status(self, response: httpx.Response) -> None:
        if response.status_code < 400:
            return

        message = ""
        try:
            payload = response.json()
            if isinstance(payload, dict):
                message = str(payload.get("message", ""))
        except Exception:
            message = response.text[:200]

        if response.status_code == 401:
            raise GitHubUnauthorizedError(
                "GitHub authentication failed or token is invalid."
            )

        if response.status_code == 403:
            remaining = response.headers.get("X-RateLimit-Remaining", "")
            if remaining == "0" or "rate limit" in message.lower():
                reset_at = response.headers.get("X-RateLimit-Reset", "")
                suffix = f" (reset epoch: {reset_at})" if reset_at else ""
                raise GitHubRateLimitError(
                    f"GitHub API rate limit exceeded{suffix}."
                )
            raise GitHubUnauthorizedError(
                "Access to this GitHub resource is forbidden or unauthorized."
            )

        if response.status_code == 429:
            raise GitHubRateLimitError("GitHub API rate limit exceeded (HTTP 429).")

        if response.status_code == 404:
            raise GitHubNotFoundError(
                "Repository or resource not found on GitHub (or private without authorization)."
            )

        if response.status_code == 409 and "empty" in message.lower():
            raise GitHubEmptyRepositoryError("GitHub repository is empty.")

        raise GitHubAPIError(
            f"GitHub API returned HTTP {response.status_code}: {message or 'Unknown error'}"
        )

    def get_authenticated_user(self) -> dict:
        """Verify the configured access token by fetching /user."""
        if not self.access_token:
            raise GitHubUnauthorizedError("GitHub access token is required.")
        return self._request("GET", "/user").json()

    def get_repository(self, owner: str, repo: str) -> GitHubRepositoryMetadata:
        """Fetch repository metadata and detect empty repositories."""
        data = self._request("GET", f"/repos/{owner}/{repo}").json()
        license_obj = data.get("license") if isinstance(data.get("license"), dict) else {}
        topics_raw = data.get("topics") or []
        return GitHubRepositoryMetadata(
            identifier=data.get("full_name", f"{owner}/{repo}"),
            html_url=data.get("html_url", f"https://github.com/{owner}/{repo}"),
            default_branch=data.get("default_branch") or "main",
            is_private=bool(data.get("private", False)),
            is_empty=int(data.get("size", 0) or 0) == 0,
            description=str(data.get("description") or "").strip(),
            primary_language=str(data.get("language") or "").strip(),
            topics=tuple(str(t) for t in topics_raw if t),
            stargazers_count=int(data.get("stargazers_count") or 0),
            forks_count=int(data.get("forks_count") or 0),
            open_issues_count=int(data.get("open_issues_count") or 0),
            license_name=str(license_obj.get("spdx_id") or license_obj.get("name") or "").strip(),
            pushed_at=str(data.get("pushed_at") or "").strip(),
            created_at=str(data.get("created_at") or "").strip(),
            updated_at=str(data.get("updated_at") or "").strip(),
        )

    def get_branch_details(
        self, owner: str, repo: str, branch: str
    ) -> GitHubBranchMetadata:
        """Fetch the latest commit SHA, timestamp, author, and message for the given branch."""
        try:
            data = self._request(
                "GET", f"/repos/{owner}/{repo}/branches/{branch}"
            ).json()
        except GitHubNotFoundError as exc:
            raise GitHubEmptyRepositoryError(
                f"Branch '{branch}' has no commits or repository is empty."
            ) from exc

        commit = data.get("commit") or {}
        sha = commit.get("sha", "")
        if not sha:
            raise GitHubEmptyRepositoryError(
                "Repository does not contain an initial commit."
            )
        inner_commit = commit.get("commit") if isinstance(commit.get("commit"), dict) else {}
        committer = (
            inner_commit.get("committer")
            if isinstance(inner_commit.get("committer"), dict)
            else {}
        )
        author = (
            inner_commit.get("author")
            if isinstance(inner_commit.get("author"), dict)
            else {}
        )
        commit_date = str(
            committer.get("date") or author.get("date") or ""
        ).strip()
        author_name = str(
            author.get("name") or committer.get("name") or ""
        ).strip()
        author_email = str(
            author.get("email") or committer.get("email") or ""
        ).strip()
        return GitHubBranchMetadata(
            name=str(data.get("name") or branch),
            sha=sha,
            commit_date=commit_date,
            author_name=author_name,
            author_email=author_email,
            message=str(inner_commit.get("message") or "").strip(),
            html_url=str(commit.get("html_url") or "").strip(),
        )

    def get_branch_commit_sha(self, owner: str, repo: str, branch: str) -> str:
        """Fetch the latest commit SHA for the given branch."""
        return self.get_branch_details(owner, repo, branch).sha

    def list_branches(
        self, owner: str, repo: str, *, max_items: int = 30
    ) -> list[dict]:
        """List repository branches (bounded)."""
        per_page = min(max(1, max_items), 100)
        data = self._request(
            "GET",
            f"/repos/{owner}/{repo}/branches",
            params={"per_page": per_page},
        ).json()
        if not isinstance(data, list):
            return []
        return [
            {
                "name": str(item.get("name") or ""),
                "sha": str((item.get("commit") or {}).get("sha") or ""),
                "protected": bool(item.get("protected", False)),
            }
            for item in data[:max_items]
            if isinstance(item, dict) and item.get("name")
        ]

    def list_commits(
        self,
        owner: str,
        repo: str,
        *,
        branch: str = "",
        path: str = "",
        max_items: int = 25,
    ) -> list[dict]:
        """Fetch recent commits on a branch (optionally filtered by file path) including author, date, message, and URL."""
        per_page = min(max(1, max_items), 100)
        params: dict[str, object] = {"per_page": per_page}
        if branch:
            params["sha"] = branch
        clean_path = (path or "").strip().lstrip("/")
        if clean_path:
            params["path"] = clean_path
        data = self._request(
            "GET",
            f"/repos/{owner}/{repo}/commits",
            params=params,
        ).json()
        if not isinstance(data, list):
            return []
        return [item for item in data[:max_items] if isinstance(item, dict) and item.get("sha")]

    def list_pull_requests(
        self, owner: str, repo: str, *, state: str = "all", max_items: int = 25
    ) -> list[dict]:
        """Fetch recent pull requests sorted by latest update."""
        per_page = min(max(1, max_items), 100)
        data = self._request(
            "GET",
            f"/repos/{owner}/{repo}/pulls",
            params={
                "state": state,
                "sort": "updated",
                "direction": "desc",
                "per_page": per_page,
            },
        ).json()
        if not isinstance(data, list):
            return []
        return [item for item in data[:max_items] if isinstance(item, dict) and item.get("number") is not None]

    def list_issues(
        self, owner: str, repo: str, *, state: str = "all", max_items: int = 25
    ) -> list[dict]:
        """Fetch recent repository issues (excluding pull requests)."""
        per_page = min(max(1, max_items * 2), 100)
        data = self._request(
            "GET",
            f"/repos/{owner}/{repo}/issues",
            params={
                "state": state,
                "sort": "updated",
                "direction": "desc",
                "per_page": per_page,
            },
        ).json()
        if not isinstance(data, list):
            return []
        issues: list[dict] = []
        for item in data:
            if not isinstance(item, dict) or item.get("number") is None:
                continue
            # GitHub's /issues endpoint includes pull requests flagged by a 'pull_request' key.
            if "pull_request" in item:
                continue
            issues.append(item)
            if len(issues) >= max_items:
                break
        return issues

    def list_releases(
        self, owner: str, repo: str, *, max_items: int = 10
    ) -> list[dict]:
        """Fetch recent repository releases/tags."""
        per_page = min(max(1, max_items), 100)
        data = self._request(
            "GET",
            f"/repos/{owner}/{repo}/releases",
            params={"per_page": per_page},
        ).json()
        if not isinstance(data, list):
            return []
        return [
            {
                "id": item.get("id"),
                "tag_name": str(item.get("tag_name") or ""),
                "name": str(item.get("name") or item.get("tag_name") or ""),
                "published_at": str(item.get("published_at") or item.get("created_at") or ""),
                "html_url": str(item.get("html_url") or ""),
                "body": str(item.get("body") or "")[:4000],
                "prerelease": bool(item.get("prerelease", False)),
            }
            for item in data[:max_items]
            if isinstance(item, dict)
        ]

    def get_commit_detail(self, owner: str, repo: str, sha: str) -> dict:
        """Fetch full commit metadata including changed files and patches."""
        data = self._request("GET", f"/repos/{owner}/{repo}/commits/{sha}").json()
        return data if isinstance(data, dict) else {}

    def get_pull_request(self, owner: str, repo: str, number: int) -> dict:
        """Fetch a single pull request record by number."""
        data = self._request("GET", f"/repos/{owner}/{repo}/pulls/{number}").json()
        return data if isinstance(data, dict) else {}

    def list_pull_request_files(
        self, owner: str, repo: str, number: int, *, max_items: int = 25
    ) -> list[dict]:
        """Fetch changed files and patches for a pull request."""
        per_page = min(max(1, max_items), 100)
        data = self._request(
            "GET",
            f"/repos/{owner}/{repo}/pulls/{number}/files",
            params={"per_page": per_page},
        ).json()
        if not isinstance(data, list):
            return []
        return [item for item in data[:max_items] if isinstance(item, dict)]

    def list_pull_request_review_comments(
        self, owner: str, repo: str, number: int, *, max_items: int = 25
    ) -> list[dict]:
        """Fetch inline diff review comments on a pull request."""
        per_page = min(max(1, max_items), 100)
        data = self._request(
            "GET",
            f"/repos/{owner}/{repo}/pulls/{number}/comments",
            params={"per_page": per_page},
        ).json()
        if not isinstance(data, list):
            return []
        return [item for item in data[:max_items] if isinstance(item, dict)]

    def get_issue(self, owner: str, repo: str, number: int) -> dict:
        """Fetch a single GitHub issue (or PR issue object) by number."""
        data = self._request("GET", f"/repos/{owner}/{repo}/issues/{number}").json()
        return data if isinstance(data, dict) else {}

    def list_issue_comments(
        self, owner: str, repo: str, number: int, *, max_items: int = 25
    ) -> list[dict]:
        """Fetch conversation comments on a GitHub issue or pull request."""
        per_page = min(max(1, max_items), 100)
        data = self._request(
            "GET",
            f"/repos/{owner}/{repo}/issues/{number}/comments",
            params={"per_page": per_page},
        ).json()
        if not isinstance(data, list):
            return []
        return [item for item in data[:max_items] if isinstance(item, dict)]

    def get_languages(self, owner: str, repo: str) -> dict[str, int]:
        """Fetch language byte breakdown for a repository."""
        data = self._request("GET", f"/repos/{owner}/{repo}/languages").json()
        if not isinstance(data, dict):
            return {}
        return {str(k): int(v or 0) for k, v in data.items() if k}

    def list_contributors(
        self, owner: str, repo: str, *, max_items: int = 20
    ) -> list[dict]:
        """Fetch top contributors and contribution counts."""
        per_page = min(max(1, max_items), 100)
        data = self._request(
            "GET",
            f"/repos/{owner}/{repo}/contributors",
            params={"per_page": per_page},
        ).json()
        if not isinstance(data, list):
            return []
        return [
            {
                "login": str(item.get("login") or ""),
                "type": str(item.get("type") or "User"),
                "contributions": int(item.get("contributions") or 0),
                "html_url": str(item.get("html_url") or ""),
                "avatar_url": str(item.get("avatar_url") or ""),
            }
            for item in data[:max_items]
            if isinstance(item, dict) and item.get("login")
        ]

    def list_workflow_runs(
        self, owner: str, repo: str, *, max_items: int = 10
    ) -> list[dict]:
        """Fetch recent GitHub Actions workflow runs and their conclusions."""
        per_page = min(max(1, max_items), 50)
        data = self._request(
            "GET",
            f"/repos/{owner}/{repo}/actions/runs",
            params={"per_page": per_page},
        ).json()
        runs = data.get("workflow_runs") if isinstance(data, dict) else []
        if not isinstance(runs, list):
            return []
        return [
            {
                "id": item.get("id"),
                "name": str(item.get("name") or item.get("display_title") or "Workflow"),
                "display_title": str(item.get("display_title") or ""),
                "status": str(item.get("status") or ""),
                "conclusion": str(item.get("conclusion") or ""),
                "head_branch": str(item.get("head_branch") or ""),
                "head_sha": str(item.get("head_sha") or ""),
                "event": str(item.get("event") or ""),
                "created_at": str(item.get("created_at") or ""),
                "updated_at": str(item.get("updated_at") or ""),
                "html_url": str(item.get("html_url") or ""),
            }
            for item in runs[:max_items]
            if isinstance(item, dict)
        ]

    def get_file_content_at_ref(
        self, owner: str, repo: str, file_path: str, *, ref: str = ""
    ) -> tuple[bytes, str] | None:
        """Fetch a single file's raw bytes and HTML URL on a specific branch/commit ref."""
        clean_path = (file_path or "").strip().lstrip("/")
        if not clean_path:
            return None
        params = {"ref": ref} if ref else None
        data = self._request(
            "GET",
            f"/repos/{owner}/{repo}/contents/{clean_path}",
            params=params,
        ).json()
        if not isinstance(data, dict) or data.get("type") != "file":
            return None
        encoding = data.get("encoding", "")
        raw_content = data.get("content", "") or ""
        if encoding == "base64":
            raw_bytes = base64.b64decode(raw_content)
        else:
            raw_bytes = raw_content.encode("utf-8")
        return raw_bytes, str(data.get("html_url") or "")

    def search_repository_code(
        self, owner: str, repo: str, query: str, *, max_items: int = 5
    ) -> list[dict]:
        """Search code paths in a repository using GitHub Code Search API."""
        clean_q = " ".join((query or "").split())[:180]
        if not clean_q:
            return []
        per_page = min(max(1, max_items), 20)
        data = self._request(
            "GET",
            "/search/code",
            params={"q": f"{clean_q} repo:{owner}/{repo}", "per_page": per_page},
        ).json()
        items = data.get("items") if isinstance(data, dict) else []
        if not isinstance(items, list):
            return []
        return [
            {
                "path": str(item.get("path") or ""),
                "name": str(item.get("name") or ""),
                "sha": str(item.get("sha") or ""),
                "html_url": str(item.get("html_url") or ""),
            }
            for item in items[:max_items]
            if isinstance(item, dict) and item.get("path")
        ]

    def search_issues_and_prs(
        self, owner: str, repo: str, query: str, *, max_items: int = 5
    ) -> list[dict]:
        """Search issues and pull requests in a repository using GitHub Search API."""
        clean_q = " ".join((query or "").split())[:180]
        if not clean_q:
            return []
        per_page = min(max(1, max_items), 20)
        data = self._request(
            "GET",
            "/search/issues",
            params={"q": f"{clean_q} repo:{owner}/{repo}", "per_page": per_page},
        ).json()
        items = data.get("items") if isinstance(data, dict) else []
        if not isinstance(items, list):
            return []
        return [
            {
                "number": int(item.get("number") or 0),
                "title": str(item.get("title") or ""),
                "state": str(item.get("state") or ""),
                "html_url": str(item.get("html_url") or ""),
                "is_pull_request": bool(item.get("pull_request")),
            }
            for item in items[:max_items]
            if isinstance(item, dict) and item.get("number")
        ]

    def list_collaborators(
        self, owner: str, repo: str, *, max_items: int = 20
    ) -> list[dict]:
        """List repository collaborators (requires push/admin access on the repo)."""
        per_page = min(max(1, max_items), 100)
        data = self._request(
            "GET",
            f"/repos/{owner}/{repo}/collaborators",
            params={"per_page": per_page},
        ).json()
        if not isinstance(data, list):
            return []
        return [
            {
                "login": str(item.get("login") or ""),
                "role_name": str(item.get("role_name") or ""),
                "permissions": item.get("permissions") or {},
            }
            for item in data[:max_items]
            if isinstance(item, dict) and item.get("login")
        ]

    def list_dependabot_alerts(
        self, owner: str, repo: str, *, max_items: int = 15
    ) -> list[dict]:
        """Fetch repository Dependabot security alerts (requires security/admin scope)."""
        per_page = min(max(1, max_items), 50)
        data = self._request(
            "GET",
            f"/repos/{owner}/{repo}/dependabot/alerts",
            params={"per_page": per_page},
        ).json()
        if not isinstance(data, list):
            return []
        return [
            {
                "number": item.get("number"),
                "state": str(item.get("state") or ""),
                "severity": str(
                    ((item.get("security_advisory") or {}).get("severity") or "")
                ),
                "summary": str(
                    ((item.get("security_advisory") or {}).get("summary") or "")
                ),
                "package": str(
                    ((item.get("dependency") or {}).get("package") or {}).get("name") or ""
                ),
                "html_url": str(item.get("html_url") or ""),
            }
            for item in data[:max_items]
            if isinstance(item, dict)
        ]

    def get_tree_entries(
        self, owner: str, repo: str, commit_sha: str, max_entries: int = 5000
    ) -> list[GitHubTreeEntry]:
        """Fetch repository blob entries, falling back to paginated contents traversal if truncated."""
        data = self._request(
            "GET",
            f"/repos/{owner}/{repo}/git/trees/{commit_sha}",
            params={"recursive": "1"},
        ).json()

        raw_tree = data.get("tree") or []
        if not data.get("truncated", False):
            entries: list[GitHubTreeEntry] = []
            for item in raw_tree:
                if item.get("type") != "blob":
                    continue
                entries.append(
                    GitHubTreeEntry(
                        path=item["path"],
                        sha=item.get("sha", ""),
                        size=int(item.get("size", 0) or 0),
                        entry_type="blob",
                    )
                )
                if len(entries) >= max_entries:
                    break
            return entries

        return self._walk_contents_paginated(
            owner=owner, repo=repo, ref=commit_sha, max_entries=max_entries
        )

    def list_tree_paths_fast(self, owner: str, repo: str, ref: str) -> list[str]:
        """Return repository blob paths in a single Git Trees API call without recursive folder walks."""
        target_ref = (ref or "").strip() or "HEAD"
        data = self._request(
            "GET",
            f"/repos/{owner}/{repo}/git/trees/{target_ref}",
            params={"recursive": "1"},
        ).json()
        raw_tree = data.get("tree") if isinstance(data, dict) else []
        if not isinstance(raw_tree, list):
            return []
        return [
            str(item.get("path") or "")
            for item in raw_tree
            if isinstance(item, dict) and item.get("type") == "blob" and item.get("path")
        ]

    def _walk_contents_paginated(
        self, *, owner: str, repo: str, ref: str, max_entries: int
    ) -> list[GitHubTreeEntry]:
        """Walk repository directories recursively using GitHub Contents API."""
        entries: list[GitHubTreeEntry] = []
        queue = [""]

        while queue and len(entries) < max_entries:
            current_dir = queue.pop(0)
            api_path = (
                f"/repos/{owner}/{repo}/contents/{current_dir}"
                if current_dir
                else f"/repos/{owner}/{repo}/contents"
            )
            response = self._request("GET", api_path, params={"ref": ref})
            items = response.json()
            if not isinstance(items, list):
                continue

            for item in items:
                item_type = item.get("type")
                if item_type == "dir":
                    queue.append(item["path"])
                elif item_type == "file":
                    entries.append(
                        GitHubTreeEntry(
                            path=item["path"],
                            sha=item.get("sha", ""),
                            size=int(item.get("size", 0) or 0),
                            entry_type="blob",
                        )
                    )
                    if len(entries) >= max_entries:
                        break
        return entries

    def get_blob_bytes(self, owner: str, repo: str, blob_sha: str) -> bytes:
        """Fetch and decode a git blob by SHA."""
        data = self._request(
            "GET", f"/repos/{owner}/{repo}/git/blobs/{blob_sha}"
        ).json()
        encoding = data.get("encoding", "")
        raw_content = data.get("content", "")
        if encoding == "base64":
            return base64.b64decode(raw_content)
        return raw_content.encode("utf-8")

    @contextmanager
    def iter_tarball_entries(
        self,
        owner: str,
        repo: str,
        ref: str,
        *,
        memory_limit_bytes: int = 64 * 1024 * 1024,
        max_download_bytes: int = 512 * 1024 * 1024,
    ) -> Iterator[Iterator[tuple[str, int, Callable[[], bytes]]]]:
        """Download repo tarball into a memory-first auto-deleted spool and yield file readers.

        Yields tuples of `(relative_path, size, read_bytes_fn)`. Zero extracted source files
        are persisted to disk, and the temporary spool is deleted immediately on exit.
        """
        url = self._build_url(f"/repos/{owner}/{repo}/tarball/{ref}")
        client = self._get_client()
        spool = tempfile.SpooledTemporaryFile(max_size=max(1024 * 1024, memory_limit_bytes))
        try:
            try:
                with client.stream(
                    "GET", url, headers=self._headers(), follow_redirects=True
                ) as response:
                    if response.status_code == 404:
                        response.read()
                        raise GitHubTarballUnavailableError(
                            "Repository tarball endpoint returned HTTP 404."
                        )
                    if response.status_code >= 400:
                        response.read()
                        self._raise_for_status(response)

                    downloaded = 0
                    for chunk in response.iter_bytes(chunk_size=65536):
                        if not chunk:
                            continue
                        downloaded += len(chunk)
                        if downloaded > max_download_bytes:
                            raise GitHubAPIError(
                                f"Repository tarball exceeds maximum download size ({max_download_bytes} bytes)."
                            )
                        spool.write(chunk)
            except httpx.RequestError as exc:
                raise GitHubAPIError(
                    f"Failed to download GitHub repository archive: {exc}"
                ) from exc

            spool.seek(0)
            try:
                tf = tarfile.open(fileobj=spool, mode="r:gz")
            except (tarfile.TarError, EOFError, OSError) as exc:
                raise GitHubAPIError(f"Invalid GitHub tarball archive: {exc}") from exc

            def _entry_iter() -> Iterator[tuple[str, int, Callable[[], bytes]]]:
                with tf:
                    for member in tf:
                        # Skip directories, symlinks, hardlinks, and git pax_global_header metadata.
                        if not member.isreg():
                            continue
                        raw_name = (member.name or "").lstrip("./")
                        if not raw_name or raw_name == "pax_global_header":
                            continue
                        if "/" in raw_name:
                            _, rel_path = raw_name.split("/", 1)
                        else:
                            rel_path = raw_name
                        if not rel_path:
                            continue

                        def _read_member(m=member) -> bytes:
                            fobj = tf.extractfile(m)
                            if fobj is None:
                                return b""
                            with fobj:
                                return fobj.read()

                        yield rel_path, int(member.size or 0), _read_member

            yield _entry_iter()
        finally:
            spool.close()
