"""Repository connection, synchronization, and safe storage services."""

import hashlib
from pathlib import PurePosixPath
from typing import Callable

from django.conf import settings
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import status

from apps.ingestion.models import (
    ConnectionStatus,
    FileProcessingStatus,
    Repository,
    RepositoryProvider,
    SourceFile,
)
from apps.ingestion.services.github_auth_service import get_user_github_token
from apps.organizations.models import OrganizationRole
from apps.organizations.permissions import resolve_organization_membership
from apps.projects.services.project_service import get_project_for_user
from config.exceptions import ServiceError
from core.ingestion.filters import (
    UnsafeRepositoryPathError,
    detect_language,
    has_binary_extension,
    is_binary_content,
    is_ignored_path,
    sanitize_relative_path,
)
from core.ingestion.github_client import (
    GitHubClient,
    GitHubClientError,
    GitHubEmptyRepositoryError,
    GitHubNotFoundError,
    GitHubRateLimitError,
    GitHubUnauthorizedError,
)
from core.ingestion.github_url import (
    InvalidRepositoryUrlError,
    parse_github_repository_url,
)
from core.storage.base import StorageBackend, StorageError
from core.storage.factory import get_storage_backend


def _default_storage() -> StorageBackend:
    return get_storage_backend(
        backend_name=settings.STORAGE_BACKEND,
        local_root=settings.LOCAL_STORAGE_ROOT,
    )


def _default_github_client(access_token: str | None) -> GitHubClient:
    return GitHubClient(
        access_token=access_token,
        base_url=settings.GITHUB_API_BASE_URL,
        timeout_seconds=settings.GITHUB_REQUEST_TIMEOUT_SECONDS,
    )


def _annotate_repository_counts(queryset):
    return queryset.annotate(
        total_files=Count("source_files", distinct=True),
        stored_files=Count(
            "source_files",
            filter=Q(source_files__processing_status=FileProcessingStatus.STORED),
            distinct=True,
        ),
        skipped_files=Count(
            "source_files",
            filter=~Q(source_files__processing_status=FileProcessingStatus.STORED),
            distinct=True,
        ),
    )


