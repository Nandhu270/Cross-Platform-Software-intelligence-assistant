"""Framework-independent call-site and cross-source relationship extraction primitives."""

from core.graph.call_extractor import CallSite, extract_call_sites
from core.graph.helpers import (
    EXPLICIT_FIX_RE,
    ISSUE_KEY_RE,
    PR_REF_RE,
    is_test_file_path,
    is_test_symbol,
    list_directory_ancestors,
    resolve_import_target_file,
)

__all__ = [
    "CallSite",
    "EXPLICIT_FIX_RE",
    "ISSUE_KEY_RE",
    "PR_REF_RE",
    "extract_call_sites",
    "is_test_file_path",
    "is_test_symbol",
    "list_directory_ancestors",
    "resolve_import_target_file",
]
