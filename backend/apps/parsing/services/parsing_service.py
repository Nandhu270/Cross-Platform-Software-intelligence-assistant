"""Service layer bridging stored SourceFiles and the core universal parsing engine."""

from django.conf import settings
from rest_framework import status

from apps.ingestion.models import FileProcessingStatus, SourceFile
from apps.ingestion.services.ingestion_service import get_repository_for_user
from apps.operations.models import PipelineStage
from apps.operations.services.pipeline_tracker import track_pipeline_run
from apps.organizations.models import OrganizationRole
from apps.parsing.models import ParseStatus, ParsedDocument
from config.exceptions import ServiceError
from core.parsing.models import ParseErrorRecord, ParseResult, validate_parse_result
from core.parsing.pipeline import build_default_parser_registry, parse_source_content
from core.storage.base import StorageBackend, StorageError
from core.storage.factory import get_storage_backend


def _default_storage() -> StorageBackend:
    return get_storage_backend(
        backend_name=settings.STORAGE_BACKEND,
        local_root=settings.LOCAL_STORAGE_ROOT,
    )


def parse_repository_documents(
    *,
    user,
    repository_id,
    storage: StorageBackend | None = None,
) -> list[ParsedDocument]:
    """Parse all stored files in an authorized repository idempotently."""
    repository = get_repository_for_user(
        user=user,
        repository_id=repository_id,
        minimum_role=OrganizationRole.MEMBER,
    )
    storage_backend = storage or _default_storage()
    registry = build_default_parser_registry()
    max_parse_bytes = getattr(
        settings, "PARSING_MAX_FILE_SIZE_BYTES", settings.INGESTION_MAX_FILE_SIZE_BYTES
    )

    source_files = list(
        SourceFile.objects.filter(
            repository=repository,
            processing_status=FileProcessingStatus.STORED,
        ).order_by("file_path")
    )

    parsed_docs: list[ParsedDocument] = []
    with track_pipeline_run(
        project=repository.project,
        repository=repository,
        user=user,
        stage=PipelineStage.PARSING,
    ) as tracker:
        for sf in source_files:
            existing = ParsedDocument.objects.filter(source_file=sf).first()
            if (
                existing is not None
                and existing.content_hash
                and existing.content_hash == sf.content_hash
                and existing.source_commit_sha == sf.source_commit_sha
                and existing.status in {ParseStatus.PARSED, ParseStatus.PARTIAL, ParseStatus.FALLBACK, ParseStatus.EMPTY}
            ):
                parsed_docs.append(existing)
                tracker.items_skipped += 1
                continue

            base_meta = {
                "repository_id": str(repository.id),
                "project_id": str(repository.project_id),
                "organization_id": str(repository.project.organization_id),
                "source_commit_sha": sf.source_commit_sha,
                "content_hash": sf.content_hash,
            }

            try:
                raw_bytes = storage_backend.read(sf.storage_key)
                parse_result = parse_source_content(
                    document_id=str(sf.id),
                    file_path=sf.file_path,
                    raw_bytes=raw_bytes,
                    max_file_size_bytes=max_parse_bytes,
                    source_metadata=base_meta,
                    registry=registry,
                )
            except StorageError as exc:
                parse_result = validate_parse_result(
                    ParseResult(
                        document_id=str(sf.id),
                        file_path=sf.file_path,
                        language=sf.detected_language or "unknown",
                        document_type="unknown",
                        symbols=[],
                        imports=[],
                        source_metadata=base_meta,
                        parser_name="storage_reader",
                        parser_version="1.0.0",
                        status=ParseStatus.FAILED,
                        errors=[
                            ParseErrorRecord(
                                message=f"Unable to read stored source file: {exc}",
                                severity="error",
                            )
                        ],
                    )
                )

            payload = parse_result.to_dict()
            doc, _ = ParsedDocument.objects.update_or_create(
                source_file=sf,
                defaults={
                    "repository": repository,
                    "file_path": parse_result.file_path,
                    "language": parse_result.language,
                    "document_type": parse_result.document_type,
                    "parser_name": parse_result.parser_name,
                    "parser_version": parse_result.parser_version,
                    "status": parse_result.status,
                    "symbols_count": len(parse_result.symbols),
                    "imports_count": len(parse_result.imports),
                    "errors_count": len(parse_result.errors),
                    "source_commit_sha": sf.source_commit_sha,
                    "content_hash": sf.content_hash,
                    "parsed_payload": payload,
                },
            )
            parsed_docs.append(doc)
            if parse_result.status == ParseStatus.FAILED:
                tracker.items_failed += 1
            else:
                tracker.items_processed += 1

    return parsed_docs


def list_repository_parsed_documents(
    *,
    user,
    repository_id,
    status_filter: str | None = None,
    language_filter: str | None = None,
):
    """List parsed document records for an authorized repository."""
    repository = get_repository_for_user(
        user=user,
        repository_id=repository_id,
        minimum_role=OrganizationRole.VIEWER,
    )
    qs = ParsedDocument.objects.filter(repository=repository)
    if status_filter:
        qs = qs.filter(status=status_filter.strip())
    if language_filter:
        qs = qs.filter(language=language_filter.strip().lower())
    return qs.order_by("file_path")


def get_parsed_document_detail(*, user, document_id) -> ParsedDocument:
    """Retrieve full canonical parse result after verifying tenant permissions."""
    try:
        doc = ParsedDocument.objects.select_related(
            "repository", "repository__project", "source_file"
        ).get(pk=document_id)
    except ParsedDocument.DoesNotExist as exc:
        raise ServiceError(
            message="Parsed document not found.",
            code="parsed_document_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        ) from exc

    get_repository_for_user(
        user=user,
        repository_id=doc.repository_id,
        minimum_role=OrganizationRole.VIEWER,
    )
    return doc
