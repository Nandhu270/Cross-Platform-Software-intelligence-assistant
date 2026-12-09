# Environment Configuration Guide

All configuration is driven by environment variables. Never commit `.env` files or real credentials.

## Frontend (`frontend/.env`)

| Variable | Description | Example |
| --- | --- | --- |
| `VITE_APP_NAME` | Application display title | `Universal Context-Aware Software Intelligence Assistant` |
| `VITE_API_BASE_URL` | Base URL for backend API requests | `http://127.0.0.1:8000/api` |
| `VITE_APP_ENV` | Current frontend environment | `development` |

## Backend (`backend/.env`)

| Variable | Description | Required at Startup |
| --- | --- | --- |
| `DJANGO_SECRET_KEY` | Django cryptographic signing key | Yes |
| `DJANGO_DEBUG` | Enable debug mode (`True`/`False`) | No (defaults `False`) |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated allowed hostnames | Yes when `DJANGO_DEBUG=False` |
| `DATABASE_URL` | MySQL connection URI (`mysql://...`) | Yes |
| `CORS_ALLOWED_ORIGINS` | Comma-separated allowed frontend origins | No |
| `CSRF_TRUSTED_ORIGINS` | Comma-separated CSRF trusted origins | No (defaults to `CORS_ALLOWED_ORIGINS`) |
| `FRONTEND_BASE_URL` | Frontend base URL for password reset links | No (defaults `http://localhost:5173`) |
| `JWT_ACCESS_TOKEN_LIFETIME_MINUTES` | Access token TTL in minutes | No (defaults `15`) |
| `JWT_REFRESH_TOKEN_LIFETIME_DAYS` | Refresh token TTL in days | No (defaults `7`) |
| `JWT_REFRESH_COOKIE_NAME` | HttpOnly refresh cookie name | No (defaults `refresh_token`) |
| `JWT_REFRESH_COOKIE_SECURE` | Send refresh cookie over HTTPS only | No (defaults `not DJANGO_DEBUG`) |
| `JWT_REFRESH_COOKIE_SAMESITE` | Refresh cookie `SameSite` policy | No (defaults `Lax`) |
| `LOGIN_THROTTLE_RATE` | DRF throttle rate for login attempts | No (defaults `5/minute`) |
| `PASSWORD_RESET_THROTTLE_RATE` | DRF throttle rate for password reset requests | No (defaults `5/minute`) |
| `EMAIL_BACKEND` | Django email backend for password reset | No (defaults console backend) |
| `DEFAULT_FROM_EMAIL` | Sender address for transactional emails | No |
| `PASSWORD_RESET_TIMEOUT_SECONDS` | Password reset token lifetime in seconds | No (defaults `3600`) |
| `STORAGE_BACKEND` | Storage adapter (`local`; `s3` reserved for future phase) | No (defaults `local`) |
| `LOCAL_STORAGE_ROOT` | Local filesystem root for stored repository files | No (defaults `backend/storage`) |
| `INGESTION_MAX_FILE_SIZE_BYTES` | Maximum single file size to ingest in bytes | No (defaults `524288`) |
| `INGESTION_MAX_FILES_PER_REPO` | Maximum candidate files processed per repo sync | No (defaults `1000`) |
| `INGESTION_MAX_TOTAL_BYTES` | Maximum total bytes ingested per repo sync | No (defaults `20971520`) |
| `INGESTION_EXTRA_IGNORED_PATHS` | Comma-separated extra relative paths/folders to exclude | No |
| `GITHUB_API_BASE_URL` | GitHub REST API base URL | No (defaults `https://api.github.com`) |
| `GITHUB_OAUTH_CLIENT_ID` | GitHub OAuth app client ID (optional for private repos) | No |
| `GITHUB_OAUTH_CLIENT_SECRET` | GitHub OAuth app client secret | No |
| `GITHUB_OAUTH_REDIRECT_URI` | GitHub OAuth callback URL | No |
| `GITHUB_REQUEST_TIMEOUT_SECONDS` | Timeout for GitHub API requests | No (defaults `20`) |
| `GROQ_API_KEY` | Groq API secret key | Later phase |
| `GROQ_BASE_URL` | Groq API base URL | Later phase |
| `GROQ_MODEL` | Groq model identifier | Later phase |
| `GROQ_TEMPERATURE` | Sampling temperature | Later phase |
| `GROQ_MAX_TOKENS` | Max completion tokens | Later phase |
| `QDRANT_URL` | Qdrant server/cloud URL | Yes for vector/search |
| `QDRANT_API_KEY` | Qdrant API key | Yes for Qdrant Cloud |
| `QDRANT_COLLECTION_NAME` | Qdrant collection name (`gridlink`) | Yes (`gridlink`) |
| `EMBEDDING_PROVIDER` | Configured embedding backend (`cloudflare`) | Yes |
| `EMBEDDING_MODEL` | Embedding model identifier (`@cf/baai/bge-m3`) | Yes |
| `EMBEDDING_API_KEY` | Cloudflare Workers AI API token | Yes |
| `CLOUDFLARE_ACCOUNT_ID` | Cloudflare account identifier | Yes |
| `CHUNKING_TARGET_TOKENS` | Target token budget per chunk | No (defaults `350`) |
| `CHUNKING_MAX_TOKENS` | Maximum token budget per chunk | No (defaults `512`) |
| `CHUNKING_MIN_GROUP_TOKENS` | Threshold below which small declarations group | No (defaults `80`) |
| `CHUNKING_OVERLAP_TOKENS` | Line-level token overlap when splitting oversized blocks | No (defaults `40`) |
| `CHUNKING_VERSION` | Chunking schema/logic version tag | No (defaults `1.0.0`) |
