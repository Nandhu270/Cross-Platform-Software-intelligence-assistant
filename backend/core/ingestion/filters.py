"""Path sanitization, ignored path exclusion, binary detection, and language mapping."""

import posixpath
from pathlib import PurePosixPath

DEFAULT_IGNORED_DIRECTORIES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        "dist",
        "build",
        "out",
        "target",
        ".next",
        ".nuxt",
        ".output",
        ".svelte-kit",
        ".gradle",
        ".idea",
        ".vscode",
        "coverage",
        "htmlcov",
        "bower_components",
        "vendor",
        "pods",
    }
)

DEFAULT_IGNORED_FILENAMES = frozenset(
    {
        ".DS_Store",
        "Thumbs.db",
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
    }
)

BINARY_EXTENSIONS = frozenset(
    {
        ".pyc",
        ".pyo",
        ".pyd",
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".o",
        ".a",
        ".lib",
        ".bin",
        ".class",
        ".jar",
        ".war",
        ".ear",
        ".zip",
        ".tar",
        ".gz",
        ".bz2",
        ".xz",
        ".7z",
        ".rar",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".ico",
        ".bmp",
        ".tiff",
        ".doc",
        ".docx",
        ".xls",
        ".xlsx",
        ".ppt",
        ".pptx",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".eot",
        ".mp3",
        ".mp4",
        ".wav",
        ".ogg",
        ".webm",
        ".mov",
        ".avi",
        ".sqlite",
        ".sqlite3",
        ".db",
        ".wasm",
    }
)

EXTENSION_LANGUAGE_MAP = {
    ".py": "python",
    ".pyi": "python",
    ".java": "java",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hxx": "cpp",
    ".h": "c_cpp_header",
    ".c": "c",
    ".go": "go",
    ".php": "php",
    ".cs": "csharp",
    ".rs": "rust",
    ".rb": "ruby",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".swift": "swift",
    ".scala": "scala",
    ".r": "r",
    ".sql": "sql",
    ".sh": "shell",
    ".bash": "shell",
    ".zsh": "shell",
    ".ps1": "powershell",
    ".html": "html",
    ".htm": "html",
    ".css": "css",
    ".scss": "scss",
    ".less": "less",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".xml": "xml",
    ".md": "markdown",
    ".mdx": "markdown",
    ".pdf": "pdf",
    ".rst": "restructuredtext",
    ".txt": "text",
    ".ini": "ini",
    ".cfg": "ini",
    ".env": "dotenv",
    ".graphql": "graphql",
    ".gql": "graphql",
    ".proto": "protobuf",
    ".tf": "terraform",
}

FILENAME_LANGUAGE_MAP = {
    "Dockerfile": "dockerfile",
    "Makefile": "makefile",
    "CMakeLists.txt": "cmake",
    "Jenkinsfile": "groovy",
    "Gemfile": "ruby",
    "Rakefile": "ruby",
    "Procfile": "procfile",
    "README": "text",
    "LICENSE": "text",
}


class UnsafeRepositoryPathError(ValueError):
    """Raised when a repository file path attempts traversal or is invalid."""


def sanitize_relative_path(raw_path: str) -> str:
    """Validate and normalize a repository-relative POSIX file path."""
    if not raw_path or "\x00" in raw_path:
        raise UnsafeRepositoryPathError("File path is empty or contains null bytes.")

    cleaned = raw_path.replace("\\", "/")
    if cleaned.startswith("/") or (len(cleaned) >= 2 and cleaned[1] == ":"):
        raise UnsafeRepositoryPathError(f"Absolute file path is forbidden: {raw_path}")

    parts = [part for part in cleaned.split("/") if part]
    if not parts or any(part in {".", ".."} for part in parts):
        raise UnsafeRepositoryPathError(f"Unsafe path traversal segment in: {raw_path}")

    normalized = posixpath.normpath("/".join(parts))
    if normalized.startswith("..") or normalized == ".":
        raise UnsafeRepositoryPathError(f"Unsafe normalized path: {raw_path}")
    return normalized


def is_ignored_path(
    file_path: str, extra_ignored_patterns: list[str] | None = None
) -> bool:
    """Return True if the path belongs to an ignored directory, bundle, or lockfile."""
    pure = PurePosixPath(file_path)
    parts_lower = [part.lower() for part in pure.parts]
    ignored_dirs = {d.lower() for d in DEFAULT_IGNORED_DIRECTORIES}
    if any(part in ignored_dirs for part in parts_lower[:-1]):
        return True

    filename = pure.name
    if filename in DEFAULT_IGNORED_FILENAMES:
        return True

    if filename.endswith(".min.js") or filename.endswith(".min.css") or filename.endswith(".map"):
        return True

    if extra_ignored_patterns:
        lower_path = file_path.lower()
        for pattern in extra_ignored_patterns:
            clean = pattern.strip().strip("/").lower()
            if not clean:
                continue
            if clean in parts_lower or lower_path.startswith(f"{clean}/") or lower_path == clean:
                return True

    return False


def has_binary_extension(file_path: str) -> bool:
    """Return True if the file extension indicates a known binary/archive/media file."""
    ext = PurePosixPath(file_path).suffix.lower()
    return ext in BINARY_EXTENSIONS


def is_supported_pdf_bytes(file_path: str, raw_bytes: bytes) -> bool:
    """Return True if path has .pdf extension and payload starts with PDF header signature."""
    ext = PurePosixPath(file_path).suffix.lower()
    if ext != ".pdf" or not raw_bytes:
        return False
    return b"%PDF-" in raw_bytes[:1024]


def is_binary_content(raw_bytes: bytes) -> bool:
    """Detect binary content by null-byte check and UTF-8 decodability."""
    if not raw_bytes:
        return False
    sample = raw_bytes[:8192]
    if b"\x00" in sample:
        return True
    try:
        raw_bytes.decode("utf-8")
        return False
    except UnicodeDecodeError:
        return True


def detect_language(file_path: str) -> str:
    """Detect canonical programming/document language from filename or extension."""
    pure = PurePosixPath(file_path)
    if pure.name in FILENAME_LANGUAGE_MAP:
        return FILENAME_LANGUAGE_MAP[pure.name]
    ext = pure.suffix.lower()
    return EXTENSION_LANGUAGE_MAP.get(ext, "unknown")
