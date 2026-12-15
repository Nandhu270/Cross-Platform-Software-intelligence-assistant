"""Fetch, normalize, persist, and index GitHub repository metadata, commits/diffs, PRs/diffs/comments, issues/comments, and insights."""

import json
import logging

from django.conf import settings
from django.utils.dateparse import parse_datetime

from apps.ingestion.models import Repository
from apps.knowledge_base.models import CacheTier, ExternalSourceType
from apps.knowledge_base.services.multi_source_service import ingest_external_source
from core.ingestion.github_client import (
    GitHubBranchMetadata,
    GitHubClient,
    GitHubClientError,
    GitHubRepositoryMetadata,
)

logger = logging.getLogger(__name__)


def _safe_list_call(fn, *args, **kwargs) -> list:
    """Call an optional GitHub context endpoint without failing repository sync on 404/disabled features."""
    try:
        return list(fn(*args, **kwargs) or [])
    except GitHubClientError as exc:
        logger.debug("Optional GitHub context endpoint skipped: %s", exc)
        return []


def _safe_dict_call(fn, *args, **kwargs) -> dict:
    """Call an optional GitHub dict endpoint gracefully."""
    try:
        val = fn(*args, **kwargs)
        return dict(val) if isinstance(val, dict) else {}
    except GitHubClientError as exc:
        logger.debug("Optional GitHub context dict endpoint skipped: %s", exc)
        return {}


def normalize_commit_payload(
    *,
    commit_item: dict,
    branch: str = "",
    detail_item: dict | None = None,
    max_files: int = 20,
    max_patch_chars: int | None = None,
) -> dict:
    """Normalize a commit summary + optional detailed file diffs into canonical CommitRecordParser JSON."""
    patch_limit = max(
        500,
        int(
            max_patch_chars
            if max_patch_chars is not None
            else getattr(settings, "INGESTION_GITHUB_MAX_PATCH_CHARS", 6000)
        ),
    )
    raw_files = (
        (detail_item or {}).get("files")
        or commit_item.get("files")
        or []
    )
    compact_files = []
    for f in raw_files[:max_files]:
        if not isinstance(f, dict):
            continue
        fname = str(f.get("filename") or f.get("path") or "")
        if not fname:
            continue
        compact_files.append(
            {
                "filename": fname,
                "status": str(f.get("status") or "modified"),
                "additions": int(f.get("additions") or 0),
                "deletions": int(f.get("deletions") or 0),
                "patch": str(f.get("patch") or "")[:patch_limit],
            }
        )
    merged = {**commit_item, **(detail_item or {})}
    if branch:
        merged["branch"] = branch
    if compact_files:
        merged["files"] = compact_files
    return merged


def normalize_pr_payload(
    *,
    pr_item: dict,
    files: list[dict] | None = None,
    review_comments: list[dict] | None = None,
    issue_comments: list[dict] | None = None,
    max_files: int = 25,
    max_patch_chars: int | None = None,
    max_comments: int = 20,
) -> dict:
    """Normalize a PR record with changed file patches and flattened review/discussion comments."""
    patch_limit = max(
        500,
        int(
            max_patch_chars
            if max_patch_chars is not None
            else getattr(settings, "INGESTION_GITHUB_MAX_PATCH_CHARS", 6000)
        ),
    )
    compact_files = []
    for f in (files if files is not None else pr_item.get("changed_files") or [])[:max_files]:
        if not isinstance(f, dict):
            continue
        fname = str(f.get("filename") or f.get("path") or "")
        if not fname:
            continue
        compact_files.append(
            {
                "filename": fname,
                "status": str(f.get("status") or "modified"),
                "additions": int(f.get("additions") or 0),
                "deletions": int(f.get("deletions") or 0),
                "patch": str(f.get("patch") or "")[:patch_limit],
            }
        )

    normalized_comments = []
    for raw_c in [*(review_comments or []), *(issue_comments or [])]:
        if not isinstance(raw_c, dict):
            continue
        body = str(raw_c.get("body") or "").strip()
        if not body:
            continue
        user_obj = raw_c.get("user") if isinstance(raw_c.get("user"), dict) else {}
        author = str(user_obj.get("login") or raw_c.get("author") or "reviewer")
        normalized_comments.append(
            {
                "id": str(raw_c.get("id") or ""),
                "author": author,
                "path": str(raw_c.get("path") or ""),
                "created_at": str(raw_c.get("created_at") or ""),
                "body": body[:1200],
            }
        )
        if len(normalized_comments) >= max_comments:
            break

    merged = dict(pr_item)
    if compact_files:
        merged["changed_files"] = compact_files
    if normalized_comments:
        merged["review_comments"] = normalized_comments
    return merged


