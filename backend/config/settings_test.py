"""Isolated test settings module (never used for application runtime)."""

import os
import tempfile
from pathlib import Path

import dj_database_url

os.environ.setdefault(
    "DJANGO_SECRET_KEY", "test-only-ephemeral-django-secret-key-at-least-32-bytes"
)
os.environ.setdefault("DJANGO_DEBUG", "True")
os.environ.setdefault(
    "DATABASE_URL", "mysql://localhost:3306/universal_software_assistant_test"
)

from config.settings import *  # noqa: F401, F403, E402

# Use TEST_DATABASE_URL (MySQL) when configured; otherwise fall back to isolated
# in-memory SQLite strictly for local automated tests when MySQL credentials are unset.
_test_db_url = os.getenv("TEST_DATABASE_URL", "").strip()
if _test_db_url:
    DATABASES = {"default": dj_database_url.parse(_test_db_url)}
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": ":memory:",
        }
    }

MAILERS = {
    "default": {
        "BACKEND": "django.core.mail.backends.locmem.EmailBackend",
    }
}
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
LOCAL_STORAGE_ROOT = Path(tempfile.gettempdir()) / "universal_assistant_test_storage"
INGESTION_STORE_RAW_FILES = False
INGESTION_AUTO_INDEX_ON_SYNC = False
GITHUB_ON_DEMAND_LOOKUP_ENABLED = False
