"""Deterministic path, test classification, import resolution, and reference helpers."""

import posixpath
import re
from pathlib import PurePosixPath

EXPLICIT_FIX_RE = re.compile(
    r"\b(?:fix|fixes|fixed|close|closes|closed|resolve|resolves|resolved)\s+([A-Z][A-Z0-9]+-\d+|#\d+)\b",
    re.IGNORECASE,
)
ISSUE_KEY_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,15}-\d+)\b")
PR_REF_RE = re.compile(r"\bPR\s*#(\d+)|#(\d+)\b", re.IGNORECASE)

_TEST_FILE_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|spec)/|(?:^|/)(?:test_[^/]+|[^/]+_test\.[^/]+|[^/]+\.(?:test|spec)\.[^/]+)$",
    re.IGNORECASE,
)


def is_test_file_path(file_path: str) -> bool:
    """Return True if a file path follows common unit/integration test conventions."""
    return bool(_TEST_FILE_RE.search(file_path or ""))


def is_test_symbol(file_path: str, symbol_name: str, symbol_kind: str) -> bool:
    """Return True if a parsed symbol represents a test function, method, or test class."""
    name_lower = (symbol_name or "").lower()
    if name_lower.startswith("test_") or (name_lower.startswith("test") and symbol_kind == "class"):
        return True
    if is_test_file_path(file_path) and symbol_kind in {"function", "method", "class"}:
        return True
    return False


def list_directory_ancestors(file_path: str) -> list[str]:
    """Return ordered parent directory paths from shallowest to deepest for a POSIX file path."""
    parts = [p for p in PurePosixPath(file_path).parts[:-1] if p not in {"", "."}]
    ancestors: list[str] = []
    running = ""
    for part in parts:
        running = f"{running}/{part}" if running else part
        ancestors.append(running)
    return ancestors


def resolve_import_target_file(
    *,
    source_file_path: str,
    import_module: str,
    all_file_paths: set[str],
) -> str | None:
    """Deterministically resolve a repository-local import path to an indexed file path."""
    mod = (import_module or "").strip()
    if not mod:
        return None

    # Handle JS/TS/C/C++ path imports (relative or local header paths)
    source_dir = posixpath.dirname(source_file_path)
    candidates: list[str] = []

    if mod.startswith((".", "/")):
        joined = posixpath.normpath(posixpath.join(source_dir, mod)) if mod.startswith(".") else mod.lstrip("/")
        candidates.extend(
            [
                joined,
                f"{joined}.py",
                f"{joined}.js",
                f"{joined}.jsx",
                f"{joined}.ts",
                f"{joined}.tsx",
                f"{joined}/__init__.py",
                f"{joined}/index.js",
                f"{joined}/index.ts",
            ]
        )
    else:
        # Handle dotted module paths (Python / Java) and include filenames (C++)
        slashed = mod.replace(".", "/")
        candidates.extend(
            [
                mod,
                f"{slashed}.py",
                f"{slashed}/__init__.py",
                f"{slashed}.java",
                f"{slashed}.js",
                f"{slashed}.ts",
                f"src/{slashed}.py",
                f"src/{slashed}/__init__.py",
                f"src/{slashed}.java",
                f"backend/{slashed}.py",
                f"backend/{slashed}/__init__.py",
            ]
        )
        if source_dir:
            candidates.append(posixpath.normpath(posixpath.join(source_dir, mod)))

    for cand in candidates:
        if cand in all_file_paths and cand != source_file_path:
            return cand

    # Fallback suffix match only when unique across project files
    if "/" not in mod and "." in mod:
        suffix = f"/{mod.replace('.', '/')}.py"
        matches = [p for p in all_file_paths if p.endswith(suffix) and p != source_file_path]
        if len(matches) == 1:
            return matches[0]
    if mod.endswith((".h", ".hpp")):
        matches = [p for p in all_file_paths if p.endswith(f"/{mod}") or p == mod]
        if len(matches) == 1:
            return matches[0]

    return None