def normalize_issue_payload(
    *,
    issue_item: dict,
    comments: list[dict] | None = None,
    max_comments: int = 20,
) -> dict:
    """Normalize a GitHub Issue record + comments into JiraIssueParser/GitHub Issue JSON schema."""
    issue_num = issue_item.get("number")
    user_obj = issue_item.get("user") if isinstance(issue_item.get("user"), dict) else {}
    norm_comments = []
    for raw_c in (comments or [])[:max_comments]:
        if not isinstance(raw_c, dict):
            continue
        body = str(raw_c.get("body") or "").strip()
        if not body:
            continue
        c_user = raw_c.get("user") if isinstance(raw_c.get("user"), dict) else {}
        norm_comments.append(
            {
                "id": str(raw_c.get("id") or ""),
                "author": {"displayName": str(c_user.get("login") or raw_c.get("author") or "user")},
                "created_at": str(raw_c.get("created_at") or ""),
                "body": body[:1200],
            }
        )
    return {
        "id": str(issue_item.get("id") or issue_num),
        "key": f"#{issue_num}",
        "url": str(issue_item.get("html_url") or ""),
        "fields": {
            "issue_key": f"#{issue_num}",
            "summary": str(issue_item.get("title") or f"Issue #{issue_num}"),
            "description": str(issue_item.get("body") or ""),
            "status": str(issue_item.get("state") or "open"),
            "issue_type": "GitHub Issue",
            "labels": [
                str(lbl.get("name") or lbl) if isinstance(lbl, dict) else str(lbl)
                for lbl in (issue_item.get("labels") or [])
                if lbl
            ],
            "author": str(user_obj.get("login") or ""),
            "created_at": str(issue_item.get("created_at") or ""),
            "updated_at": str(issue_item.get("updated_at") or ""),
            "comments": norm_comments,
        },
    }


def _summarize_commit(item: dict, *, files_changed: list[dict] | None = None) -> dict:
    commit_obj = item.get("commit") if isinstance(item.get("commit"), dict) else {}
    author_obj = commit_obj.get("author") if isinstance(commit_obj.get("author"), dict) else {}
    committer_obj = commit_obj.get("committer") if isinstance(commit_obj.get("committer"), dict) else {}
    gh_author = item.get("author") if isinstance(item.get("author"), dict) else {}
    sha = str(item.get("sha") or "")
    message = str(commit_obj.get("message") or "").strip()
    commit_date = str(committer_obj.get("date") or author_obj.get("date") or "").strip()
    author_name = str(
        author_obj.get("name")
        or gh_author.get("login")
        or committer_obj.get("name")
        or ""
    ).strip()
    files = files_changed or item.get("files") or []
    return {
        "sha": sha,
        "short_sha": sha[:12],
        "message": message.splitlines()[0][:240] if message else sha[:12],
        "author": author_name,
        "date": commit_date,
        "html_url": str(item.get("html_url") or ""),
        "files_changed_count": len(files),
        "files_preview": [
            str(f.get("filename") or f.get("path") or "")
            for f in files[:6]
            if isinstance(f, dict) and (f.get("filename") or f.get("path"))
        ],
    }