def _map_github_error(exc: GitHubClientError) -> ServiceError:
    if isinstance(exc, GitHubNotFoundError):
        return ServiceError(
            message=str(exc),
            code="github_repository_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    if isinstance(exc, GitHubUnauthorizedError):
        return ServiceError(
            message=str(exc),
            code="github_unauthorized",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    if isinstance(exc, GitHubRateLimitError):
        return ServiceError(
            message=str(exc),
            code="github_rate_limited",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
    if isinstance(exc, GitHubEmptyRepositoryError):
        return ServiceError(
            message=str(exc),
            code="github_empty_repository",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    return ServiceError(
        message=str(exc),
        code="github_api_error",
        status_code=status.HTTP_502_BAD_GATEWAY,
    )


def list_project_repositories(*, user, project_id):
    """List repositories belonging to a project after checking tenant membership."""
    project = get_project_for_user(user=user, project_id=project_id)
    return list(
        _annotate_repository_counts(
            Repository.objects.select_related("project", "connected_by").filter(
                project=project
            )
        ).order_by("-updated_at")
    )


def get_repository_for_user(
    *, user, repository_id, minimum_role: str = OrganizationRole.VIEWER
) -> Repository:
    """Resolve repository and validate the user's membership and role in its organization."""
    try:
        repository = (
            _annotate_repository_counts(
                Repository.objects.select_related(
                    "project", "project__organization", "connected_by"
                )
            )
            .filter(
                pk=repository_id,
                project__is_archived=False,
                project__organization__is_archived=False,
            )
            .get()
        )
    except Repository.DoesNotExist as exc:
        raise ServiceError(
            message="Repository not found.",
            code="repository_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        ) from exc

    membership = resolve_organization_membership(
        user=user,
        organization_id=repository.project.organization_id,
        minimum_role=minimum_role,
    )
    repository.current_user_role = membership.role
    return repository


def connect_and_ingest_repository(
    *,
    user,
    project_id,
    repository_url: str,
    github_client_factory: Callable[[str | None], GitHubClient] | None = None,
    storage: StorageBackend | None = None,
) -> Repository:
    """Validate URL, connect repository to project, and ingest its initial snapshot."""
    project = get_project_for_user(user=user, project_id=project_id)
    resolve_organization_membership(
        user=user,
        organization_id=project.organization_id,
        minimum_role=OrganizationRole.MEMBER,
    )

    try:
        repo_ref = parse_github_repository_url(repository_url)
    except InvalidRepositoryUrlError as exc:
        raise ServiceError(
            message=str(exc),
            code="invalid_repository_url",
            status_code=status.HTTP_400_BAD_REQUEST,
            details={"repository_url": [str(exc)]},
        ) from exc

    existing_repo = Repository.objects.filter(
        project=project,
        provider=RepositoryProvider.GITHUB,
        repository_identifier__iexact=repo_ref.identifier,
    ).first()
    if existing_repo is not None:
        if existing_repo.connection_status == ConnectionStatus.FAILED:
            existing_repo.connected_by = user
            existing_repo.connection_status = ConnectionStatus.SYNCING
            existing_repo.last_error = ""
            existing_repo.save(
                update_fields=["connected_by", "connection_status", "last_error", "updated_at"]
            )
            return _sync_repository_snapshot(
                repository=existing_repo,
                acting_user=user,
                repo_ref=repo_ref,
                github_client_factory=github_client_factory,
                storage=storage,
            )
        raise ServiceError(
            message="This repository is already connected to the project.",
            code="repository_already_connected",
            status_code=status.HTTP_400_BAD_REQUEST,
            details={"repository_url": ["This repository is already connected to the project."]},
        )

    repository = Repository.objects.create(
        project=project,
        connected_by=user,
        provider=RepositoryProvider.GITHUB,
        repository_url=repo_ref.canonical_url,
        repository_identifier=repo_ref.identifier,
        connection_status=ConnectionStatus.SYNCING,
    )

    return _sync_repository_snapshot(
        repository=repository,
        acting_user=user,
        repo_ref=repo_ref,
        github_client_factory=github_client_factory,
        storage=storage,
    )


def sync_repository(
    *,
    user,
    repository_id,
    github_client_factory: Callable[[str | None], GitHubClient] | None = None,
    storage: StorageBackend | None = None,
) -> Repository:
    """Re-sync an existing connected repository using the acting user's credentials."""
    repository = get_repository_for_user(
        user=user,
        repository_id=repository_id,
        minimum_role=OrganizationRole.MEMBER,
    )
    repo_ref = parse_github_repository_url(repository.repository_url)
    repository.connection_status = ConnectionStatus.SYNCING
    repository.last_error = ""
    repository.save(update_fields=["connection_status", "last_error", "updated_at"])

    return _sync_repository_snapshot(
        repository=repository,
        acting_user=user,
        repo_ref=repo_ref,
        github_client_factory=github_client_factory,
        storage=storage,
    )


def _sync_repository_snapshot(
    *,
    repository: Repository,
    acting_user,
    repo_ref,
    github_client_factory: Callable[[str | None], GitHubClient] | None = None,
    storage: StorageBackend | None = None,
) -> Repository:
    user_token = get_user_github_token(acting_user)
    client = (github_client_factory or _default_github_client)(user_token)
    storage_backend = storage or _default_storage()

    max_file_size = settings.INGESTION_MAX_FILE_SIZE_BYTES
    max_files = settings.INGESTION_MAX_FILES_PER_REPO
    max_total_bytes = settings.INGESTION_MAX_TOTAL_BYTES
    extra_ignored = getattr(settings, "INGESTION_EXTRA_IGNORED_PATHS", [])

    try:
        meta = client.get_repository(repo_ref.owner, repo_ref.repo)
        if meta.is_private and not user_token:
            raise GitHubUnauthorizedError(
                "Private repository requires an authorized GitHub connection."
            )

        commit_sha = client.get_branch_commit_sha(
            repo_ref.owner, repo_ref.repo, meta.default_branch
        )
        tree_entries = client.get_tree_entries(
            repo_ref.owner,
            repo_ref.repo,
            commit_sha,
            max_entries=max_files * 3,
        )
        if not tree_entries:
            raise GitHubEmptyRepositoryError("Repository contains no files.")

        existing_files = {
            sf.file_path: sf
            for sf in SourceFile.objects.filter(repository=repository)
        }
        seen_paths: set[str] = set()
        ignored_count = 0
        processed_count = 0
        total_stored_bytes = 0

        for entry in tree_entries:
            try:
                safe_path = sanitize_relative_path(entry.path)
            except UnsafeRepositoryPathError:
                ignored_count += 1
                continue

            if is_ignored_path(safe_path, extra_ignored_patterns=extra_ignored):
                ignored_count += 1
                continue

            if processed_count >= max_files:
                break
            processed_count += 1
            seen_paths.add(safe_path)

            pure = PurePosixPath(safe_path)
            file_name = pure.name
            extension = pure.suffix.lower()[:32]
            language = detect_language(safe_path)

            if entry.size > max_file_size:
                _upsert_skipped_file(
                    repository=repository,
                    existing=existing_files.get(safe_path),
                    storage_backend=storage_backend,
                    file_path=safe_path,
                    file_name=file_name,
                    extension=extension,
                    language=language,
                    file_size=entry.size,
                    commit_sha=commit_sha,
                    status_value=FileProcessingStatus.SKIPPED_LARGE,
                    skip_reason=f"File size ({entry.size} bytes) exceeds limit ({max_file_size} bytes).",
                )
                continue

            if has_binary_extension(safe_path):
                _upsert_skipped_file(
                    repository=repository,
                    existing=existing_files.get(safe_path),
                    storage_backend=storage_backend,
                    file_path=safe_path,
                    file_name=file_name,
                    extension=extension,
                    language="binary",
                    file_size=entry.size,
                    commit_sha=commit_sha,
                    status_value=FileProcessingStatus.SKIPPED_BINARY,
                    skip_reason="Binary file extension excluded from text ingestion.",
                )
                continue

            raw_bytes = client.get_blob_bytes(repo_ref.owner, repo_ref.repo, entry.sha)
            actual_size = len(raw_bytes)

            if actual_size > max_file_size or (
                total_stored_bytes + actual_size > max_total_bytes
            ):
                _upsert_skipped_file(
                    repository=repository,
                    existing=existing_files.get(safe_path),
                    storage_backend=storage_backend,
                    file_path=safe_path,
                    file_name=file_name,
                    extension=extension,
                    language=language,
                    file_size=actual_size,
                    commit_sha=commit_sha,
                    status_value=FileProcessingStatus.SKIPPED_LARGE,
                    skip_reason="File or repository total size exceeds ingestion limit.",
                )
                continue

            if is_binary_content(raw_bytes):
                _upsert_skipped_file(
                    repository=repository,
                    existing=existing_files.get(safe_path),
                    storage_backend=storage_backend,
                    file_path=safe_path,
                    file_name=file_name,
                    extension=extension,
                    language="binary",
                    file_size=actual_size,
                    commit_sha=commit_sha,
                    status_value=FileProcessingStatus.SKIPPED_BINARY,
                    skip_reason="Binary content detected.",
                )
                continue

            content_hash = hashlib.sha256(raw_bytes).hexdigest()
            total_stored_bytes += actual_size
            existing = existing_files.get(safe_path)

            if (
                existing is not None
                and existing.processing_status == FileProcessingStatus.STORED
                and existing.content_hash == content_hash
                and existing.storage_key
                and storage_backend.exists(existing.storage_key)
            ):
                if existing.source_commit_sha != commit_sha:
                    existing.source_commit_sha = commit_sha
                    existing.save(update_fields=["source_commit_sha", "updated_at"])
                continue

            storage_key = f"repositories/{repository.id}/{safe_path}"
            saved_key = storage_backend.save(storage_key, raw_bytes)

            SourceFile.objects.update_or_create(
                repository=repository,
                file_path=safe_path,
                defaults={
                    "file_name": file_name[:255],
                    "extension": extension,
                    "detected_language": language,
                    "content_hash": content_hash,
                    "file_size": actual_size,
                    "storage_key": saved_key,
                    "source_commit_sha": commit_sha,
                    "processing_status": FileProcessingStatus.STORED,
                    "skip_reason": "",
                },
            )

        # Remove stale files no longer present in the latest commit
        stale_paths = set(existing_files.keys()) - seen_paths
        for stale_path in stale_paths:
            stale_obj = existing_files[stale_path]
            if stale_obj.storage_key:
                storage_backend.delete(stale_obj.storage_key)
            stale_obj.delete()

        repository.repository_url = meta.html_url
        repository.repository_identifier = meta.identifier
        repository.default_branch = meta.default_branch
        repository.latest_commit_sha = commit_sha
        repository.is_private = meta.is_private
        repository.connection_status = ConnectionStatus.SYNCED
        repository.ignored_files_count = ignored_count
        repository.last_error = ""
        repository.last_synced_at = timezone.now()
        repository.save()

    except GitHubClientError as exc:
        repository.connection_status = ConnectionStatus.FAILED
        repository.last_error = str(exc)
        repository.save(update_fields=["connection_status", "last_error", "updated_at"])
        raise _map_github_error(exc) from exc
    except Exception as exc:
        repository.connection_status = ConnectionStatus.FAILED
        repository.last_error = "Unexpected ingestion failure."
        repository.save(update_fields=["connection_status", "last_error", "updated_at"])
        raise ServiceError(
            message="Repository ingestion failed unexpectedly.",
            code="ingestion_failed",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from exc

    return get_repository_for_user(user=acting_user, repository_id=repository.id)


def _upsert_skipped_file(
    *,
    repository: Repository,
    existing: SourceFile | None,
    storage_backend: StorageBackend,
    file_path: str,
    file_name: str,
    extension: str,
    language: str,
    file_size: int,
    commit_sha: str,
    status_value: str,
    skip_reason: str,
) -> None:
    if existing is not None and existing.storage_key:
        storage_backend.delete(existing.storage_key)

    SourceFile.objects.update_or_create(
        repository=repository,
        file_path=file_path,
        defaults={
            "file_name": file_name[:255],
            "extension": extension,
            "detected_language": language,
            "content_hash": "",
            "file_size": file_size,
            "storage_key": "",
            "source_commit_sha": commit_sha,
            "processing_status": status_value,
            "skip_reason": skip_reason[:255],
        },
    )


def delete_repository(
    *, user, repository_id, storage: StorageBackend | None = None
) -> None:
    """Remove a repository and delete its stored file artifacts (Admin+ only)."""
    repository = get_repository_for_user(
        user=user,
        repository_id=repository_id,
        minimum_role=OrganizationRole.ADMIN,
    )
    storage_backend = storage or _default_storage()
    storage_backend.delete_prefix(f"repositories/{repository.id}")
    repository.delete()


def list_repository_files(
    *,
    user,
    repository_id,
    status_filter: str | None = None,
    language_filter: str | None = None,
    search: str | None = None,
):
    """List ingested SourceFile records for an authorized repository."""
    repository = get_repository_for_user(
        user=user,
        repository_id=repository_id,
        minimum_role=OrganizationRole.VIEWER,
    )
    qs = SourceFile.objects.filter(repository=repository)
    if status_filter:
        qs = qs.filter(processing_status=status_filter.strip())
    if language_filter:
        qs = qs.filter(detected_language=language_filter.strip().lower())
    if search:
        qs = qs.filter(file_path__icontains=search.strip())
    return qs.order_by("file_path")


def get_source_file_content(
    *,
    user,
    repository_id,
    file_id,
    storage: StorageBackend | None = None,
) -> tuple[SourceFile, str]:
    """Read stored text content for a SourceFile after verifying tenant permissions."""
    repository = get_repository_for_user(
        user=user,
        repository_id=repository_id,
        minimum_role=OrganizationRole.VIEWER,
    )
    try:
        source_file = SourceFile.objects.get(pk=file_id, repository=repository)
    except SourceFile.DoesNotExist as exc:
        raise ServiceError(
            message="Source file not found in this repository.",
            code="source_file_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        ) from exc

    if (
        source_file.processing_status != FileProcessingStatus.STORED
        or not source_file.storage_key
    ):
        raise ServiceError(
            message="File content is not stored because this file was skipped during ingestion.",
            code="source_file_not_stored",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    storage_backend = storage or _default_storage()
    try:
        raw_bytes = storage_backend.read(source_file.storage_key)
    except StorageError as exc:
        raise ServiceError(
            message="Stored file content could not be retrieved.",
            code="storage_read_error",
            status_code=status.HTTP_404_NOT_FOUND,
        ) from exc

    return source_file, raw_bytes.decode("utf-8", errors="replace")
