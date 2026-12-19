"""Specialized parsers for Jira issues, Pull Requests, and Git Commit records."""

import json

from core.ingestion.jira_client import extract_adf_text
from core.parsing.interfaces import BaseDocumentParser
from core.parsing.models import ParseErrorRecord, ParsedImport, ParsedSymbol, ParseResult


def _safe_json_dict(content: str) -> tuple[dict | None, str | None]:
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        return None, f"Invalid JSON record payload: {exc}"
    if not isinstance(parsed, dict):
        return None, "Record payload must be a JSON object."
    return parsed, None


class JiraIssueParser(BaseDocumentParser):
    """Parse Jira or GitHub issue JSON payloads preserving key, status, comments, URL, and permissions."""

    name = "jira_issue_parser"
    version = "1.0.0"
    supported_languages = ("json", "jira", "github_issue")
    supported_document_types = ("jira_issue", "github_issue")

    def parse(
        self,
        *,
        document_id: str,
        file_path: str,
        content: str,
        language: str,
        document_type: str,
        source_metadata: dict | None = None,
    ) -> ParseResult:
        meta = dict(source_metadata or {})
        if not content or not content.strip():
            return ParseResult(
                document_id=document_id,
                file_path=file_path,
                language=language,
                document_type=document_type,
                source_metadata=meta,
                parser_name=self.name,
                parser_version=self.version,
                status="empty",
            )

        data, err = _safe_json_dict(content)
        if err or data is None:
            return ParseResult(
                document_id=document_id,
                file_path=file_path,
                language=language,
                document_type=document_type,
                source_metadata=meta,
                parser_name=self.name,
                parser_version=self.version,
                status="partial",
                errors=[ParseErrorRecord(message=err or "Invalid Jira payload", severity="error")],
            )

        fields = data.get("fields") if isinstance(data.get("fields"), dict) else data
        issue_key = str(data.get("key") or fields.get("issue_key") or data.get("issue_id") or document_id)
        issue_id = str(data.get("id") or fields.get("issue_id") or issue_key)
        summary = str(fields.get("summary") or fields.get("title") or issue_key)
        description = extract_adf_text(fields.get("description"))
        status_raw = fields.get("status")
        issue_status = (
            str(status_raw.get("name") or "")
            if isinstance(status_raw, dict)
            else str(status_raw or "")
        )
        priority_raw = fields.get("priority")
        priority = (
            str(priority_raw.get("name") or "")
            if isinstance(priority_raw, dict)
            else str(priority_raw or "")
        )
        issue_type_raw = fields.get("issuetype") or fields.get("issue_type")
        issue_type = (
            str(issue_type_raw.get("name") or "")
            if isinstance(issue_type_raw, dict)
            else str(issue_type_raw or "Task")
        )
        labels = [str(lbl) for lbl in (fields.get("labels") or [])]
        components = [
            str(comp.get("name") or comp) if isinstance(comp, dict) else str(comp)
            for comp in (fields.get("components") or [])
            if comp
        ]
        fix_versions = [
            str(ver.get("name") or ver) if isinstance(ver, dict) else str(ver)
            for ver in (fields.get("fixVersions") or fields.get("fix_versions") or [])
            if ver
        ]
        project_raw = fields.get("project")
        jira_project_key = (
            str(project_raw.get("key") or "")
            if isinstance(project_raw, dict)
            else (issue_key.split("-", 1)[0] if "-" in issue_key else "")
        )
        assignee_raw = fields.get("assignee")
        assignee = (
            str(assignee_raw.get("displayName") or assignee_raw.get("name") or "")
            if isinstance(assignee_raw, dict)
            else str(assignee_raw or "")
        )
        reporter_raw = fields.get("reporter")
        reporter = (
            str(reporter_raw.get("displayName") or reporter_raw.get("name") or "")
            if isinstance(reporter_raw, dict)
            else str(reporter_raw or "")
        )
        parent_raw = fields.get("parent")
        parent_key = (
            str(parent_raw.get("key") or "")
            if isinstance(parent_raw, dict)
            else str(parent_raw or "")
        )
        issue_links = []
        for link in fields.get("issuelinks") or []:
            if not isinstance(link, dict):
                continue
            link_type = (link.get("type") or {})
            for direction_key, label_dir in (
                ("inwardIssue", link_type.get("inward") or "relates to"),
                ("outwardIssue", link_type.get("outward") or "relates to"),
            ):
                target_issue = link.get(direction_key)
                if isinstance(target_issue, dict) and target_issue.get("key"):
                    t_fields = target_issue.get("fields") or {}
                    issue_links.append(
                        f"{label_dir} {target_issue['key']}: {t_fields.get('summary') or ''}".strip(": ")
                    )

        source_url = str(data.get("url") or fields.get("source_url") or data.get("self") or meta.get("source_url") or "")
        created_at = str(fields.get("created") or fields.get("created_at") or meta.get("source_timestamp") or "")
        updated_at = str(fields.get("updated") or fields.get("updated_at") or created_at)
        permissions = data.get("permissions") or fields.get("permissions") or meta.get("permissions") or {}

        raw_comments = fields.get("comments")
        if isinstance(fields.get("comment"), dict):
            raw_comments = fields["comment"].get("comments")
        comments = []
        for idx, c in enumerate(raw_comments or [], start=1):
            if isinstance(c, dict):
                author_val = c.get("author")
                author = (
                    str(author_val.get("displayName") or author_val.get("name") or "")
                    if isinstance(author_val, dict)
                    else str(author_val or "")
                )
                body = extract_adf_text(c.get("body")).strip()
                if body:
                    comments.append(
                        {
                            "comment_id": str(c.get("id") or idx),
                            "author": author,
                            "created_at": str(c.get("created") or c.get("created_at") or ""),
                            "body": body,
                        }
                    )

        total_lines = max(1, len(content.splitlines()))
        meta.update(
            {
                "issue_id": issue_id,
                "issue_key": issue_key,
                "jira_project_key": jira_project_key,
                "title": summary,
                "summary": summary,
                "description": description,
                "issue_status": issue_status,
                "priority": priority,
                "issue_type": issue_type,
                "labels": labels,
                "components": components,
                "fix_versions": fix_versions,
                "assignee": assignee,
                "reporter": reporter,
                "parent_key": parent_key,
                "issue_links": issue_links,
                "comments": comments,
                "source_url": source_url,
                "created_at": created_at,
                "updated_at": updated_at,
                "permissions": permissions,
                "headings": [f"{issue_key}: {summary}"],
            }
        )

        return ParseResult(
            document_id=document_id,
            file_path=file_path,
            language=language,
            document_type=document_type,
            symbols=[
                ParsedSymbol(
                    name=issue_key,
                    kind="jira_issue",
                    qualified_name=f"{issue_key}: {summary}",
                    start_line=1,
                    end_line=total_lines,
                )
            ],
            imports=[ParsedImport(module=f"label:{lbl}", kind="tag") for lbl in labels],
            source_metadata=meta,
            parser_name=self.name,
            parser_version=self.version,
            status="parsed",
        )


