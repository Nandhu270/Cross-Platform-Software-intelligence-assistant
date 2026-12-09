"""Environment loading and startup validation helpers for Django."""

import os
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv


def load_project_env(base_dir: Path) -> Path | None:
    """Load environment variables from backend/.env if present."""
    env_path = base_dir / ".env"
    if env_path.exists():
        load_dotenv(dotenv_path=env_path, override=False)
        return env_path
    return None


def parse_bool(value: str | None, default: bool = False) -> bool:
    """Parse common boolean environment variable values."""
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def parse_int(name: str, default: int) -> int:
    """Parse an integer environment variable or raise ImproperlyConfigured."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ImproperlyConfigured(f"Environment variable '{name}' must be an integer.") from exc
    if value <= 0:
        raise ImproperlyConfigured(f"Environment variable '{name}' must be positive.")
    return value


def parse_float(
    name: str,
    default: float,
    *,
    min_value: float | None = None,
    max_value: float | None = None,
) -> float:
    """Parse a float environment variable with optional bounds validation."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ImproperlyConfigured(f"Environment variable '{name}' must be a number.") from exc
    if min_value is not None and value < min_value:
        raise ImproperlyConfigured(f"Environment variable '{name}' must be >= {min_value}.")
    if max_value is not None and value > max_value:
        raise ImproperlyConfigured(f"Environment variable '{name}' must be <= {max_value}.")
    return value


def parse_csv(value: str | None) -> list[str]:
    """Split a comma-separated environment variable into stripped items."""
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def get_required_env(name: str) -> str:
    """Return a non-empty environment variable or raise ImproperlyConfigured."""
    value = os.getenv(name, "").strip()
    if not value:
        raise ImproperlyConfigured(f"Required environment variable '{name}' is not set.")
    return value


def get_database_config() -> dict:
    """Build and validate the MySQL database configuration from DATABASE_URL."""
    database_url = get_required_env("DATABASE_URL")
    config = dj_database_url.parse(database_url, conn_max_age=600)
    engine = config.get("ENGINE", "")
    if engine != "django.db.backends.mysql":
        raise ImproperlyConfigured(
            "DATABASE_URL must target MySQL (mysql://)."
        )
    options = config.setdefault("OPTIONS", {})
    options.setdefault("charset", "utf8mb4")
    options.setdefault("init_command", "SET sql_mode='STRICT_TRANS_TABLES'")
    return config
