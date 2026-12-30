"""Validation and parsing utilities for Jira URLs, project links, and issue keys."""

from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse
import ipaddress
import re

JIRA_ISSUE_KEY_RE = re.compile(r"\b([A-Z][A-Z0-9_]{1,15}-\d{1,7})\b")
JIRA_URL_RE = re.compile(
    r"https?://[^\s<>\"'\)\]]+/(?:browse|issues|projects|jira/software|jira/core|jira/servicedesk)/[^\s<>\"'\)\]]*",
    re.IGNORECASE,
)

# Common non-Jira KEY-DIGITS tokens that match [A-Z]+-\d+ in code/commits/text.
_NON_JIRA_PREFIXES = frozenset(
    {
        "UTF",
        "SHA",
        "MD",
        "HTTP",
        "HTTPS",
        "TLS",
        "SSL",
        "AES",
        "RSA",
        "JDK",
        "JRE",
        "JVM",
        "ISO",
        "RFC",
        "PR",
        "ISSUE",
        "MR",
        "ERR",
        "EC",
        "X",
        "V",
    }
)


class InvalidJiraUrlError(ValueError):
    """Raised when a user-supplied Jira URL or issue key is malformed or unsafe."""


@dataclass(frozen=True)
class ParsedJiraTarget:
    """Normalized representation of a Jira issue, project, board, or JQL target."""

    base_url: str
    target_type: str  # "issue" | "project" | "jql"
    issue_key: str = ""
    project_key: str = ""
    jql: str = ""
    normalized_url: str = ""


def extract_jira_issue_keys(text: str) -> list[str]:
    """Extract likely Jira issue keys (e.g. DHIS2-22596, PROJ-42) filtering tech false positives."""
    if not text:
        return []
    seen: set[str] = set()
    keys: list[str] = []
    for match in JIRA_ISSUE_KEY_RE.finditer(text):
        key = match.group(1).upper()
        prefix = key.split("-", 1)[0]
        if prefix in _NON_JIRA_PREFIXES:
            continue
        if key not in seen:
            seen.add(key)
            keys.append(key)
    return keys


def extract_jira_urls(text: str) -> list[str]:
    """Extract unique Jira URLs from free-form text (chat prompts, comments, descriptions)."""
    if not text:
        return []
    seen: set[str] = set()
    urls: list[str] = []
    for match in JIRA_URL_RE.finditer(text):
        raw = match.group(0).rstrip(".,;:!?")
        if raw not in seen:
            seen.add(raw)
            urls.append(raw)
    return urls


def _validate_jira_host(hostname: str) -> None:
    host = (hostname or "").strip().lower()
    if not host:
        raise InvalidJiraUrlError("Jira URL must include a valid host name.")
    if host in {"localhost", "127.0.0.1", "0.0.0.0", "::1", "169.254.169.254"}:
        raise InvalidJiraUrlError("Local or metadata Jira hosts are not permitted.")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
        raise InvalidJiraUrlError("Private or internal IP addresses are not permitted for Jira URLs.")


