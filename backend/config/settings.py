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
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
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


# Storage & Repository Ingestion (Phase 3)
STORAGE_BACKEND = os.getenv("STORAGE_BACKEND", "local").strip().lower()
LOCAL_STORAGE_ROOT = Path(
    os.getenv("LOCAL_STORAGE_ROOT", str(BASE_DIR / "storage"))
).resolve()

INGESTION_MAX_FILE_SIZE_BYTES = parse_int(
    "INGESTION_MAX_FILE_SIZE_BYTES", 512 * 1024
)
INGESTION_MAX_FILES_PER_REPO = parse_int("INGESTION_MAX_FILES_PER_REPO", 1000)
INGESTION_MAX_TOTAL_BYTES = parse_int(
    "INGESTION_MAX_TOTAL_BYTES", 20 * 1024 * 1024
)
INGESTION_EXTRA_IGNORED_PATHS = parse_csv(os.getenv("INGESTION_EXTRA_IGNORED_PATHS"))

GITHUB_API_BASE_URL = os.getenv(
    "GITHUB_API_BASE_URL", "https://api.github.com"
).rstrip("/")
GITHUB_OAUTH_CLIENT_ID = os.getenv("GITHUB_OAUTH_CLIENT_ID", "").strip()
GITHUB_OAUTH_CLIENT_SECRET = os.getenv("GITHUB_OAUTH_CLIENT_SECRET", "").strip()
GITHUB_OAUTH_REDIRECT_URI = os.getenv("GITHUB_OAUTH_REDIRECT_URI", "").strip()
GITHUB_REQUEST_TIMEOUT_SECONDS = parse_int("GITHUB_REQUEST_TIMEOUT_SECONDS", 20)


# Qdrant & Embedding Provider Configuration
QDRANT_URL = os.getenv("QDRANT_URL", "").strip().rstrip("/")
QDRANT_API_KEY = os.getenv("QDRANT_API_KEY", "").strip()
QDRANT_COLLECTION_NAME = os.getenv("QDRANT_COLLECTION_NAME", "gridlink").strip()
QDRANT_DENSE_VECTOR_NAME = os.getenv("QDRANT_DENSE_VECTOR_NAME", "bge_m3_dense").strip()
QDRANT_SPARSE_VECTOR_NAME = os.getenv("QDRANT_SPARSE_VECTOR_NAME", "bge_m3_sparse").strip()
QDRANT_DENSE_DIM = parse_int("QDRANT_DENSE_DIM", 1024)

EMBEDDING_PROVIDER = os.getenv("EMBEDDING_PROVIDER", "cloudflare").strip().lower()
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "@cf/baai/bge-m3").strip()
EMBEDDING_API_KEY = os.getenv("EMBEDDING_API_KEY", "").strip()
CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
EMBEDDING_BATCH_SIZE = parse_int("EMBEDDING_BATCH_SIZE", 32)
EMBEDDING_TIMEOUT_SECONDS = parse_int("EMBEDDING_TIMEOUT_SECONDS", 30)
