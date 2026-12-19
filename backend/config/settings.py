"""Django settings for Universal Context-Aware Software Intelligence Assistant."""

import os
from datetime import timedelta
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from config.env import (
    get_database_config,
    get_required_env,
    load_project_env,
    parse_bool,
    parse_csv,
    parse_float,
    parse_int,
)

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

# Load local .env if present (never overrides explicit environment variables)
load_project_env(BASE_DIR)

SECRET_KEY = get_required_env("DJANGO_SECRET_KEY")

DEBUG = parse_bool(os.getenv("DJANGO_DEBUG"), default=False)

ALLOWED_HOSTS = parse_csv(os.getenv("DJANGO_ALLOWED_HOSTS"))
if not DEBUG and not ALLOWED_HOSTS:
    raise ImproperlyConfigured(
        "DJANGO_ALLOWED_HOSTS must be set when DJANGO_DEBUG is False."
    )
if DEBUG and not ALLOWED_HOSTS:
    ALLOWED_HOSTS = ["localhost", "127.0.0.1"]


# Application definition

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "rest_framework_simplejwt",
    "rest_framework_simplejwt.token_blacklist",
    "corsheaders",
    "apps.accounts",
    "apps.organizations",
    "apps.projects",
    "apps.ingestion",
    "apps.parsing",
    "apps.knowledge_base",
    "apps.knowledge_graph",
    "apps.assistant",
    "apps.operations",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "apps.operations.middleware.RequestObservabilityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"


# Database — MySQL configured exclusively through DATABASE_URL
DATABASES = {
    "default": get_database_config(),
}

# Custom email-first user model
AUTH_USER_MODEL = "accounts.User"


# Password validation
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 8},
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]


# Internationalization
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True


# Static files
STATIC_URL = "static/"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# CORS & CSRF (with HttpOnly refresh cookie support)
CORS_ALLOWED_ORIGINS = parse_csv(os.getenv("CORS_ALLOWED_ORIGINS"))
CORS_ALLOW_CREDENTIALS = True
CSRF_TRUSTED_ORIGINS = parse_csv(os.getenv("CSRF_TRUSTED_ORIGINS")) or CORS_ALLOWED_ORIGINS


# Django REST Framework
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    "EXCEPTION_HANDLER": "config.exceptions.custom_exception_handler",
    "DEFAULT_THROTTLE_RATES": {
        "login": os.getenv("LOGIN_THROTTLE_RATE", "5/minute"),
        "password_reset": os.getenv("PASSWORD_RESET_THROTTLE_RATE", "5/minute"),
    },
}


# Simple JWT configuration
JWT_ACCESS_TOKEN_LIFETIME_MINUTES = parse_int("JWT_ACCESS_TOKEN_LIFETIME_MINUTES", 15)
JWT_REFRESH_TOKEN_LIFETIME_DAYS = parse_int("JWT_REFRESH_TOKEN_LIFETIME_DAYS", 7)

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=JWT_ACCESS_TOKEN_LIFETIME_MINUTES),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=JWT_REFRESH_TOKEN_LIFETIME_DAYS),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": True,
    "AUTH_HEADER_TYPES": ("Bearer",),
    "USER_ID_FIELD": "id",
    "USER_ID_CLAIM": "user_id",
}

JWT_REFRESH_COOKIE_NAME = os.getenv("JWT_REFRESH_COOKIE_NAME", "refresh_token")
JWT_REFRESH_COOKIE_SECURE = parse_bool(
    os.getenv("JWT_REFRESH_COOKIE_SECURE"), default=not DEBUG
)
JWT_REFRESH_COOKIE_SAMESITE = os.getenv("JWT_REFRESH_COOKIE_SAMESITE", "Lax")
JWT_REFRESH_COOKIE_PATH = "/api/auth/"


# Email & Password Reset
MAILERS = {
    "default": {
        "BACKEND": os.getenv(
            "EMAIL_BACKEND", "django.core.mail.backends.console.EmailBackend"
        )
    }
}
DEFAULT_FROM_EMAIL = os.getenv(
    "DEFAULT_FROM_EMAIL", "noreply@universal-assistant.local"
)
FRONTEND_BASE_URL = os.getenv("FRONTEND_BASE_URL", "http://localhost:5173").rstrip("/")
PASSWORD_RESET_TIMEOUT = parse_int("PASSWORD_RESET_TIMEOUT_SECONDS", 3600)


# Storage & Repository Ingestion (Phase 3 / Streamlined Zero-Disk Mode)
STORAGE_BACKEND = os.getenv("STORAGE_BACKEND", "local").strip().lower()
LOCAL_STORAGE_ROOT = Path(
    os.getenv("LOCAL_STORAGE_ROOT", str(BASE_DIR / "storage"))
).resolve()
INGESTION_STORE_RAW_FILES = parse_bool(
    os.getenv("INGESTION_STORE_RAW_FILES"), default=False
)
INGESTION_AUTO_INDEX_ON_SYNC = parse_bool(
    os.getenv("INGESTION_AUTO_INDEX_ON_SYNC"), default=True
)

