"""Application service orchestrating canonical document chunking for repositories."""

from django.conf import settings
from django.db import transaction

from apps.ingestion.services.ingestion_service import get_repository_for_user
from apps.knowledge_base.models import DocumentChunk
from apps.operations.models import PipelineStage
from apps.operations.services.pipeline_tracker import track_pipeline_run
from apps.organizations.models import OrganizationRole
from apps.parsing.models import ParseStatus, ParsedDocument
from apps.parsing.services.parsing_service import parse_repository_documents
from core.chunking.config import ChunkingConfig
from core.chunking.models import canonical_document_from_parse_result
from core.chunking.pipeline import build_default_chunking_router
from core.parsing.models import ParseErrorRecord, ParseResult, ParsedImport, ParsedSymbol
from core.storage.base import StorageBackend, StorageError
from core.storage.factory import get_storage_backend


def _default_storage() -> StorageBackend:
    return get_storage_backend(
        backend_name=settings.STORAGE_BACKEND,
        local_root=settings.LOCAL_STORAGE_ROOT,
    )


def _chunk_config_sig(config: ChunkingConfig) -> str:
    return (
        f"{config.chunk_version}:{config.target_tokens}:"
        f"{config.max_tokens}:{config.overlap_tokens}:{config.max_chars}"
    )


def get_chunking_config() -> ChunkingConfig:
    """Build ChunkingConfig from Django settings."""
    return ChunkingConfig(
        target_tokens=getattr(settings, "CHUNKING_TARGET_TOKENS", 350),
        max_tokens=getattr(settings, "CHUNKING_MAX_TOKENS", 512),
        min_group_tokens=getattr(settings, "CHUNKING_MIN_GROUP_TOKENS", 80),
        overlap_tokens=getattr(settings, "CHUNKING_OVERLAP_TOKENS", 40),
        max_chars=getattr(settings, "CHUNKING_MAX_CHARS", 8000),
        chunk_version=getattr(settings, "CHUNKING_VERSION", "1.0.0"),
    )


def _parse_result_from_payload(doc: ParsedDocument) -> ParseResult:
    payload = doc.parsed_payload or {}
    symbols = [ParsedSymbol(**sym) for sym in payload.get("symbols", [])]
    imports = [ParsedImport(**imp) for imp in payload.get("imports", [])]
    errors = [ParseErrorRecord(**err) for err in payload.get("errors", [])]
    return ParseResult(
        document_id=str(payload.get("document_id") or doc.source_file_id),
        file_path=str(payload.get("file_path") or doc.file_path),
        language=str(payload.get("language") or doc.language),
        document_type=str(payload.get("document_type") or doc.document_type),
        symbols=symbols,
        imports=imports,
        source_metadata=dict(payload.get("source_metadata") or {}),
        parser_name=str(payload.get("parser_name") or doc.parser_name),
        parser_version=str(payload.get("parser_version") or doc.parser_version),
        status=str(payload.get("status") or doc.status),
        errors=errors,
    )


def persist_canonical_chunks(
    *,
    repository,
    parsed_doc: ParsedDocument,
    canonical_chunks,
    config: ChunkingConfig,
) -> list[DocumentChunk]:
    """Persist validated CanonicalChunks for a ParsedDocument idempotently."""
    config_sig = _chunk_config_sig(config)
    doc_chunk_ids = [c.chunk_id for c in canonical_chunks]
    persisted_list: list[DocumentChunk] = []

    with transaction.atomic():
        DocumentChunk.objects.filter(parsed_document=parsed_doc).exclude(
            chunk_id__in=doc_chunk_ids
        ).delete()

        for c in canonical_chunks:
            loc = c.source_location
            enriched_meta = {
                **(c.metadata or {}),
                "doc_content_hash": parsed_doc.content_hash,
                "chunk_config_sig": config_sig,
            }
            persisted, _ = DocumentChunk.objects.update_or_create(
                project=repository.project,
                chunk_id=c.chunk_id,
                defaults={
                    "repository": repository,
                    "parsed_document": parsed_doc,
                    "parent_chunk_id": c.parent_chunk_id,
                    "document_type": c.document_type,
                    "language": str(c.metadata.get("language", parsed_doc.language)),
                    "file_path": str(loc["file_path"]),
                    "start_line": int(loc["start_line"]),
                    "end_line": int(loc["end_line"]),
                    "token_count": int(c.metadata.get("token_count", 0)),
                    "content": c.content,
                    "content_hash": c.content_hash,
                    "chunk_version": c.chunk_version,
                    "metadata": enriched_meta,
                    "source_location": loc,
                },
            )
            persisted_list.append(persisted)

    return persisted_list


