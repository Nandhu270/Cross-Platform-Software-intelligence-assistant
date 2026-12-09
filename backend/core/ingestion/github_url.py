"""Strict GitHub repository URL parser and validator."""

import re
from dataclasses import dataclass
from urllib.parse import urlparse

_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class InvalidRepositoryUrlError(ValueError):
    """Raised when a supplied repository URL is invalid or unsupported."""


@dataclass(frozen=True)
class GitHubRepoRef:
    """Canonical GitHub repository reference."""

    owner: str
    repo: str
    identifier: str
    canonical_url: str


def parse_github_repository_url(raw_url: str) -> GitHubRepoRef:
    """Validate and normalize a GitHub repository URL to https://github.com/<owner>/<repo>."""
    if not raw_url or not isinstance(raw_url, str):
        raise InvalidRepositoryUrlError("Repository URL is required.")

    candidate = raw_url.strip()
    parsed = urlparse(candidate)

    if parsed.scheme not in {"https", "http"}:
        raise InvalidRepositoryUrlError(
            "Repository URL must use https:// (or http://) pointing to github.com."
        )

    host = (parsed.hostname or "").lower()
    if host not in {"github.com", "www.github.com"}:
        raise InvalidRepositoryUrlError(
            "Only github.com repository URLs are currently supported."
        )

    if parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise InvalidRepositoryUrlError(
            "Repository URL must not include credentials, query parameters, or fragments."
        )

    segments = [seg for seg in parsed.path.split("/") if seg]
    if len(segments) != 2:
        raise InvalidRepositoryUrlError(
            "Repository URL must match https://github.com/<owner>/<repository>."
        )

    owner, repo = segments
    if repo.endswith(".git"):
        repo = repo[:-4]

    if not owner or not repo or repo in {".", ".."} or ".." in repo:
        raise InvalidRepositoryUrlError("Invalid GitHub repository owner or name.")

    if not _OWNER_RE.match(owner) or not _REPO_RE.match(repo):
        raise InvalidRepositoryUrlError(
            "Repository owner or name contains unsupported characters."
        )

    identifier = f"{owner}/{repo}"
    canonical_url = f"https://github.com/{identifier}"
    return GitHubRepoRef(
        owner=owner,
        repo=repo,
        identifier=identifier,
        canonical_url=canonical_url,
    )