class PullRequestParser(BaseDocumentParser):
    """Parse Pull Request JSON payloads preserving PR number, diff files, comments, SHA, and URL."""

    name = "pull_request_parser"
    version = "1.0.0"
    supported_languages = ("json", "pull_request")
    supported_document_types = ("pull_request",)

    def parse(
        self,
        *,
        document_id: str,
        file_path: str,
        content: str,
        language: str,
        document_type: str,
        source_metadata: dict | None = None,
    ) -> ParseResult:
        meta = dict(source_metadata or {})
        if not content or not content.strip():
            return ParseResult(
                document_id=document_id,
                file_path=file_path,
                language=language,
                document_type=document_type,
                source_metadata=meta,
                parser_name=self.name,
                parser_version=self.version,
                status="empty",
            )

        data, err = _safe_json_dict(content)
        if err or data is None:
            return ParseResult(
                document_id=document_id,
                file_path=file_path,
                language=language,
                document_type=document_type,
                source_metadata=meta,
                parser_name=self.name,
                parser_version=self.version,
                status="partial",
                errors=[ParseErrorRecord(message=err or "Invalid PR payload", severity="error")],
            )

        pr_number = str(data.get("number") or data.get("pr_number") or data.get("pr_id") or document_id)
        pr_id = str(data.get("id") or data.get("pr_id") or pr_number)
        title = str(data.get("title") or f"PR #{pr_number}")
        body = str(data.get("body") or data.get("description") or "")
        pr_state = str(data.get("state") or "open")
        author_raw = data.get("user") or data.get("author")
        author = (
            str(author_raw.get("login") or author_raw.get("name") or "")
            if isinstance(author_raw, dict)
            else str(author_raw or "")
        )
        base_branch = str(
            (data.get("base") or {}).get("ref")
            if isinstance(data.get("base"), dict)
            else data.get("base_branch") or ""
        )
        head_branch = str(
            (data.get("head") or {}).get("ref")
            if isinstance(data.get("head"), dict)
            else data.get("head_branch") or ""
        )
        merge_commit_sha = str(data.get("merge_commit_sha") or data.get("commit_sha") or "")
        source_url = str(data.get("html_url") or data.get("source_url") or data.get("url") or meta.get("source_url") or "")
        created_at = str(data.get("created_at") or meta.get("source_timestamp") or "")
        updated_at = str(data.get("updated_at") or created_at)
        merged_at = str(data.get("merged_at") or "")
        changed_files = data.get("changed_files") or data.get("files") or []
        review_comments = data.get("review_comments") or data.get("comments") or []
        permissions = data.get("permissions") or meta.get("permissions") or {}

        file_imports = []
        for f in changed_files:
            fname = f.get("filename") or f.get("path") if isinstance(f, dict) else str(f)
            if fname:
                file_imports.append(ParsedImport(module=str(fname), kind="changed_file"))

        total_lines = max(1, len(content.splitlines()))
        meta.update(
            {
                "pr_id": pr_id,
                "pr_number": pr_number,
                "title": title,
                "description": body,
                "pr_state": pr_state,
                "author": author,
                "base_branch": base_branch,
                "head_branch": head_branch,
                "commit_sha": merge_commit_sha,
                "changed_files": changed_files,
                "review_comments": review_comments,
                "source_url": source_url,
                "created_at": created_at,
                "updated_at": updated_at,
                "merged_at": merged_at,
                "timestamp": merged_at or updated_at or created_at,
                "permissions": permissions,
                "headings": [f"PR #{pr_number}: {title}"],
            }
        )

        return ParseResult(
            document_id=document_id,
            file_path=file_path,
            language=language,
            document_type=document_type,
            symbols=[
                ParsedSymbol(
                    name=f"PR #{pr_number}",
                    kind="pull_request",
                    qualified_name=f"PR #{pr_number}: {title}",
                    start_line=1,
                    end_line=total_lines,
                )
            ],
            imports=file_imports,
            source_metadata=meta,
            parser_name=self.name,
            parser_version=self.version,
            status="parsed",
        )