def chunk_repository_documents(
    *,
    user,
    repository_id,
    storage: StorageBackend | None = None,
    config: ChunkingConfig | None = None,
) -> list[DocumentChunk]:
    """Generate and persist canonical chunks for all parsed files in a repository."""
    repository = get_repository_for_user(
        user=user,
        repository_id=repository_id,
        minimum_role=OrganizationRole.MEMBER,
    )
    storage_backend = storage or _default_storage()
    active_config = config or get_chunking_config()
    router = build_default_chunking_router(config=active_config)

    parsed_docs = parse_repository_documents(
        user=user,
        repository_id=repository_id,
        storage=storage_backend,
    )

    all_persisted_chunks: list[DocumentChunk] = []
    active_chunk_ids: set[str] = set()
    config_sig = _chunk_config_sig(active_config)

    with track_pipeline_run(
        project=repository.project,
        repository=repository,
        user=user,
        stage=PipelineStage.CHUNKING,
    ) as tracker:
        for doc in parsed_docs:
            if doc.status in {ParseStatus.EMPTY, ParseStatus.SKIPPED_LARGE}:
                DocumentChunk.objects.filter(parsed_document=doc).delete()
                continue

            sf = doc.source_file
            existing_doc_chunks = list(DocumentChunk.objects.filter(parsed_document=doc))
            if (
                existing_doc_chunks
                and doc.content_hash
                and all(
                    (c.metadata or {}).get("chunk_config_sig") == config_sig
                    and (c.metadata or {}).get("doc_content_hash") == doc.content_hash
                    for c in existing_doc_chunks
                )
            ):
                active_chunk_ids.update(c.chunk_id for c in existing_doc_chunks)
                all_persisted_chunks.extend(existing_doc_chunks)
                tracker.items_skipped += len(existing_doc_chunks)
                continue

            if not sf.storage_key:
                # Re-use existing chunks, or split any legacy oversized chunks without needing disk blobs.
                if existing_doc_chunks:
                    if any(len(c.content) > active_config.max_chars for c in existing_doc_chunks):
                        from core.chunking.models import CanonicalChunk
                        from core.chunking.router import _enforce_max_chars
                        from core.chunking.tokenizer import TokenCounter

                        raw_canonical = [
                            CanonicalChunk(
                                chunk_id=c.chunk_id,
                                document_id=str(sf.id),
                                project_id=str(repository.project_id),
                                content=c.content,
                                document_type=c.document_type,
                                metadata=dict(c.metadata or {}),
                                parent_chunk_id=c.parent_chunk_id,
                                source_location=dict(c.source_location or {}),
                                content_hash=c.content_hash,
                                chunk_version=c.chunk_version,
                            )
                            for c in existing_doc_chunks
                        ]
                        rebounded = _enforce_max_chars(
                            raw_canonical,
                            config=active_config,
                            token_counter=TokenCounter(),
                        )
                        active_chunk_ids.update(c.chunk_id for c in rebounded)
                        persisted = persist_canonical_chunks(
                            repository=repository,
                            parsed_doc=doc,
                            canonical_chunks=rebounded,
                            config=active_config,
                        )
                        all_persisted_chunks.extend(persisted)
                        tracker.items_processed += len(persisted)
                    else:
                        active_chunk_ids.update(c.chunk_id for c in existing_doc_chunks)
                        all_persisted_chunks.extend(existing_doc_chunks)
                        tracker.items_skipped += len(existing_doc_chunks)
                continue

            parse_result = _parse_result_from_payload(doc)
            if doc.language == "pdf":
                content = str(parse_result.source_metadata.get("extracted_text") or "")
            else:
                try:
                    content = storage_backend.read(sf.storage_key).decode(
                        "utf-8", errors="replace"
                    )
                except StorageError:
                    tracker.items_failed += 1
                    continue

            canonical_doc = canonical_document_from_parse_result(
                parse_result,
                project_id=str(repository.project_id),
                organization_id=str(repository.project.organization_id),
                repository_id=str(repository.id),
                content=content,
                source_commit_sha=sf.source_commit_sha,
            )
            chunks = router.chunk_document(canonical_doc, config=active_config)
            active_chunk_ids.update(c.chunk_id for c in chunks)
            persisted = persist_canonical_chunks(
                repository=repository,
                parsed_doc=doc,
                canonical_chunks=chunks,
                config=active_config,
            )
            all_persisted_chunks.extend(persisted)
            tracker.items_processed += len(persisted)

        # Remove stale chunks from removed repository files without deleting external source chunks (PRs, commits, issues).
        DocumentChunk.objects.filter(
            repository=repository,
            external_source__isnull=True,
        ).exclude(
            chunk_id__in=active_chunk_ids
        ).delete()

    return all_persisted_chunks


def list_repository_chunks(
    *,
    user,
    repository_id,
    file_path: str | None = None,
    language: str | None = None,
    document_type: str | None = None,
):
    """List persisted canonical chunks for an authorized repository."""
    repository = get_repository_for_user(
        user=user,
        repository_id=repository_id,
        minimum_role=OrganizationRole.VIEWER,
    )
    qs = DocumentChunk.objects.filter(repository=repository)
    if file_path:
        qs = qs.filter(file_path__icontains=file_path.strip())
    if language:
        qs = qs.filter(language=language.strip().lower())
    if document_type:
        qs = qs.filter(document_type=document_type.strip().lower())
    return qs.order_by("file_path", "start_line", "end_line")
