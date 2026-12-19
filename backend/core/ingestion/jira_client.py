"""Jira Cloud & Data Center REST API client (v3 & v2 fallback) + Atlassian Document Format parser."""

from __future__ import annotations

import base64
import time
from typing import Any

import httpx


class JiraClientError(Exception):
    """Base error raised for Jira REST API failures."""

    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class JiraUnauthorizedError(JiraClientError):
    """Raised when Jira rejects credentials or requires authentication."""


class JiraForbiddenError(JiraClientError):
    """Raised when Jira credentials lack permission for the requested project/issue."""


class JiraNotFoundError(JiraClientError):
    """Raised when the requested Jira issue or endpoint does not exist."""


class JiraRateLimitError(JiraClientError):
    """Raised when Jira rate-limits API requests (HTTP 429)."""


_DEFAULT_ISSUE_FIELDS = [
    "summary",
    "description",
    "status",
    "priority",
    "issuetype",
    "labels",
    "components",
    "fixVersions",
    "comment",
    "issuelinks",
    "assignee",
    "reporter",
    "created",
    "updated",
    "project",
    "parent",
    "subtasks",
]


def extract_adf_text(node: Any) -> str:
    """Convert Atlassian Document Format (ADF v3 JSON) or plain strings into clean readable text."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node.strip()
    if isinstance(node, list):
        parts = [extract_adf_text(item) for item in node]
        return "\n".join(p for p in parts if p)
    if not isinstance(node, dict):
        return str(node).strip()

    node_type = str(node.get("type") or "").lower()
    attrs = node.get("attrs") if isinstance(node.get("attrs"), dict) else {}
    content = node.get("content") if isinstance(node.get("content"), list) else []

    if node_type == "text":
        text = str(node.get("text") or "")
        for mark in node.get("marks") or []:
            if isinstance(mark, dict) and mark.get("type") == "link":
                href = ((mark.get("attrs") or {}).get("href") or "").strip()
                if href and href not in text:
                    text = f"[{text}]({href})"
        return text

    if node_type == "hardbreak":
        return "\n"

    if node_type == "mention":
        return str(attrs.get("text") or attrs.get("id") or "@user")

    if node_type == "emoji":
        return str(attrs.get("text") or attrs.get("shortName") or "")

    if node_type in {"inlinecard", "blockcard", "embedcard"}:
        return str(attrs.get("url") or "").strip()

    if node_type == "rule":
        return "---"

    if node_type == "codeblock":
        lang = str(attrs.get("language") or "").strip()
        inner = "".join(_extract_adf_inline(child) for child in content).strip("\n")
        return f"```{lang}\n{inner}\n```" if inner else ""

    if node_type == "heading":
        level = max(1, min(6, int(attrs.get("level") or 3)))
        inner = "".join(_extract_adf_inline(child) for child in content).strip()
        return f"{'#' * level} {inner}" if inner else ""

    if node_type == "paragraph":
        inner = "".join(_extract_adf_inline(child) for child in content).strip()
        return inner

    if node_type == "blockquote":
        inner = "\n".join(extract_adf_text(child) for child in content).strip()
        if not inner:
            return ""
        return "\n".join(f"> {line}" for line in inner.splitlines())

    if node_type in {"bulletlist", "orderedlist"}:
        items: list[str] = []
        for idx, item in enumerate(content, start=1):
            item_text = extract_adf_text(item).strip()
            if item_text:
                prefix = f"{idx}." if node_type == "orderedlist" else "-"
                lines = item_text.splitlines()
                items.append(f"{prefix} {lines[0]}")
                for cont_line in lines[1:]:
                    items.append(f"  {cont_line}")
        return "\n".join(items)

    if node_type == "listitem":
        return "\n".join(p for p in (extract_adf_text(c) for c in content) if p)

    if node_type == "table":
        rows: list[str] = []
        for row in content:
            row_text = extract_adf_text(row)
            if row_text:
                rows.append(row_text)
        return "\n".join(rows)

    if node_type == "tablerow":
        cells = [
            extract_adf_text(cell).replace("\n", " ").strip()
            for cell in content
            if isinstance(cell, dict)
        ]
        cells = [c for c in cells if c]
        return f"| {' | '.join(cells)} |" if cells else ""

    if node_type in {"tablecell", "tableheader"}:
        return " ".join(p for p in (extract_adf_text(c) for c in content) if p).strip()

    if node_type in {"panel", "expand", "nestedexpand", "doc", "mediagroup", "mediasingle"}:
        parts = [extract_adf_text(child) for child in content]
        return "\n\n".join(p for p in parts if p)

    if content:
        parts = [extract_adf_text(child) for child in content]
        return "\n".join(p for p in parts if p)

    return str(node.get("text") or "").strip()


def _extract_adf_inline(node: Any) -> str:
    if isinstance(node, dict) and str(node.get("type") or "").lower() in {"text", "hardbreak", "mention", "emoji", "inlinecard"}:
        return extract_adf_text(node)
    return extract_adf_text(node)


class JiraClient:
    """HTTP client for Jira Cloud REST v3 and Jira Server/Data Center REST v2."""

    def __init__(
        self,
        *,
        base_url: str,
        email: str = "",
        api_token: str = "",
        auth_type: str = "auto",
        timeout_seconds: int = 20,
        max_retries: int = 2,
        client: httpx.Client | None = None,
    ):
        clean_base = (base_url or "").strip().rstrip("/")
        if not clean_base:
            raise ValueError("Jira base_url is required.")
        self.base_url = clean_base
        self.email = (email or "").strip()
        self.api_token = (api_token or "").strip()
        self.auth_type = (auth_type or "auto").strip().lower()
        self.max_retries = max(0, int(max_retries))
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout_seconds, follow_redirects=True)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _build_headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "User-Agent": "GridLink-Software-Assistant/1.0",
        }
        mode = self.auth_type
        if mode == "auto":
            if self.email and self.api_token:
                mode = "basic"
            elif self.api_token:
                mode = "bearer"
            else:
                mode = "none"

        if mode == "basic":
            if not self.email or not self.api_token:
                raise JiraUnauthorizedError(
                    "Jira Basic authentication requires both email and API token.",
                    status_code=401,
                )
            token_bytes = f"{self.email}:{self.api_token}".encode("utf-8")
            encoded = base64.b64encode(token_bytes).decode("ascii")
            headers["Authorization"] = f"Basic {encoded}"
        elif mode == "bearer":
            if not self.api_token:
                raise JiraUnauthorizedError(
                    "Jira Bearer authentication requires a Personal Access Token.",
                    status_code=401,
                )
            headers["Authorization"] = f"Bearer {self.api_token}"
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}/{path.lstrip('/')}"
        headers = self._build_headers()
        if json_body is not None:
            headers["Content-Type"] = "application/json"

        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = self._client.request(
                    method,
                    url,
                    headers=headers,
                    params=params,
                    json=json_body,
                )
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    time.sleep(min(2.0, 0.5 * (2**attempt)))
                    continue
                raise JiraClientError(
                    f"Failed to connect to Jira ({self.base_url}): {exc}"
                ) from exc

            status_code = response.status_code
            content_type = (response.headers.get("content-type") or "").lower()
            raw_text = response.text or ""

            if status_code == 401:
                raise JiraUnauthorizedError(
                    "Jira rejected the request (401 Unauthorized). Check your Jira email/API token or PAT.",
                    status_code=401,
                )
            if status_code == 403:
                raise JiraForbiddenError(
                    "Jira denied access (403 Forbidden). Verify your Jira account can view this project/issue.",
                    status_code=403,
                )
            if status_code == 429:
                if attempt < self.max_retries:
                    retry_after = response.headers.get("Retry-After")
                    delay = float(retry_after) if (retry_after and retry_after.isdigit()) else 1.5
                    time.sleep(min(5.0, max(0.5, delay)))
                    continue
                raise JiraRateLimitError(
                    "Jira rate limit exceeded (429 Too Many Requests). Retry shortly.",
                    status_code=429,
                )
            if status_code >= 500:
                if attempt < self.max_retries:
                    time.sleep(min(3.0, 0.6 * (2**attempt)))
                    continue
                raise JiraClientError(
                    f"Jira returned server error HTTP {status_code}.",
                    status_code=status_code,
                )

            if status_code == 404:
                err_detail = self._extract_error_detail(response)
                raise JiraNotFoundError(
                    err_detail or f"Jira resource not found at {path} (404).",
                    status_code=404,
                )
            if status_code >= 400:
                err_detail = self._extract_error_detail(response)
                raise JiraClientError(
                    err_detail or f"Jira API error HTTP {status_code}.",
                    status_code=status_code,
                )

            if "text/html" in content_type or raw_text.lstrip().lower().startswith(("<!doctype", "<html")):
                raise JiraUnauthorizedError(
                    "Jira returned an HTML login/SSO page instead of API JSON. "
                    "Please connect Jira credentials (Email + API Token or Bearer PAT).",
                    status_code=401,
                )

            try:
                payload = response.json()
            except ValueError as exc:
                raise JiraClientError(
                    f"Jira returned invalid JSON from {path}.",
                    status_code=status_code,
                ) from exc

            if isinstance(payload, dict):
                return payload
            return {"data": payload}

        raise JiraClientError(f"Jira request failed: {last_exc}")

    @staticmethod
    def _extract_error_detail(response: httpx.Response) -> str:
        try:
            data = response.json()
        except ValueError:
            return (response.text or "").strip()[:300]
        if isinstance(data, dict):
            msgs = list(data.get("errorMessages") or [])
            errors = data.get("errors")
            if isinstance(errors, dict):
                msgs.extend(f"{k}: {v}" for k, v in errors.items())
            if data.get("message"):
                msgs.append(str(data["message"]))
            if msgs:
                return "; ".join(str(m) for m in msgs if m)[:300]
        return ""

    def validate_connection(self) -> dict[str, Any]:
        """Verify credentials (or anonymous server reachability) via /myself or /serverInfo."""
        has_creds = bool(self.api_token or self.email)
        if has_creds:
            for endpoint in ("/rest/api/3/myself", "/rest/api/2/myself"):
                try:
                    data = self._request("GET", endpoint)
                    return {
                        "account_id": str(data.get("accountId") or ""),
                        "display_name": str(data.get("displayName") or data.get("name") or ""),
                        "email": str(data.get("emailAddress") or self.email or ""),
                        "authenticated": True,
                    }
                except JiraNotFoundError:
                    continue
        for endpoint in ("/rest/api/3/serverInfo", "/rest/api/2/serverInfo"):
            try:
                info = self._request("GET", endpoint)
                return {
                    "server_title": str(info.get("serverTitle") or ""),
                    "version": str(info.get("version") or ""),
                    "authenticated": has_creds,
                }
            except JiraNotFoundError:
                continue
        raise JiraClientError(f"Could not verify Jira REST API at {self.base_url}.")

    def get_issue(self, issue_key: str) -> dict[str, Any]:
        """Fetch a single Jira issue, falling back from REST API v3 to v2."""
        clean_key = (issue_key or "").strip().upper()
        if not clean_key:
            raise ValueError("Jira issue key is required.")
        params = {"fields": ",".join(_DEFAULT_ISSUE_FIELDS)}
        try:
            issue = self._request("GET", f"/rest/api/3/issue/{clean_key}", params=params)
        except JiraNotFoundError as exc:
            # Retry v2 in case the host is an older Jira Server without v3 endpoints
            try:
                issue = self._request("GET", f"/rest/api/2/issue/{clean_key}", params=params)
            except JiraNotFoundError:
                raise JiraNotFoundError(
                    f"Jira issue {clean_key} was not found at {self.base_url}.",
                    status_code=404,
                ) from exc
        return self._annotate_issue_url(issue)

    def search_issues(
        self,
        *,
        jql: str,
        max_results: int = 25,
    ) -> list[dict[str, Any]]:
        """Search Jira issues using JQL via v3 (/search/jql) with v2 fallback (/search)."""
        cap = max(1, min(int(max_results or 25), 100))
        collected: list[dict[str, Any]] = []
        v3_unsupported = False

        # Try Jira Cloud v3 enhanced search endpoint first (POST /rest/api/3/search/jql)
        next_page_token: str | None = None
        while len(collected) < cap and not v3_unsupported:
            page_size = min(50, cap - len(collected))
            body: dict[str, Any] = {
                "jql": jql,
                "maxResults": page_size,
                "fields": _DEFAULT_ISSUE_FIELDS,
            }
            if next_page_token:
                body["nextPageToken"] = next_page_token
            try:
                data = self._request("POST", "/rest/api/3/search/jql", json_body=body)
            except JiraNotFoundError:
                v3_unsupported = True
                break
            except JiraClientError as exc:
                # Some Jira Server/DC instances return 405 on POST /3/search/jql
                if exc.status_code in {405, 415}:
                    v3_unsupported = True
                    break
                raise

            batch = data.get("issues") or []
            for item in batch:
                collected.append(self._annotate_issue_url(item))
            next_page_token = data.get("nextPageToken")
            if not batch or not next_page_token or data.get("isLast"):
                break

        if not v3_unsupported:
            return collected[:cap]

        # Fallback to classic Jira Server/DC /rest/api/2/search
        start_at = 0
        while len(collected) < cap:
            page_size = min(50, cap - len(collected))
            data = self._request(
                "GET",
                "/rest/api/2/search",
                params={
                    "jql": jql,
                    "startAt": start_at,
                    "maxResults": page_size,
                    "fields": ",".join(_DEFAULT_ISSUE_FIELDS),
                },
            )
            batch = data.get("issues") or []
            for item in batch:
                collected.append(self._annotate_issue_url(item))
            total = int(data.get("total") or len(collected))
            start_at += len(batch)
            if not batch or start_at >= total:
                break

        return collected[:cap]

    def _annotate_issue_url(self, issue: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(issue, dict):
            return {}
        enriched = dict(issue)
        key = str(enriched.get("key") or "").strip().upper()
        if key and not enriched.get("url"):
            enriched["url"] = f"{self.base_url}/browse/{key}"
        return enriched