INGESTION_MAX_FILE_SIZE_BYTES = parse_int(
    "INGESTION_MAX_FILE_SIZE_BYTES", 512 * 1024
)
INGESTION_MAX_FILES_PER_REPO = parse_int("INGESTION_MAX_FILES_PER_REPO", 1000)
INGESTION_MAX_TOTAL_BYTES = parse_int(
    "INGESTION_MAX_TOTAL_BYTES", 20 * 1024 * 1024
)
INGESTION_EXTRA_IGNORED_PATHS = parse_csv(os.getenv("INGESTION_EXTRA_IGNORED_PATHS"))
INGESTION_USE_TARBALL = parse_bool(
    os.getenv("INGESTION_USE_TARBALL"), default=True
)
INGESTION_TARBALL_MEMORY_LIMIT_BYTES = parse_int(
    "INGESTION_TARBALL_MEMORY_LIMIT_BYTES", 64 * 1024 * 1024
)
INGESTION_TARBALL_MAX_BYTES = parse_int(
    "INGESTION_TARBALL_MAX_BYTES", 512 * 1024 * 1024
)
INGESTION_GITHUB_SYNC_CONTEXT = parse_bool(
    os.getenv("INGESTION_GITHUB_SYNC_CONTEXT"), default=True
)
INGESTION_GITHUB_MAX_COMMITS = parse_int("INGESTION_GITHUB_MAX_COMMITS", 25)
INGESTION_GITHUB_MAX_PRS = parse_int("INGESTION_GITHUB_MAX_PRS", 25)
INGESTION_GITHUB_MAX_ISSUES = parse_int("INGESTION_GITHUB_MAX_ISSUES", 25)
INGESTION_GITHUB_MAX_BRANCHES = parse_int("INGESTION_GITHUB_MAX_BRANCHES", 30)
INGESTION_GITHUB_MAX_RELEASES = parse_int("INGESTION_GITHUB_MAX_RELEASES", 10)
INGESTION_GITHUB_DETAIL_COMMITS = parse_int("INGESTION_GITHUB_DETAIL_COMMITS", 12)
INGESTION_GITHUB_DETAIL_PRS = parse_int("INGESTION_GITHUB_DETAIL_PRS", 12)
INGESTION_GITHUB_DETAIL_ISSUES = parse_int("INGESTION_GITHUB_DETAIL_ISSUES", 12)
INGESTION_GITHUB_MAX_PATCH_CHARS = parse_int("INGESTION_GITHUB_MAX_PATCH_CHARS", 6000)
GITHUB_ON_DEMAND_LOOKUP_ENABLED = parse_bool(
    os.getenv("GITHUB_ON_DEMAND_LOOKUP_ENABLED"), default=True
)
GITHUB_ON_DEMAND_MAX_LOOKUPS = parse_int("GITHUB_ON_DEMAND_MAX_LOOKUPS", 4)

GITHUB_API_BASE_URL = os.getenv(
    "GITHUB_API_BASE_URL", "https://api.github.com"
).rstrip("/")
GITHUB_OAUTH_CLIENT_ID = os.getenv("GITHUB_OAUTH_CLIENT_ID", "").strip()
GITHUB_OAUTH_CLIENT_SECRET = os.getenv("GITHUB_OAUTH_CLIENT_SECRET", "").strip()
GITHUB_OAUTH_REDIRECT_URI = os.getenv("GITHUB_OAUTH_REDIRECT_URI", "").strip()
GITHUB_REQUEST_TIMEOUT_SECONDS = parse_int("GITHUB_REQUEST_TIMEOUT_SECONDS", 20)

# Jira Integration (optional for public Jira Cloud/DC instances; configure for private Jira)
JIRA_BASE_URL = os.getenv("JIRA_BASE_URL", "").strip().rstrip("/")
JIRA_USER_EMAIL = os.getenv("JIRA_USER_EMAIL", "").strip()
JIRA_API_TOKEN = os.getenv("JIRA_API_TOKEN", "").strip()
JIRA_AUTH_TYPE = os.getenv("JIRA_AUTH_TYPE", "auto").strip().lower() or "auto"
JIRA_MAX_ISSUES_PER_SYNC = parse_int("JIRA_MAX_ISSUES_PER_SYNC", 25)
JIRA_REQUEST_TIMEOUT_SECONDS = parse_int("JIRA_REQUEST_TIMEOUT_SECONDS", 20)
JIRA_ON_DEMAND_MAX_LOOKUPS = parse_int("JIRA_ON_DEMAND_MAX_LOOKUPS", 4)


