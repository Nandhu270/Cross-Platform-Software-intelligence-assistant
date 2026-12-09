"""GitHub REST API client with pagination, rate-limit handling, and size safety."""

import base64
from dataclasses import dataclass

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


@dataclass(frozen=True)
class GitHubRepositoryMetadata:
    """Normalized metadata returned by GitHub /repos/<owner>/<repo>."""

    identifier: str
    html_url: str
    default_branch: str
    is_private: bool
    is_empty: bool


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

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "Universal-Software-Intelligence-Assistant/1.0",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"
        return headers

    def _request(self, method: str, path_or_url: str, params: dict | None = None):
        url = (
            path_or_url
            if path_or_url.startswith("http://") or path_or_url.startswith("https://")
            else f"{self.base_url}{path_or_url}"
        )

        try:
            if self._external_client is not None:
                response = self._external_client.request(
                    method, url, headers=self._headers(), params=params
                )
            else:
                with httpx.Client(timeout=self.timeout_seconds) as client:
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
        return GitHubRepositoryMetadata(
            identifier=data.get("full_name", f"{owner}/{repo}"),
            html_url=data.get("html_url", f"https://github.com/{owner}/{repo}"),
            default_branch=data.get("default_branch") or "main",
            is_private=bool(data.get("private", False)),
            is_empty=int(data.get("size", 0) or 0) == 0,
        )

    def get_branch_commit_sha(self, owner: str, repo: str, branch: str) -> str:
        """Fetch the latest commit SHA for the given branch."""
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
        return sha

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