def _summarize_pr(
    item: dict,
    *,
    changed_files_count: int = 0,
    comments_count: int = 0,
    files_preview: list[str] | None = None,
) -> dict:
    user_obj = item.get("user") if isinstance(item.get("user"), dict) else {}
    base_obj = item.get("base") if isinstance(item.get("base"), dict) else {}
    head_obj = item.get("head") if isinstance(item.get("head"), dict) else {}
    return {
        "number": item.get("number"),
        "title": str(item.get("title") or ""),
        "state": str(item.get("state") or "open"),
        "author": str(user_obj.get("login") or ""),
        "base_branch": str(base_obj.get("ref") or ""),
        "head_branch": str(head_obj.get("ref") or ""),
        "created_at": str(item.get("created_at") or ""),
        "updated_at": str(item.get("updated_at") or ""),
        "merged_at": str(item.get("merged_at") or ""),
        "html_url": str(item.get("html_url") or ""),
        "changed_files_count": changed_files_count,
        "comments_count": comments_count,
        "files_preview": files_preview or [],
    }


def _summarize_issue(item: dict, *, comments_count: int = 0) -> dict:
    user_obj = item.get("user") if isinstance(item.get("user"), dict) else {}
    labels = [
        str(lbl.get("name") or lbl) if isinstance(lbl, dict) else str(lbl)
        for lbl in (item.get("labels") or [])
        if lbl
    ]
    return {
        "number": item.get("number"),
        "title": str(item.get("title") or ""),
        "state": str(item.get("state") or "open"),
        "author": str(user_obj.get("login") or ""),
        "labels": labels[:10],
        "created_at": str(item.get("created_at") or ""),
        "updated_at": str(item.get("updated_at") or ""),
        "html_url": str(item.get("html_url") or ""),
        "comments_count": comments_count,
    }


def _format_languages_breakdown(raw_langs: dict[str, int]) -> list[dict]:
    total = sum(max(0, int(v or 0)) for v in raw_langs.values())
    if total <= 0:
        return []
    ordered = sorted(raw_langs.items(), key=lambda kv: kv[1], reverse=True)
    return [
        {
            "language": lang,
            "bytes": int(num_bytes),
            "percentage": round((int(num_bytes) / total) * 100.0, 2),
        }
        for lang, num_bytes in ordered[:15]
    ]


def _build_insights_markdown(
    *,
    repo_meta: GitHubRepositoryMetadata,
    branch_meta: GitHubBranchMetadata,
    languages: list[dict],
    contributors: list[dict],
    workflow_runs: list[dict],
    releases: list[dict],
) -> str:
    lines = [
        f"# Repository Overview: {repo_meta.identifier}",
        f"- URL: {repo_meta.html_url}",
        f"- Default Branch: {repo_meta.default_branch}",
        f"- Latest Commit: {branch_meta.sha} ({branch_meta.commit_date or 'unknown date'}) by {branch_meta.author_name or 'unknown'}",
        f"- Stars: {repo_meta.stargazers_count} | Forks: {repo_meta.forks_count} | Open Issues: {repo_meta.open_issues_count} | License: {repo_meta.license_name or 'N/A'}",
    ]
    if repo_meta.description:
        lines.append(f"\n## Description\n{repo_meta.description}")
    if languages:
        lines.append("\n## Language Breakdown")
        for item in languages:
            lines.append(f"- {item['language']}: {item['percentage']}% ({item['bytes']} bytes)")
    if contributors:
        lines.append("\n## Top Contributors")
        for c in contributors[:20]:
            ctype = str(c.get("type") or "User")
            lines.append(f"- {c['login']} ({ctype}): {c['contributions']} contributions")
    if workflow_runs:
        lines.append("\n## Recent GitHub Actions CI Runs")
        for run in workflow_runs[:10]:
            lines.append(
                f"- {run['name']} (branch={run['head_branch']}, status={run['status']}, conclusion={run['conclusion'] or 'pending'}, updated={run['updated_at']}): {run['display_title']}"
            )
    if releases:
        lines.append("\n## Recent Releases")
        for rel in releases[:10]:
            lines.append(f"- {rel['tag_name']} ({rel['published_at']}): {rel['name']}")
    return "\n".join(lines).strip()