class CommitRecordParser(BaseDocumentParser):
    """Parse Git commit JSON payloads preserving SHA, message, author, changed files, and URL."""

    name = "commit_record_parser"
    version = "1.0.0"
    supported_languages = ("json", "commit")
    supported_document_types = ("commit",)

    def parse(
        self,
        *,
        document_id: str,
        file_path: str,
        content: str,
        language: str,
        document_type: str,
        source_metadata: dict | None = None,
    ) -> ParseResult:
        meta = dict(source_metadata or {})
        if not content or not content.strip():
            return ParseResult(
                document_id=document_id,
                file_path=file_path,
                language=language,
                document_type=document_type,
                source_metadata=meta,
                parser_name=self.name,
                parser_version=self.version,
                status="empty",
            )

        data, err = _safe_json_dict(content)
        if err or data is None:
            return ParseResult(
                document_id=document_id,
                file_path=file_path,
                language=language,
                document_type=document_type,
                source_metadata=meta,
                parser_name=self.name,
                parser_version=self.version,
                status="partial",
                errors=[ParseErrorRecord(message=err or "Invalid commit payload", severity="error")],
            )

        commit_obj = data.get("commit") if isinstance(data.get("commit"), dict) else data
        commit_sha = str(data.get("sha") or data.get("commit_sha") or commit_obj.get("sha") or document_id)
        message = str(commit_obj.get("message") or data.get("message") or "").strip()
        first_line = message.splitlines()[0] if message else commit_sha[:12]

        author_obj = commit_obj.get("author") if isinstance(commit_obj.get("author"), dict) else {}
        author = str(author_obj.get("name") or data.get("author") or "")
        timestamp = str(author_obj.get("date") or data.get("timestamp") or meta.get("source_timestamp") or "")
        branch = str(data.get("branch") or "")
        source_url = str(data.get("html_url") or data.get("source_url") or data.get("url") or meta.get("source_url") or "")
        files_changed = data.get("files") or data.get("files_changed") or []
        permissions = data.get("permissions") or meta.get("permissions") or {}

        file_imports = []
        for f in files_changed:
            fname = f.get("filename") or f.get("path") if isinstance(f, dict) else str(f)
            if fname:
                file_imports.append(ParsedImport(module=str(fname), kind="changed_file"))

        total_lines = max(1, len(content.splitlines()))
        meta.update(
            {
                "commit_sha": commit_sha,
                "source_commit_sha": commit_sha,
                "title": first_line,
                "message": message,
                "author": author,
                "timestamp": timestamp,
                "branch": branch,
                "files_changed": files_changed,
                "source_url": source_url,
                "permissions": permissions,
                "headings": [f"Commit {commit_sha[:12]}: {first_line}"],
            }
        )

        return ParseResult(
            document_id=document_id,
            file_path=file_path,
            language=language,
            document_type=document_type,
            symbols=[
                ParsedSymbol(
                    name=commit_sha[:12],
                    kind="commit",
                    qualified_name=f"Commit {commit_sha[:12]}: {first_line}",
                    start_line=1,
                    end_line=total_lines,
                )
            ],
            imports=file_imports,
            source_metadata=meta,
            parser_name=self.name,
            parser_version=self.version,
            status="parsed",
        )