# Qdrant & Embedding Provider Configuration
QDRANT_URL = os.getenv("QDRANT_URL", "").strip().rstrip("/")
QDRANT_API_KEY = os.getenv("QDRANT_API_KEY", "").strip()
QDRANT_COLLECTION_NAME = os.getenv("QDRANT_COLLECTION_NAME", "gridlink").strip()
QDRANT_DENSE_VECTOR_NAME = os.getenv("QDRANT_DENSE_VECTOR_NAME", "bge_m3_dense").strip()
QDRANT_SPARSE_VECTOR_NAME = os.getenv("QDRANT_SPARSE_VECTOR_NAME", "bge_m3_sparse").strip()
QDRANT_DENSE_DIM = parse_int("QDRANT_DENSE_DIM", 1024)
QDRANT_STORE_CONTENT = parse_bool(
    os.getenv("QDRANT_STORE_CONTENT"), default=False
)
QDRANT_UPSERT_BATCH_SIZE = parse_int("QDRANT_UPSERT_BATCH_SIZE", 256)
QDRANT_ON_DEMAND_MAX_CHUNKS = parse_int("QDRANT_ON_DEMAND_MAX_CHUNKS", 2000)
QDRANT_ON_DEMAND_TTL_DAYS = parse_int("QDRANT_ON_DEMAND_TTL_DAYS", 14)
QDRANT_ON_DEMAND_MYSQL_TTL_DAYS = parse_int("QDRANT_ON_DEMAND_MYSQL_TTL_DAYS", 30)

EMBEDDING_PROVIDER = os.getenv("EMBEDDING_PROVIDER", "cloudflare").strip().lower()
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "@cf/baai/bge-m3").strip()
EMBEDDING_API_KEY = os.getenv("EMBEDDING_API_KEY", "").strip()
CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
EMBEDDING_BATCH_SIZE = parse_int("EMBEDDING_BATCH_SIZE", 40)
EMBEDDING_MAX_BATCH_CHARS = parse_int("EMBEDDING_MAX_BATCH_CHARS", 40000)
EMBEDDING_CONCURRENCY = parse_int("EMBEDDING_CONCURRENCY", 4)
EMBEDDING_MAX_RETRIES = parse_int("EMBEDDING_MAX_RETRIES", 2)
EMBEDDING_TIMEOUT_SECONDS = parse_int("EMBEDDING_TIMEOUT_SECONDS", 30)

# Chunking Configuration (Phase 5)
CHUNKING_TARGET_TOKENS = parse_int("CHUNKING_TARGET_TOKENS", 350)
CHUNKING_MAX_TOKENS = parse_int("CHUNKING_MAX_TOKENS", 512)
CHUNKING_MIN_GROUP_TOKENS = parse_int("CHUNKING_MIN_GROUP_TOKENS", 80)
CHUNKING_OVERLAP_TOKENS = parse_int("CHUNKING_OVERLAP_TOKENS", 40)
CHUNKING_MAX_CHARS = parse_int("CHUNKING_MAX_CHARS", 8000)
CHUNKING_VERSION = os.getenv("CHUNKING_VERSION", "1.0.0").strip() or "1.0.0"

# Groq LLM & RAG Configuration (Phase 7) - never hardcode model IDs or keys
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_BASE_URL = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1").strip().rstrip("/")
GROQ_MODEL = os.getenv("GROQ_MODEL", "").strip()
GROQ_TEMPERATURE = parse_float("GROQ_TEMPERATURE", 0.2, min_value=0.0, max_value=2.0)
GROQ_MAX_TOKENS = parse_int("GROQ_MAX_TOKENS", 2048)
GROQ_TPM_LIMIT = parse_int("GROQ_TPM_LIMIT", 8000)
GROQ_REASONING_EFFORT = os.getenv("GROQ_REASONING_EFFORT", "low").strip().lower()
GROQ_TIMEOUT_SECONDS = parse_int("GROQ_TIMEOUT_SECONDS", 30)

RAG_TOP_K = parse_int("RAG_TOP_K", 8)
RAG_MIN_SCORE = parse_float("RAG_MIN_SCORE", 0.0, min_value=0.0, max_value=1.0)
RAG_HISTORY_MESSAGES = parse_int("RAG_HISTORY_MESSAGES", 6)
RAG_MAX_CONTEXT_CHARS = parse_int("RAG_MAX_CONTEXT_CHARS", 11000)
RAG_MAX_PROMPT_TOKENS = parse_int("RAG_MAX_PROMPT_TOKENS", 4500)

# Security & Operational Hardening (Phase 10)
DATA_UPLOAD_MAX_MEMORY_SIZE = parse_int("DATA_UPLOAD_MAX_MEMORY_SIZE", 10 * 1024 * 1024)
FILE_UPLOAD_MAX_MEMORY_SIZE = parse_int("FILE_UPLOAD_MAX_MEMORY_SIZE", 10 * 1024 * 1024)
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = JWT_REFRESH_COOKIE_SAMESITE
if not DEBUG:
    CSRF_COOKIE_SECURE = True
    SESSION_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = parse_int("SECURE_HSTS_SECONDS", 31536000)
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_SSL_REDIRECT = parse_bool(os.getenv("DJANGO_SECURE_SSL_REDIRECT"), default=False)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "structured": {
            "format": "%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "structured",
        },
    },
    "loggers": {
        "apps.operations": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "security.audit": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "django.request": {"handlers": ["console"], "level": "WARNING", "propagate": False},
    },
}