def apply_branch_head_metadata(
    repository: Repository,
    repo_meta: GitHubRepositoryMetadata,
    branch_meta: GitHubBranchMetadata,
) -> None:
    """Apply repository and default-branch latest commit metadata directly onto Repository."""
    repository.latest_commit_sha = branch_meta.sha
    repository.latest_commit_date = (
        parse_datetime(branch_meta.commit_date) if branch_meta.commit_date else None
    )
    repository.latest_commit_author = (branch_meta.author_name or "")[:255]
    repository.latest_commit_message = branch_meta.message or ""

    meta_dict = dict(repository.github_metadata or {})
    meta_dict.update(
        {
            "description": repo_meta.description,
            "primary_language": repo_meta.primary_language,
            "topics": list(repo_meta.topics),
            "stargazers_count": repo_meta.stargazers_count,
            "forks_count": repo_meta.forks_count,
            "open_issues_count": repo_meta.open_issues_count,
            "license_name": repo_meta.license_name,
            "pushed_at": repo_meta.pushed_at,
            "created_at": repo_meta.created_at,
            "updated_at": repo_meta.updated_at,
            "latest_commit_url": branch_meta.html_url,
            "latest_commit_date_iso": branch_meta.commit_date,
        }
    )
    repository.github_metadata = meta_dict