def parse_jira_target(raw_input: str, *, default_base_url: str = "") -> ParsedJiraTarget:
    """Parse a Jira issue/project URL, Jira base URL + JQL, or bare issue key (with default_base_url)."""
    raw = (raw_input or "").strip()
    if not raw:
        raise InvalidJiraUrlError("Please enter a Jira URL or issue key.")

    # Allow bare issue key like "DHIS2-22596" when a default Jira base URL is configured
    if JIRA_ISSUE_KEY_RE.fullmatch(raw.upper()) and "://" not in raw:
        base = normalize_jira_base_url(default_base_url)
        issue_key = raw.upper()
        project_key = issue_key.split("-", 1)[0]
        return ParsedJiraTarget(
            base_url=base,
            target_type="issue",
            issue_key=issue_key,
            project_key=project_key,
            jql=f'key = "{issue_key}"',
            normalized_url=f"{base}/browse/{issue_key}",
        )

    if not re.match(r"^https?://", raw, re.IGNORECASE):
        raw = f"https://{raw.lstrip('/')}"

    parsed = urlparse(raw)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise InvalidJiraUrlError("Jira URL must start with http:// or https://.")
    if parsed.username or parsed.password:
        raise InvalidJiraUrlError("Do not embed credentials inside the Jira URL.")
    _validate_jira_host(parsed.hostname or "")

    path = parsed.path or "/"
    query = parse_qs(parsed.query or "")
    origin = f"{parsed.scheme.lower()}://{parsed.netloc}"

    # 1. Check ?jql=... query FIRST so list/filter URLs that also include &selectedIssue=...
    # keep the full JQL query rather than collapsing to a single issue.
    jql_vals = query.get("jql") or []
    if jql_vals and jql_vals[0].strip():
        jql_str = jql_vals[0].strip()
        base_url = _derive_base_url(origin, path)
        proj_key = ""
        jql_proj_match = re.search(
            r'\bproject\s*=\s*"?([A-Z][A-Z0-9_]{1,15})"?\b',
            jql_str,
            re.IGNORECASE,
        )
        if jql_proj_match:
            proj_key = jql_proj_match.group(1).upper()
        else:
            path_proj_match = re.search(
                r"/projects/([A-Z][A-Z0-9_]{1,15})(?:/|$)",
                path,
                re.IGNORECASE,
            )
            if path_proj_match:
                proj_key = path_proj_match.group(1).upper()
        return ParsedJiraTarget(
            base_url=base_url,
            target_type="jql",
            issue_key="",
            project_key=proj_key,
            jql=jql_str,
            normalized_url=raw,
        )

    # 2. Check ?selectedIssue=KEY-123 (Jira Cloud software boards / backlog / issues view without ?jql=)
    selected_issues = query.get("selectedIssue") or query.get("selectedissue") or []
    for candidate in selected_issues:
        m = JIRA_ISSUE_KEY_RE.fullmatch(candidate.strip().upper())
        if m:
            issue_key = m.group(1).upper()
            project_key = issue_key.split("-", 1)[0]
            base_url = _derive_base_url(origin, path)
            return ParsedJiraTarget(
                base_url=base_url,
                target_type="issue",
                issue_key=issue_key,
                project_key=project_key,
                jql=f'key = "{issue_key}"',
                normalized_url=f"{base_url}/browse/{issue_key}",
            )

    # 3. Check explicit /browse/KEY-123 or /issues/KEY-123 (with optional subpath like /jira/browse/...)
    issue_match = re.search(
        r"(?P<prefix>.*?)/(?:browse|issues)/(?P<key>[A-Z][A-Z0-9_]{1,15}-\d{1,7})(?:[/?#].*)?$",
        path,
        re.IGNORECASE,
    )
    if issue_match:
        prefix = issue_match.group("prefix") or ""
        issue_key = issue_match.group("key").upper()
        project_key = issue_key.split("-", 1)[0]
        base_url = _derive_base_url(origin, prefix)
        return ParsedJiraTarget(
            base_url=base_url,
            target_type="issue",
            issue_key=issue_key,
            project_key=project_key,
            jql=f'key = "{issue_key}"',
            normalized_url=f"{base_url}/browse/{issue_key}",
        )

    # 4. Check project URL: /jira/software/projects/KEY/... or /projects/KEY/...
    proj_match = re.search(
        r"(?P<prefix>.*?)/projects/(?P<pkey>[A-Z][A-Z0-9_]{1,15})(?:/|$)",
        path,
        re.IGNORECASE,
    )
    if proj_match:
        prefix = proj_match.group("prefix") or ""
        project_key = proj_match.group("pkey").upper()
        base_url = _derive_base_url(origin, prefix)
        return ParsedJiraTarget(
            base_url=base_url,
            target_type="project",
            issue_key="",
            project_key=project_key,
            jql=f'project = "{project_key}" ORDER BY updated DESC',
            normalized_url=f"{base_url}/jira/software/projects/{project_key}/issues"
            if "/jira/" in path.lower()
            else f"{base_url}/projects/{project_key}",
        )

    raise InvalidJiraUrlError(
        "Could not recognize a Jira issue key, project key, or JQL filter from the URL. "
        "Examples: https://your-domain.atlassian.net/browse/PROJ-123 or "
        "https://your-domain.atlassian.net/jira/software/projects/PROJ/issues"
    )


def normalize_jira_base_url(raw_url: str) -> str:
    """Validate and normalize a Jira site base URL (e.g. https://company.atlassian.net)."""
    raw = (raw_url or "").strip()
    if not raw:
        raise InvalidJiraUrlError(
            "Jira base URL is required (either provide a full Jira link or configure a Jira site URL)."
        )
    if not re.match(r"^https?://", raw, re.IGNORECASE):
        raw = f"https://{raw.lstrip('/')}"
    parsed = urlparse(raw)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise InvalidJiraUrlError("Jira base URL must start with http:// or https://.")
    if parsed.username or parsed.password:
        raise InvalidJiraUrlError("Do not embed credentials in Jira base URL.")
    _validate_jira_host(parsed.hostname or "")

    origin = f"{parsed.scheme.lower()}://{parsed.netloc}"
    return _derive_base_url(origin, parsed.path or "")


def _derive_base_url(origin: str, path_or_prefix: str) -> str:
    """Preserve Jira Server sub-paths (e.g. /jira) while stripping Cloud UI paths (/jira/software/...)."""
    clean = (path_or_prefix or "").rstrip("/")
    if not clean or clean == "/":
        return origin
    for cloud_seg in ("/jira/software", "/jira/core", "/jira/servicedesk", "/secure"):
        idx = clean.lower().find(cloud_seg)
        if idx != -1:
            sub = clean[:idx].rstrip("/")
            return f"{origin}{sub}"
    # Also strip trailing UI paths if caller passed prefix directly
    for ui_seg in ("/projects", "/browse", "/issues"):
        idx = clean.lower().find(ui_seg)
        if idx != -1:
            sub = clean[:idx].rstrip("/")
            return f"{origin}{sub}"
    return f"{origin}{clean}"