def sync_github_engineering_context(
    *,
    client: GitHubClient,
    owner: str,
    repo: str,
    repository: Repository,
    repo_meta: GitHubRepositoryMetadata,
    branch_meta: GitHubBranchMetadata,
    acting_user,
    storage_backend=None,
) -> dict:
    """Fetch bounded detailed commits, PRs/diffs/comments, issues/comments, and repo insights."""
    if not getattr(settings, "INGESTION_GITHUB_SYNC_CONTEXT", True):
        return {"commits": 0, "pull_requests": 0, "issues": 0, "branches": 0, "releases": 0}

    max_commits = max(1, int(getattr(settings, "INGESTION_GITHUB_MAX_COMMITS", 25)))
    max_prs = max(1, int(getattr(settings, "INGESTION_GITHUB_MAX_PRS", 25)))
    max_issues = max(1, int(getattr(settings, "INGESTION_GITHUB_MAX_ISSUES", 25)))
    max_branches = max(1, int(getattr(settings, "INGESTION_GITHUB_MAX_BRANCHES", 30)))
    max_releases = max(1, int(getattr(settings, "INGESTION_GITHUB_MAX_RELEASES", 10)))

    detail_commits_cap = max(0, int(getattr(settings, "INGESTION_GITHUB_DETAIL_COMMITS", 12)))
    detail_prs_cap = max(0, int(getattr(settings, "INGESTION_GITHUB_DETAIL_PRS", 12)))
    detail_issues_cap = max(0, int(getattr(settings, "INGESTION_GITHUB_DETAIL_ISSUES", 12)))

    branches = _safe_list_call(client.list_branches, owner, repo, max_items=max_branches)
    raw_commits = _safe_list_call(
        client.list_commits, owner, repo, branch=repo_meta.default_branch, max_items=max_commits
    )
    raw_prs = _safe_list_call(
        client.list_pull_requests, owner, repo, state="all", max_items=max_prs
    )
    raw_issues = _safe_list_call(
        client.list_issues, owner, repo, state="all", max_items=max_issues
    )
    releases = _safe_list_call(client.list_releases, owner, repo, max_items=max_releases)
    raw_languages = _safe_dict_call(client.get_languages, owner, repo)
    languages = _format_languages_breakdown(raw_languages)
    contributors = _safe_list_call(client.list_contributors, owner, repo, max_items=30)
    workflow_runs = _safe_list_call(client.list_workflow_runs, owner, repo, max_items=10)

    commits_ingested = 0
    commit_summaries: list[dict] = []
    for idx, item in enumerate(raw_commits):
        sha = str(item.get("sha") or "")
        if not sha:
            continue
        detail = (
            _safe_dict_call(client.get_commit_detail, owner, repo, sha)
            if idx < detail_commits_cap
            else {}
        )
        payload = normalize_commit_payload(
            commit_item=item,
            branch=repo_meta.default_branch,
            detail_item=detail,
        )
        commit_summaries.append(_summarize_commit(payload, files_changed=payload.get("files")))

        commit_obj = payload.get("commit") if isinstance(payload.get("commit"), dict) else {}
        committer_obj = commit_obj.get("committer") if isinstance(commit_obj.get("committer"), dict) else {}
        author_obj = commit_obj.get("author") if isinstance(commit_obj.get("author"), dict) else {}
        ts = str(committer_obj.get("date") or author_obj.get("date") or "")
        try:
            ingest_external_source(
                user=acting_user,
                project_id=repository.project_id,
                repository_id=repository.id,
                source_type=ExternalSourceType.COMMIT,
                external_id=sha,
                file_path=f"github/commits/{sha[:12]}.json",
                source_url=str(item.get("html_url") or ""),
                source_timestamp=ts or None,
                version=f"{sha[:12]}-f{len(payload.get('files') or [])}",
                raw_bytes=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                auto_index=False,
                cache_tier=CacheTier.CORE,
                extra_metadata={"branch": repo_meta.default_branch},
                storage=storage_backend,
            )
            commits_ingested += 1
        except Exception as exc:
            logger.debug("Skipping commit %s ingestion: %s", sha[:12], exc)

    prs_ingested = 0
    pr_summaries: list[dict] = []
    for idx, item in enumerate(raw_prs):
        pr_num = item.get("number")
        if pr_num is None:
            continue
        if idx < detail_prs_cap:
            pr_files = _safe_list_call(client.list_pull_request_files, owner, repo, int(pr_num), max_items=25)
            pr_review_comments = _safe_list_call(
                client.list_pull_request_review_comments, owner, repo, int(pr_num), max_items=15
            )
            pr_issue_comments = _safe_list_call(
                client.list_issue_comments, owner, repo, int(pr_num), max_items=15
            )
        else:
            pr_files, pr_review_comments, pr_issue_comments = [], [], []

        payload = normalize_pr_payload(
            pr_item=item,
            files=pr_files,
            review_comments=pr_review_comments,
            issue_comments=pr_issue_comments,
        )
        changed_files = payload.get("changed_files") or []
        comments = payload.get("review_comments") or []
        pr_summaries.append(
            _summarize_pr(
                item,
                changed_files_count=len(changed_files),
                comments_count=len(comments),
                files_preview=[f.get("filename", "") for f in changed_files[:6]],
            )
        )
        ts = str(item.get("merged_at") or item.get("updated_at") or item.get("created_at") or "")
        try:
            ingest_external_source(
                user=acting_user,
                project_id=repository.project_id,
                repository_id=repository.id,
                source_type=ExternalSourceType.PULL_REQUEST,
                external_id=f"pr-{pr_num}",
                file_path=f"github/pulls/PR-{pr_num}.json",
                title=f"PR #{pr_num}: {str(item.get('title') or '').strip()}"[:300],
                source_url=str(item.get("html_url") or ""),
                source_timestamp=ts or None,
                version=f"{str(item.get('updated_at') or '1')[:32]}-f{len(changed_files)}-c{len(comments)}",
                raw_bytes=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                auto_index=False,
                cache_tier=CacheTier.CORE,
                storage=storage_backend,
            )
            prs_ingested += 1
        except Exception as exc:
            logger.debug("Skipping PR #%s ingestion: %s", pr_num, exc)

    issues_ingested = 0
    issue_summaries: list[dict] = []
    for idx, item in enumerate(raw_issues):
        issue_num = item.get("number")
        if issue_num is None:
            continue
        comments = (
            _safe_list_call(client.list_issue_comments, owner, repo, int(issue_num), max_items=20)
            if idx < detail_issues_cap
            else []
        )
        normalized_issue = normalize_issue_payload(issue_item=item, comments=comments)
        norm_comments = normalized_issue["fields"].get("comments") or []
        issue_summaries.append(_summarize_issue(item, comments_count=len(norm_comments)))

        ts = str(item.get("updated_at") or item.get("created_at") or "")
        try:
            ingest_external_source(
                user=acting_user,
                project_id=repository.project_id,
                repository_id=repository.id,
                source_type=ExternalSourceType.GITHUB_ISSUE,
                external_id=f"issue-{issue_num}",
                file_path=f"github/issues/ISSUE-{issue_num}.json",
                title=f"#{issue_num}: {str(item.get('title') or '').strip()}"[:300],
                source_url=str(item.get("html_url") or ""),
                source_timestamp=ts or None,
                version=f"{str(item.get('updated_at') or '1')[:32]}-c{len(norm_comments)}",
                raw_bytes=json.dumps(normalized_issue, ensure_ascii=False).encode("utf-8"),
                auto_index=False,
                cache_tier=CacheTier.CORE,
                storage=storage_backend,
            )
            issues_ingested += 1
        except Exception as exc:
            logger.debug("Skipping issue #%s ingestion: %s", issue_num, exc)

    # Persist lightweight Markdown summary of repository insights (languages, contributors, CI runs) for RAG.
    if languages or contributors or workflow_runs or releases:
        insights_md = _build_insights_markdown(
            repo_meta=repo_meta,
            branch_meta=branch_meta,
            languages=languages,
            contributors=contributors,
            workflow_runs=workflow_runs,
            releases=releases,
        )
        try:
            ingest_external_source(
                user=acting_user,
                project_id=repository.project_id,
                repository_id=repository.id,
                source_type=ExternalSourceType.MARKDOWN,
                external_id=f"repo-insights:{repository.id}",
                file_path="github/REPOSITORY_INSIGHTS.md",
                title=f"GitHub Insights: {repo_meta.identifier}",
                source_url=repo_meta.html_url,
                source_timestamp=branch_meta.commit_date or None,
                version=branch_meta.sha[:12],
                raw_bytes=insights_md.encode("utf-8"),
                auto_index=False,
                cache_tier=CacheTier.CORE,
                storage=storage_backend,
            )
        except Exception as exc:
            logger.debug("Skipping repo insights markdown ingestion: %s", exc)

    meta_dict = dict(repository.github_metadata or {})
    meta_dict.update(
        {
            "branches": branches,
            "branches_count": len(branches),
            "releases": releases,
            "releases_count": len(releases),
            "languages": languages,
            "contributors": contributors,
            "workflow_runs": workflow_runs,
            "recent_commits": commit_summaries,
            "recent_pull_requests": pr_summaries,
            "recent_issues": issue_summaries,
            "counts": {
                "branches": len(branches),
                "commits": len(commit_summaries),
                "pull_requests": len(pr_summaries),
                "issues": len(issue_summaries),
                "releases": len(releases),
                "contributors": len(contributors),
                "workflow_runs": len(workflow_runs),
            },
        }
    )
    repository.github_metadata = meta_dict
    repository.save(update_fields=["github_metadata", "updated_at"])

    return {
        "commits": commits_ingested,
        "pull_requests": prs_ingested,
        "issues": issues_ingested,
        "branches": len(branches),
        "releases": len(releases),
    }
