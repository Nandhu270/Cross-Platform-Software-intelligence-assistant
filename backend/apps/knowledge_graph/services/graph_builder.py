"""Idempotent knowledge graph builder linking repos, code, docs, OpenAPI, Jira, PRs, and commits."""

import re
from pathlib import PurePosixPath

from django.conf import settings
from django.db import transaction

from apps.ingestion.models import FileProcessingStatus, Repository, SourceFile
from apps.knowledge_base.models import DocumentChunk, ExternalSourceDocument
from apps.knowledge_graph.models import (
    EntityType,
    GraphEntity,
    GraphRelationship,
    RelationType,
    compute_canonical_key_hash,
)
from apps.operations.models import AuditOutcome, PipelineStage
from apps.operations.services.audit_service import record_audit_event
from apps.operations.services.pipeline_tracker import track_pipeline_run
from apps.organizations.models import OrganizationRole
from apps.organizations.permissions import resolve_organization_membership
from apps.parsing.models import ParsedDocument
from apps.projects.services.project_service import get_project_for_user
from core.graph.call_extractor import extract_call_sites
from core.graph.helpers import (
    EXPLICIT_FIX_RE,
    ISSUE_KEY_RE,
    PR_REF_RE,
    is_test_file_path,
    is_test_symbol,
    list_directory_ancestors,
    resolve_import_target_file,
)
from core.storage.base import StorageBackend, StorageError
from core.storage.factory import get_storage_backend


def _default_storage() -> StorageBackend:
    return get_storage_backend(
        backend_name=settings.STORAGE_BACKEND,
        local_root=settings.LOCAL_STORAGE_ROOT,
    )


def _merge_unique(existing: list[str], additions: list[str]) -> list[str]:
    merged = list(existing or [])
    seen = set(merged)
    for item in additions:
        if item and item not in seen:
            seen.add(item)
            merged.append(item)
    return merged


def _chunks_overlapping(chunks: list[DocumentChunk], start_line: int, end_line: int) -> list[str]:
    matched = [
        c.chunk_id
        for c in chunks
        if c.start_line <= end_line and c.end_line >= start_line
    ]
    return matched or [c.chunk_id for c in chunks[:2]]


class _GraphAccumulator:
    """In-memory project entity & edge deduplicator before atomic database sync."""

    def __init__(self, *, project) -> None:
        self.project = project
        self.organization = project.organization
        self.entities_by_key: dict[tuple[str, str], GraphEntity] = {}
        self.active_entity_ids: set = set()
        self.pending_edges: dict[tuple, dict] = {}

    def upsert_entity(
        self,
        *,
        entity_type: str,
        canonical_key: str,
        name: str,
        qualified_name: str = "",
        repository=None,
        parsed_document=None,
        external_source=None,
        source_file_id: str = "",
        chunk_ids: list[str] | None = None,
        metadata: dict | None = None,
    ) -> GraphEntity:
        cache_key = (entity_type, canonical_key)
        clean_chunks = _merge_unique([], chunk_ids or [])
        meta = dict(metadata or {})

        cached = self.entities_by_key.get(cache_key)
        if cached is not None:
            updated_chunks = _merge_unique(cached.chunk_ids, clean_chunks)
            merged_meta = {**(cached.metadata or {}), **meta}
            changed = updated_chunks != cached.chunk_ids or merged_meta != cached.metadata
            if repository and not cached.repository_id:
                cached.repository = repository
                changed = True
            if parsed_document and not cached.parsed_document_id:
                cached.parsed_document = parsed_document
                changed = True
            if external_source and not cached.external_source_id:
                cached.external_source = external_source
                changed = True
            if source_file_id and not cached.source_file_id:
                cached.source_file_id = source_file_id
                changed = True
            if changed:
                cached.chunk_ids = updated_chunks
                cached.metadata = merged_meta
                cached.save()
            return cached

        key_hash = compute_canonical_key_hash(canonical_key)
        obj, _ = GraphEntity.objects.update_or_create(
            project=self.project,
            entity_type=entity_type,
            canonical_key_hash=key_hash,
            defaults={
                "organization": self.organization,
                "canonical_key": canonical_key[:500],
                "name": name[:255],
                "qualified_name": (qualified_name or name)[:500],
                "repository": repository,
                "parsed_document": parsed_document,
                "external_source": external_source,
                "source_file_id": source_file_id,
                "chunk_ids": clean_chunks,
                "metadata": meta,
            },
        )
        self.entities_by_key[cache_key] = obj
        self.active_entity_ids.add(obj.id)
        return obj

    def record_edge(
        self,
        *,
        source: GraphEntity,
        target: GraphEntity,
        relation_type: str,
        is_inferred: bool = False,
        confidence: float = 1.0,
        inference_source: str = "deterministic_extractor",
        evidence_item: dict | None = None,
        chunk_ids: list[str] | None = None,
    ) -> None:
        if source.id == target.id and relation_type in {
            RelationType.CONTAINS,
            RelationType.IMPORTS,
        }:
            return

        edge_key = (source.id, relation_type, target.id)
        existing = self.pending_edges.get(edge_key)
        ev_list = [evidence_item] if evidence_item else []
        clean_chunks = _merge_unique([], chunk_ids or [])

        if existing is None:
            self.pending_edges[edge_key] = {
                "source": source,
                "target": target,
                "relation_type": relation_type,
                "is_inferred": is_inferred,
                "confidence": float(confidence),
                "inference_source": inference_source,
                "evidence": ev_list,
                "chunk_ids": clean_chunks,
            }
            return

        # Deterministic evidence overrides heuristic inference for the same directed edge.
        if existing["is_inferred"] and not is_inferred:
            existing["is_inferred"] = False
            existing["confidence"] = float(confidence)
            existing["inference_source"] = inference_source
        elif existing["is_inferred"] == is_inferred and confidence > existing["confidence"]:
            existing["confidence"] = float(confidence)
            existing["inference_source"] = inference_source

        if evidence_item and evidence_item not in existing["evidence"]:
            existing["evidence"].append(evidence_item)
        existing["chunk_ids"] = _merge_unique(existing["chunk_ids"], clean_chunks)

    def flush(self) -> tuple[int, int]:
        # Remove obsolete entities & edges inside this project that no longer exist
        GraphEntity.objects.filter(project=self.project).exclude(
            id__in=self.active_entity_ids
        ).delete()

        active_edge_keys: set[tuple] = set()
        for edge_key, data in self.pending_edges.items():
            active_edge_keys.add(edge_key)
            GraphRelationship.objects.update_or_create(
                project=self.project,
                source_entity=data["source"],
                relation_type=data["relation_type"],
                target_entity=data["target"],
                defaults={
                    "organization": self.organization,
                    "is_inferred": data["is_inferred"],
                    "confidence": data["confidence"],
                    "inference_source": data["inference_source"][:120],
                    "evidence": data["evidence"][:10],
                    "chunk_ids": data["chunk_ids"],
                },
            )

        for existing_rel in GraphRelationship.objects.filter(project=self.project):
            key = (
                existing_rel.source_entity_id,
                existing_rel.relation_type,
                existing_rel.target_entity_id,
            )
            if key not in active_edge_keys:
                existing_rel.delete()

        return len(self.active_entity_ids), len(active_edge_keys)


def _ingest_openapi_payload(
    *,
    acc: _GraphAccumulator,
    parent_doc_entity: GraphEntity,
    parsed_payload: dict,
    chunks: list[DocumentChunk],
    repository=None,
    parsed_document=None,
    external_source=None,
    source_file_id: str = "",
    permissions: dict | None = None,
    api_op_entities: dict[str, GraphEntity],
    schema_entities: dict[str, GraphEntity],
) -> None:
    meta = parsed_payload.get("source_metadata") or {}
    file_path = parsed_payload.get("file_path") or parent_doc_entity.name

    # Create Schema entities first so API operations can reference them deterministically.
    for sch in meta.get("shared_schemas") or []:
        schema_name = str(sch.get("schema_name") or "").strip()
        if not schema_name:
            continue
        sch_chunks = [
            c.chunk_id
            for c in chunks
            if (c.metadata or {}).get("schema_name") == schema_name
        ] or [c.chunk_id for c in chunks[:1]]
        schema_ent = acc.upsert_entity(
            entity_type=EntityType.SCHEMA,
            canonical_key=f"schema:{file_path}::{schema_name}",
            name=schema_name,
            qualified_name=f"components.schemas.{schema_name}",
            repository=repository,
            parsed_document=parsed_document,
            external_source=external_source,
            source_file_id=source_file_id,
            chunk_ids=sch_chunks,
            metadata={
                "file_path": file_path,
                "start_line": sch.get("start_line", 1),
                "end_line": sch.get("end_line", 1),
                "permissions": permissions or {},
            },
        )
        schema_entities[schema_name] = schema_ent
        acc.record_edge(
            source=parent_doc_entity,
            target=schema_ent,
            relation_type=RelationType.DEFINES,
            inference_source="deterministic_openapi_schema",
            evidence_item={
                "document_id": source_file_id,
                "file_path": file_path,
                "start_line": sch.get("start_line", 1),
                "excerpt": f"Schema {schema_name}",
            },
            chunk_ids=sch_chunks,
        )

    for op in meta.get("operations") or []:
        api_path = str(op.get("api_path") or "")
        http_method = str(op.get("http_method") or "GET").upper()
        op_id = str(op.get("operation_id") or f"{http_method} {api_path}")
        op_label = f"{http_method} {api_path}"
        op_chunks = [
            c.chunk_id
            for c in chunks
            if (c.metadata or {}).get("api_path") == api_path
            and (c.metadata or {}).get("http_method") == http_method
        ] or [c.chunk_id for c in chunks[:1]]

        op_ent = acc.upsert_entity(
            entity_type=EntityType.API_OPERATION,
            canonical_key=f"api_op:{op_label}",
            name=op_label,
            qualified_name=f"{op_label} ({op_id})",
            repository=repository,
            parsed_document=parsed_document,
            external_source=external_source,
            source_file_id=source_file_id,
            chunk_ids=op_chunks,
            metadata={
                "file_path": file_path,
                "api_path": api_path,
                "http_method": http_method,
                "operation_id": op_id,
                "start_line": op.get("start_line", 1),
                "end_line": op.get("end_line", 1),
                "permissions": permissions or {},
            },
        )
        api_op_entities[op_label] = op_ent
        api_op_entities[api_path] = op_ent
        acc.record_edge(
            source=parent_doc_entity,
            target=op_ent,
            relation_type=RelationType.DEFINES,
            inference_source="deterministic_openapi_operation",
            evidence_item={
                "document_id": source_file_id,
                "file_path": file_path,
                "start_line": op.get("start_line", 1),
                "excerpt": op_label,
            },
            chunk_ids=op_chunks,
        )

        for ref_schema in op.get("referenced_schemas") or []:
            target_schema = schema_entities.get(ref_schema)
            if target_schema is None:
                target_schema = acc.upsert_entity(
                    entity_type=EntityType.SCHEMA,
                    canonical_key=f"schema:{file_path}::{ref_schema}",
                    name=ref_schema,
                    qualified_name=f"components.schemas.{ref_schema}",
                    repository=repository,
                    parsed_document=parsed_document,
                    external_source=external_source,
                    source_file_id=source_file_id,
                    chunk_ids=op_chunks,
                    metadata={"file_path": file_path, "permissions": permissions or {}},
                )
                schema_entities[ref_schema] = target_schema
            acc.record_edge(
                source=op_ent,
                target=target_schema,
                relation_type=RelationType.USES_SCHEMA,
                inference_source="deterministic_openapi_ref",
                evidence_item={
                    "document_id": source_file_id,
                    "file_path": file_path,
                    "start_line": op.get("start_line", 1),
                    "excerpt": f"{op_label} $ref {ref_schema}",
                },
                chunk_ids=op_chunks,
            )


def _link_text_references(
    *,
    acc: _GraphAccumulator,
    source_entity: GraphEntity,
    text: str,
    source_doc_id: str,
    source_file_path: str,
    source_chunks: list[str],
    issue_entities: dict[str, GraphEntity],
    pr_entities: dict[str, GraphEntity],
    file_entities: dict[str, GraphEntity],
    api_op_entities: dict[str, GraphEntity],
    symbol_by_name: dict[str, list[GraphEntity]],
    default_relation_for_files: str = RelationType.REFERENCES,
    allow_doc_inferred: bool = False,
) -> None:
    """Link explicit issue/PR/endpoint/path references deterministically, plus optional inferred symbols."""
    if not text:
        return

    explicitly_fixed_issues: set[str] = set()
    for match in EXPLICIT_FIX_RE.finditer(text):
        token = match.group(1).upper()
        target = issue_entities.get(token) or pr_entities.get(token.lstrip("#"))
        if target is not None:
            explicitly_fixed_issues.add(token)
            acc.record_edge(
                source=source_entity,
                target=target,
                relation_type=RelationType.FIXES,
                is_inferred=False,
                confidence=1.0,
                inference_source="deterministic_fix_keyword",
                evidence_item={
                    "document_id": source_doc_id,
                    "file_path": source_file_path,
                    "excerpt": match.group(0),
                },
                chunk_ids=source_chunks,
            )

    for match in ISSUE_KEY_RE.finditer(text):
        key = match.group(1).upper()
        if key in explicitly_fixed_issues:
            continue
        target_issue = issue_entities.get(key)
        if target_issue is not None and target_issue.id != source_entity.id:
            acc.record_edge(
                source=source_entity,
                target=target_issue,
                relation_type=RelationType.REFERENCES,
                is_inferred=False,
                confidence=1.0,
                inference_source="deterministic_issue_key_mention",
                evidence_item={
                    "document_id": source_doc_id,
                    "file_path": source_file_path,
                    "excerpt": key,
                },
                chunk_ids=source_chunks,
            )

    for match in PR_REF_RE.finditer(text):
        num = (match.group(1) or match.group(2) or "").strip()
        target_pr = pr_entities.get(num)
        if target_pr is not None and target_pr.id != source_entity.id:
            acc.record_edge(
                source=source_entity,
                target=target_pr,
                relation_type=RelationType.REFERENCES,
                is_inferred=False,
                confidence=1.0,
                inference_source="deterministic_pr_reference",
                evidence_item={
                    "document_id": source_doc_id,
                    "file_path": source_file_path,
                    "excerpt": match.group(0),
                },
                chunk_ids=source_chunks,
            )

    # Exact file path mentions
    for fpath, f_ent in file_entities.items():
        if fpath and fpath in text:
            acc.record_edge(
                source=source_entity,
                target=f_ent,
                relation_type=default_relation_for_files,
                is_inferred=False,
                confidence=1.0,
                inference_source="deterministic_file_path_mention",
                evidence_item={
                    "document_id": source_doc_id,
                    "file_path": source_file_path,
                    "excerpt": fpath,
                },
                chunk_ids=source_chunks,
            )

    # Exact OpenAPI path/operation mentions
    for api_key, op_ent in api_op_entities.items():
        if len(api_key) >= 4 and api_key in text:
            acc.record_edge(
                source=source_entity,
                target=op_ent,
                relation_type=default_relation_for_files,
                is_inferred=False,
                confidence=1.0,
                inference_source="deterministic_api_path_mention",
                evidence_item={
                    "document_id": source_doc_id,
                    "file_path": source_file_path,
                    "excerpt": api_key,
                },
                chunk_ids=source_chunks,
            )

    # Inferred heuristic symbol mentions (explicitly marked inferred with confidence < 1.0)
    if allow_doc_inferred:
        tokens = set(re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b", text))
        for sym_name in tokens:
            candidates = symbol_by_name.get(sym_name) or []
            if len(candidates) == 1:
                sym_ent = candidates[0]
                acc.record_edge(
                    source=source_entity,
                    target=sym_ent,
                    relation_type=RelationType.DOCUMENTS,
                    is_inferred=True,
                    confidence=0.65,
                    inference_source="heuristic_symbol_mention",
                    evidence_item={
                        "document_id": source_doc_id,
                        "file_path": source_file_path,
                        "excerpt": f"Mentions symbol '{sym_name}'",
                    },
                    chunk_ids=source_chunks,
                )


def _tokenize_technical_terms(text: str) -> set[str]:
    """Extract lowercase technical tokens including split CamelCase/snake_case sub-words."""
    stop = {
        "the", "and", "for", "with", "from", "that", "this", "when", "into", "should",
        "need", "needs", "change", "file", "files", "issue", "jira", "bug", "task",
        "error", "failed", "failure", "status", "priority", "description", "summary",
        "open", "closed", "resolved", "created", "updated", "java", "python", "json",
    }
    tokens: set[str] = set()
    for raw in re.findall(r"[A-Za-z][A-Za-z0-9_]{2,}", text or ""):
        low = raw.lower()
        if low not in stop and len(low) >= 3:
            tokens.add(low)
        # Split CamelCase sub-parts (e.g. RouteService -> route, service)
        camel_parts = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z]|$)", raw)
        for part in camel_parts:
            p = part.lower()
            if len(p) >= 4 and p not in stop:
                tokens.add(p)
        for part in raw.split("_"):
            p = part.lower()
            if len(p) >= 4 and p not in stop:
                tokens.add(p)
    return tokens


def _link_issue_candidate_targets(
    *,
    acc: _GraphAccumulator,
    issue_ent: GraphEntity,
    text: str,
    source_doc_id: str,
    source_file_path: str,
    source_chunks: list[str],
    exact_file_paths: set[str],
    file_entities: dict[str, GraphEntity],
    file_by_basename: dict[str, list[tuple[str, GraphEntity]]],
    symbol_entities_by_name: dict[str, list[GraphEntity]],
    symbol_owner_file: dict[str, str],
) -> set[str]:
    """Infer candidate codebase files/symbols for a Jira/GitHub issue (explicitly marked inferred)."""
    candidate_paths: set[str] = set(exact_file_paths)
    if not text:
        return candidate_paths

    # 1. Exact filename basename mentions (e.g. RouteService.java) & ClassName mentions matching filename stem (e.g. DorisSqlBuilder -> DorisSqlBuilder.java)
    file_by_stem: dict[str, list[tuple[str, GraphEntity]]] = {}
    for base_lower, pairs in file_by_basename.items():
        stem = base_lower.rsplit(".", 1)[0] if "." in base_lower else base_lower
        file_by_stem.setdefault(stem, []).extend(pairs)

    mentioned_basenames = set(re.findall(r"\b([A-Za-z0-9_.\-]+\.[A-Za-z0-9]{1,8})\b", text))
    for base in mentioned_basenames:
        matches = file_by_basename.get(base.lower()) or []
        for fpath, f_ent in matches[:3]:
            if fpath in exact_file_paths:
                continue
            candidate_paths.add(fpath)
            conf = 0.85 if len(matches) == 1 else 0.70
            acc.record_edge(
                source=issue_ent,
                target=f_ent,
                relation_type=RelationType.REFERENCES,
                is_inferred=True,
                confidence=conf,
                inference_source="heuristic_basename_mention",
                evidence_item={
                    "document_id": source_doc_id,
                    "file_path": fpath,
                    "excerpt": f"Issue mentions filename '{base}'",
                },
                chunk_ids=source_chunks,
            )

    mentioned_classes = set(re.findall(r"\b([A-Z][a-z0-9]+(?:[A-Z][A-Za-z0-9]*)+)\b", text))
    for cls_name in mentioned_classes:
        stem_matches = file_by_stem.get(cls_name.lower()) or []
        for fpath, f_ent in stem_matches[:2]:
            if fpath in candidate_paths:
                continue
            candidate_paths.add(fpath)
            acc.record_edge(
                source=issue_ent,
                target=f_ent,
                relation_type=RelationType.REFERENCES,
                is_inferred=True,
                confidence=0.82 if len(stem_matches) == 1 else 0.68,
                inference_source="heuristic_class_filename_match",
                evidence_item={
                    "document_id": source_doc_id,
                    "file_path": fpath,
                    "excerpt": f"Issue mentions class '{cls_name}' matching {fpath}",
                },
                chunk_ids=source_chunks,
            )

    # 2. Explicit Symbol / Class / Method name mentions -> link Symbol & defining File
    text_identifiers = set(re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b", text))
    for tok in text_identifiers:
        syms = symbol_entities_by_name.get(tok) or []
        if 1 <= len(syms) <= 2:
            for sym_ent in syms:
                acc.record_edge(
                    source=issue_ent,
                    target=sym_ent,
                    relation_type=RelationType.REFERENCES,
                    is_inferred=True,
                    confidence=0.75 if len(syms) == 1 else 0.60,
                    inference_source="heuristic_symbol_mention",
                    evidence_item={
                        "document_id": source_doc_id,
                        "file_path": str((sym_ent.metadata or {}).get("file_path") or source_file_path),
                        "excerpt": f"Issue mentions symbol '{tok}'",
                    },
                    chunk_ids=source_chunks,
                )
                owner_fp = symbol_owner_file.get(sym_ent.canonical_key, "")
                if owner_fp and owner_fp in file_entities and owner_fp not in exact_file_paths:
                    candidate_paths.add(owner_fp)
                    acc.record_edge(
                        source=issue_ent,
                        target=file_entities[owner_fp],
                        relation_type=RelationType.REFERENCES,
                        is_inferred=True,
                        confidence=0.72 if len(syms) == 1 else 0.58,
                        inference_source="heuristic_symbol_file_match",
                        evidence_item={
                            "document_id": source_doc_id,
                            "file_path": owner_fp,
                            "excerpt": f"Symbol '{tok}' defined in {owner_fp}",
                        },
                        chunk_ids=source_chunks,
                    )

    # 3. Lexical / domain token overlap against codebase paths when issue has < 3 explicit matches
    issue_terms = _tokenize_technical_terms(text)
    if issue_terms and len(candidate_paths) < 5:
        scored_files: list[tuple[int, list[str], str, GraphEntity]] = []
        for fpath, f_ent in file_entities.items():
            if fpath in candidate_paths:
                continue
            path_terms = _tokenize_technical_terms(fpath.replace("/", " ").replace(".", " "))
            overlap = sorted(issue_terms & path_terms)
            if len(overlap) >= 2:
                scored_files.append((len(overlap), overlap[:5], fpath, f_ent))
        scored_files.sort(key=lambda row: row[0], reverse=True)
        for score_cnt, matched_terms, fpath, f_ent in scored_files[:5]:
            candidate_paths.add(fpath)
            conf = min(0.75, 0.50 + 0.06 * score_cnt)
            acc.record_edge(
                source=issue_ent,
                target=f_ent,
                relation_type=RelationType.REFERENCES,
                is_inferred=True,
                confidence=round(conf, 2),
                inference_source="heuristic_jira_code_impact_match",
                evidence_item={
                    "document_id": source_doc_id,
                    "file_path": fpath,
                    "excerpt": f"Matched issue terms: {', '.join(matched_terms)}",
                },
                chunk_ids=source_chunks,
            )

    return candidate_paths


def build_project_knowledge_graph(
    *,
    user,
    project_id,
    storage: StorageBackend | None = None,
) -> dict:
    """Build or refresh all knowledge graph entities and relationships for an authorized project."""
    project = get_project_for_user(user=user, project_id=project_id)
    resolve_organization_membership(
        user=user,
        organization_id=project.organization_id,
        minimum_role=OrganizationRole.MEMBER,
    )
    storage_backend = storage or _default_storage()

    with track_pipeline_run(
        project=project,
        user=user,
        stage=PipelineStage.GRAPH_BUILD,
    ) as tracker:
        with transaction.atomic():
            entity_count, rel_count = _build_project_graph_atomic(
                project=project,
                storage_backend=storage_backend,
            )
        tracker.items_processed = entity_count + rel_count

    record_audit_event(
        action="graph.built",
        outcome=AuditOutcome.SUCCESS,
        actor=user,
        organization=project.organization,
        project=project,
        resource_type="project",
        resource_id=str(project.id),
        details={"entities_count": entity_count, "relationships_count": rel_count},
    )

    return {
        "project_id": str(project.id),
        "organization_id": str(project.organization_id),
        "entities_count": entity_count,
        "relationships_count": rel_count,
        "verified_relationships_count": GraphRelationship.objects.filter(
            project=project, is_inferred=False
        ).count(),
        "inferred_relationships_count": GraphRelationship.objects.filter(
            project=project, is_inferred=True
        ).count(),
    }


def _build_project_graph_atomic(*, project, storage_backend: StorageBackend) -> tuple[int, int]:
    acc = _GraphAccumulator(project=project)

    org_ent = acc.upsert_entity(
        entity_type=EntityType.ORGANIZATION,
        canonical_key=f"org:{project.organization_id}",
        name=project.organization.name,
        qualified_name=project.organization.slug,
        metadata={"organization_id": str(project.organization_id)},
    )
    proj_ent = acc.upsert_entity(
        entity_type=EntityType.PROJECT,
        canonical_key=f"project:{project.id}",
        name=project.name,
        qualified_name=f"{project.organization.slug}/{project.name}",
        metadata={"project_id": str(project.id), "organization_id": str(project.organization_id)},
    )
    acc.record_edge(
        source=org_ent,
        target=proj_ent,
        relation_type=RelationType.CONTAINS,
        inference_source="deterministic_tenancy_ownership",
        evidence_item={"project_id": str(project.id)},
    )

    # Lookup indexes built across repositories & external sources
    file_entities: dict[str, GraphEntity] = {}
    symbol_entities_by_file_qname: dict[tuple[str, str], GraphEntity] = {}
    symbol_entities_by_name: dict[str, list[GraphEntity]] = {}
    non_test_symbols_by_name: dict[str, list[GraphEntity]] = {}
    test_entities_meta: list[tuple[GraphEntity, str, str, list[str]]] = []
    api_op_entities: dict[str, GraphEntity] = {}
    schema_entities: dict[str, GraphEntity] = {}
    issue_entities: dict[str, GraphEntity] = {}
    pr_entities: dict[str, GraphEntity] = {}
    external_records_context: list[tuple[GraphEntity, str, ExternalSourceDocument, list[str]]] = []
    doc_records_context: list[tuple[GraphEntity, str, str, str, list[str]]] = []
    code_files_for_calls: list[tuple[SourceFile, GraphEntity, str, list[DocumentChunk]]] = []
    import_links_raw: list[tuple[GraphEntity, str, str, int, list[str]]] = []

    repositories = list(Repository.objects.filter(project=project).order_by("created_at"))
    all_repo_paths: set[str] = set()

    for repo in repositories:
        repo_ent = acc.upsert_entity(
            entity_type=EntityType.REPOSITORY,
            canonical_key=f"repo:{repo.id}",
            name=repo.repository_identifier,
            qualified_name=repo.repository_url,
            repository=repo,
            metadata={
                "repository_id": str(repo.id),
                "provider": repo.provider,
                "default_branch": repo.default_branch,
                "latest_commit_sha": repo.latest_commit_sha,
            },
        )
        acc.record_edge(
            source=proj_ent,
            target=repo_ent,
            relation_type=RelationType.CONTAINS,
            inference_source="deterministic_project_repository",
            evidence_item={"repository_id": str(repo.id)},
        )

        source_files = list(
            SourceFile.objects.filter(
                repository=repo, processing_status=FileProcessingStatus.STORED
            ).order_by("file_path")
        )
        for sf in source_files:
            all_repo_paths.add(sf.file_path)

        parsed_docs = {
            pd.source_file_id: pd
            for pd in ParsedDocument.objects.filter(repository=repo)
        }
        chunks_by_doc: dict = {}
        for chunk in DocumentChunk.objects.filter(repository=repo).order_by("start_line"):
            if chunk.parsed_document_id:
                chunks_by_doc.setdefault(chunk.parsed_document_id, []).append(chunk)

        dir_cache: dict[str, GraphEntity] = {}
        for sf in source_files:
            parent_ent = repo_ent
            for dir_path in list_directory_ancestors(sf.file_path):
                dir_ent = dir_cache.get(dir_path)
                if dir_ent is None:
                    dir_ent = acc.upsert_entity(
                        entity_type=EntityType.DIRECTORY,
                        canonical_key=f"dir:{repo.id}:{dir_path}",
                        name=PurePosixPath(dir_path).name,
                        qualified_name=dir_path,
                        repository=repo,
                        metadata={"dir_path": dir_path},
                    )
                    dir_cache[dir_path] = dir_ent
                    acc.record_edge(
                        source=parent_ent,
                        target=dir_ent,
                        relation_type=RelationType.CONTAINS,
                        inference_source="deterministic_directory_tree",
                        evidence_item={"dir_path": dir_path},
                    )
                parent_ent = dir_ent

            pd = parsed_docs.get(sf.id)
            doc_chunks = chunks_by_doc.get(pd.id, []) if pd else []
            file_chunk_ids = [c.chunk_id for c in doc_chunks]
            doc_type = pd.document_type if pd else "code"

            if doc_type in {"documentation", "api_spec", "config"}:
                ent_type = EntityType.DOCUMENT
            elif is_test_file_path(sf.file_path):
                ent_type = EntityType.TEST
            else:
                ent_type = EntityType.FILE

            file_ent = acc.upsert_entity(
                entity_type=ent_type,
                canonical_key=f"file:{repo.id}:{sf.file_path}",
                name=sf.file_name,
                qualified_name=sf.file_path,
                repository=repo,
                parsed_document=pd,
                source_file_id=str(sf.id),
                chunk_ids=file_chunk_ids,
                metadata={
                    "file_path": sf.file_path,
                    "language": sf.detected_language,
                    "document_type": doc_type,
                    "source_commit_sha": sf.source_commit_sha,
                },
            )
            file_entities[sf.file_path] = file_ent
            acc.record_edge(
                source=parent_ent,
                target=file_ent,
                relation_type=RelationType.CONTAINS,
                inference_source="deterministic_directory_tree",
                evidence_item={"file_path": sf.file_path, "document_id": str(sf.id)},
                chunk_ids=file_chunk_ids,
            )

            if ent_type == EntityType.TEST:
                test_entities_meta.append((file_ent, sf.file_path, sf.file_name, file_chunk_ids))

            if pd is None:
                continue
            payload = pd.parsed_payload or {}

            if doc_type == "api_spec":
                _ingest_openapi_payload(
                    acc=acc,
                    parent_doc_entity=file_ent,
                    parsed_payload=payload,
                    chunks=doc_chunks,
                    repository=repo,
                    parsed_document=pd,
                    source_file_id=str(sf.id),
                    api_op_entities=api_op_entities,
                    schema_entities=schema_entities,
                )
                continue

            if doc_type in {"documentation", "config"}:
                doc_text = (
                    str((payload.get("source_metadata") or {}).get("extracted_text") or "")
                    if pd.language == "pdf"
                    else "\n".join(c.content for c in doc_chunks)
                )
                if not doc_text and sf.storage_key:
                    try:
                        doc_text = storage_backend.read(sf.storage_key).decode("utf-8", errors="replace")
                    except StorageError:
                        doc_text = ""
                doc_records_context.append((file_ent, str(sf.id), sf.file_path, doc_text, file_chunk_ids))
                continue

            # Code file symbols + imports
            defined_in_file: dict[str, GraphEntity] = {}
            for sym in payload.get("symbols") or []:
                sym_name = str(sym.get("name") or "")
                qname = str(sym.get("qualified_name") or sym_name)
                kind = str(sym.get("kind") or "symbol")
                if not sym_name:
                    continue
                s_line = int(sym.get("start_line") or 1)
                e_line = int(sym.get("end_line") or s_line)
                sym_chunks = _chunks_overlapping(doc_chunks, s_line, e_line)
                sym_is_test = is_test_symbol(sf.file_path, sym_name, kind)
                sym_ent = acc.upsert_entity(
                    entity_type=EntityType.TEST if sym_is_test else EntityType.SYMBOL,
                    canonical_key=f"symbol:{repo.id}:{sf.file_path}::{qname}",
                    name=sym_name,
                    qualified_name=f"{sf.file_path}::{qname}",
                    repository=repo,
                    parsed_document=pd,
                    source_file_id=str(sf.id),
                    chunk_ids=sym_chunks,
                    metadata={
                        "file_path": sf.file_path,
                        "language": pd.language,
                        "symbol_kind": kind,
                        "start_line": s_line,
                        "end_line": e_line,
                    },
                )
                defined_in_file[qname] = sym_ent
                symbol_entities_by_file_qname[(sf.file_path, qname)] = sym_ent
                symbol_entities_by_name.setdefault(sym_name, []).append(sym_ent)
                if sym_is_test:
                    test_entities_meta.append((sym_ent, sf.file_path, sym_name, sym_chunks))
                else:
                    non_test_symbols_by_name.setdefault(sym_name, []).append(sym_ent)

                acc.record_edge(
                    source=file_ent,
                    target=sym_ent,
                    relation_type=RelationType.DEFINES,
                    inference_source="deterministic_ast_definition",
                    evidence_item={
                        "document_id": str(sf.id),
                        "file_path": sf.file_path,
                        "start_line": s_line,
                        "end_line": e_line,
                    },
                    chunk_ids=sym_chunks,
                )
                parent_qname = sym.get("parent")
                if parent_qname and parent_qname in defined_in_file:
                    acc.record_edge(
                        source=defined_in_file[parent_qname],
                        target=sym_ent,
                        relation_type=RelationType.CONTAINS,
                        inference_source="deterministic_ast_nesting",
                        evidence_item={"file_path": sf.file_path, "start_line": s_line},
                        chunk_ids=sym_chunks,
                    )

            for imp in payload.get("imports") or []:
                mod = str(imp.get("module") or "")
                imp_line = int(imp.get("start_line") or 1)
                if mod:
                    import_links_raw.append(
                        (file_ent, sf.file_path, mod, imp_line, file_chunk_ids)
                    )

            if sf.storage_key:
                try:
                    code_text = storage_backend.read(sf.storage_key).decode("utf-8", errors="replace")
                    code_files_for_calls.append((sf, file_ent, code_text, doc_chunks))
                except StorageError:
                    pass
            elif doc_chunks:
                code_text = "\n".join(c.content for c in doc_chunks if c.content)
                code_files_for_calls.append((sf, file_ent, code_text, doc_chunks))

    # Resolve IMPORTS edges across repository files
    imported_file_map: dict[str, set[str]] = {}
    for file_ent, src_path, mod, imp_line, f_chunks in import_links_raw:
        target_path = resolve_import_target_file(
            source_file_path=src_path,
            import_module=mod,
            all_file_paths=all_repo_paths,
        )
        if target_path and target_path in file_entities:
            target_ent = file_entities[target_path]
            imported_file_map.setdefault(src_path, set()).add(target_path)
            acc.record_edge(
                source=file_ent,
                target=target_ent,
                relation_type=RelationType.IMPORTS,
                inference_source="deterministic_import_resolution",
                evidence_item={
                    "file_path": src_path,
                    "start_line": imp_line,
                    "excerpt": f"imports {mod} -> {target_path}",
                },
                chunk_ids=f_chunks,
            )
            if file_ent.entity_type == EntityType.TEST and target_ent.entity_type == EntityType.FILE:
                acc.record_edge(
                    source=file_ent,
                    target=target_ent,
                    relation_type=RelationType.TESTS,
                    is_inferred=False,
                    confidence=1.0,
                    inference_source="deterministic_test_import",
                    evidence_item={
                        "file_path": src_path,
                        "start_line": imp_line,
                        "excerpt": f"Test imports {target_path}",
                    },
                    chunk_ids=f_chunks,
                )

    # Extract CALLS and deterministic/inferred TESTS links from AST call sites
    for sf, file_ent, code_text, doc_chunks in code_files_for_calls:
        imported_targets = imported_file_map.get(sf.file_path, set())
        for call in extract_call_sites(sf.detected_language, code_text):
            caller_ent = (
                symbol_entities_by_file_qname.get((sf.file_path, call.caller_qualified_name or ""))
                or file_ent
            )
            call_chunks = _chunks_overlapping(doc_chunks, call.line_number, call.line_number)

            # 1. Exact local symbol in the same file
            local_target = next(
                (
                    ent
                    for (fp, qn), ent in symbol_entities_by_file_qname.items()
                    if fp == sf.file_path and (qn == call.callee_name or qn.endswith(f".{call.callee_name}"))
                ),
                None,
            )
            if local_target is not None and local_target.id != caller_ent.id:
                acc.record_edge(
                    source=caller_ent,
                    target=local_target,
                    relation_type=RelationType.CALLS,
                    is_inferred=False,
                    confidence=1.0,
                    inference_source="deterministic_ast_call",
                    evidence_item={
                        "file_path": sf.file_path,
                        "start_line": call.line_number,
                        "excerpt": call.excerpt,
                    },
                    chunk_ids=call_chunks,
                )
                continue

            # 2. Deterministically imported target symbol
            imported_sym = next(
                (
                    ent
                    for (fp, qn), ent in symbol_entities_by_file_qname.items()
                    if fp in imported_targets
                    and (qn == call.callee_name or qn.endswith(f".{call.callee_name}"))
                ),
                None,
            )
            if imported_sym is not None:
                acc.record_edge(
                    source=caller_ent,
                    target=imported_sym,
                    relation_type=RelationType.CALLS,
                    is_inferred=False,
                    confidence=1.0,
                    inference_source="deterministic_imported_call",
                    evidence_item={
                        "file_path": sf.file_path,
                        "start_line": call.line_number,
                        "excerpt": call.excerpt,
                    },
                    chunk_ids=call_chunks,
                )
                if caller_ent.entity_type == EntityType.TEST:
                    acc.record_edge(
                        source=caller_ent,
                        target=imported_sym,
                        relation_type=RelationType.TESTS,
                        is_inferred=False,
                        confidence=1.0,
                        inference_source="deterministic_test_call",
                        evidence_item={
                            "file_path": sf.file_path,
                            "start_line": call.line_number,
                            "excerpt": call.excerpt,
                        },
                        chunk_ids=call_chunks,
                    )
                continue

            # 3. Inferred global name match (explicitly marked inferred)
            candidates = non_test_symbols_by_name.get(call.callee_name) or []
            if len(candidates) == 1:
                target_sym = candidates[0]
                acc.record_edge(
                    source=caller_ent,
                    target=target_sym,
                    relation_type=RelationType.CALLS,
                    is_inferred=True,
                    confidence=0.60,
                    inference_source="heuristic_global_symbol_match",
                    evidence_item={
                        "file_path": sf.file_path,
                        "start_line": call.line_number,
                        "excerpt": call.excerpt,
                    },
                    chunk_ids=call_chunks,
                )

    # Inferred test naming heuristic: test_foo -> foo when no deterministic call/import was matched
    for test_ent, test_path, test_name, t_chunks in test_entities_meta:
        lowered = test_name.lower()
        if lowered.startswith("test_") and len(lowered) > 5:
            stripped_name = test_name[5:]
            for target_sym in non_test_symbols_by_name.get(stripped_name) or []:
                acc.record_edge(
                    source=test_ent,
                    target=target_sym,
                    relation_type=RelationType.TESTS,
                    is_inferred=True,
                    confidence=0.70,
                    inference_source="heuristic_test_naming_convention",
                    evidence_item={
                        "file_path": test_path,
                        "excerpt": f"{test_name} matches target '{stripped_name}'",
                    },
                    chunk_ids=t_chunks,
                )

    # Ingest ExternalSourceDocuments (Jira, PR, Commit, external PDF/OpenAPI/MD/HTML/Config)
    external_sources = list(
        ExternalSourceDocument.objects.filter(project=project).order_by("created_at")
    )
    ext_chunks_map: dict = {}
    for chunk in DocumentChunk.objects.filter(
        project=project, external_source__isnull=False
    ).order_by("start_line"):
        ext_chunks_map.setdefault(chunk.external_source_id, []).append(chunk)

    source_type_to_entity = {
        "jira_issue": EntityType.ISSUE,
        "github_issue": EntityType.ISSUE,
        "pull_request": EntityType.PULL_REQUEST,
        "commit": EntityType.COMMIT,
    }
    file_by_basename: dict[str, list[tuple[str, GraphEntity]]] = {}
    for fpath, f_ent in file_entities.items():
        base = fpath.rsplit("/", 1)[-1].lower()
        file_by_basename.setdefault(base, []).append((fpath, f_ent))

    symbol_owner_file: dict[str, str] = {}
    for sym_list in symbol_entities_by_name.values():
        for sym_ent in sym_list:
            fp = str((sym_ent.metadata or {}).get("file_path") or "")
            if fp:
                symbol_owner_file[sym_ent.canonical_key] = fp

    issue_related_files: dict[str, set[str]] = {}
    commit_pr_modified_files: list[tuple[GraphEntity, str, str, set[str], list[str]]] = []
    pending_issue_links: list[tuple[GraphEntity, str, str, str, list[str]]] = []

    for ext in external_sources:
        ext_chunks = ext_chunks_map.get(ext.id, [])
        ext_chunk_ids = [c.chunk_id for c in ext_chunks]
        is_ondemand_code = (
            str(ext.external_id or "").startswith("ondemand:file:")
            or (ext.source_type not in source_type_to_entity and ext.document_type in {"code", "test"})
        )
        if is_ondemand_code:
            ent_type = EntityType.TEST if is_test_file_path(ext.file_path) else EntityType.FILE
        else:
            ent_type = source_type_to_entity.get(ext.source_type, EntityType.DOCUMENT)
        payload = ext.parsed_payload or {}
        meta = payload.get("source_metadata") or {}
        clean_ext_file_path = ext.file_path
        if is_ondemand_code:
            if ext_chunks and ext_chunks[0].file_path:
                clean_ext_file_path = ext_chunks[0].file_path
            else:
                branch_prefix = str(meta.get("branch") or (ext.repository.default_branch if ext.repository else "") or "").strip()
                if branch_prefix and clean_ext_file_path.startswith(f"{branch_prefix}:"):
                    clean_ext_file_path = clean_ext_file_path[len(branch_prefix) + 1 :]

        ent = acc.upsert_entity(
            entity_type=ent_type,
            canonical_key=(
                f"ondemand_file:{ext.repository_id or project.id}:{clean_ext_file_path}"
                if is_ondemand_code
                else f"ext:{ext.source_type}:{ext.external_id}"
            ),
            name=PurePosixPath(clean_ext_file_path).name if is_ondemand_code else (ext.title or ext.external_id),
            qualified_name=(
                clean_ext_file_path
                if is_ondemand_code
                else f"{ext.source_type}:{ext.external_id} ({ext.title})"
            ),
            repository=ext.repository,
            external_source=ext,
            source_file_id=str(ext.id),
            chunk_ids=ext_chunk_ids,
            metadata={
                "external_id": ext.external_id,
                "source_type": ext.source_type,
                "source_url": ext.source_url,
                "file_path": clean_ext_file_path,
                "permissions": ext.permissions or {},
                "version": ext.version,
            },
        )
        acc.record_edge(
            source=ext.repository and acc.entities_by_key.get((EntityType.REPOSITORY, f"repo:{ext.repository_id}")) or proj_ent,
            target=ent,
            relation_type=RelationType.CONTAINS,
            inference_source="deterministic_project_source",
            evidence_item={"external_source_id": str(ext.id), "external_id": ext.external_id},
            chunk_ids=ext_chunk_ids,
        )

        if is_ondemand_code and clean_ext_file_path:
            file_entities.setdefault(clean_ext_file_path, ent)
            base_lower = clean_ext_file_path.rsplit("/", 1)[-1].lower()
            file_by_basename.setdefault(base_lower, []).append((clean_ext_file_path, ent))
            for sym in payload.get("symbols") or []:
                sym_name = str(sym.get("name") or "").strip()
                if sym_name:
                    sym_ent = acc.upsert_entity(
                        entity_type=EntityType.SYMBOL,
                        canonical_key=f"sym:{ext.id}:{sym.get('qualified_name') or sym_name}:{sym.get('start_line') or 1}",
                        name=sym_name,
                        qualified_name=str(sym.get("qualified_name") or sym_name),
                        repository=ext.repository,
                        external_source=ext,
                        source_file_id=str(ext.id),
                        chunk_ids=ext_chunk_ids,
                        metadata={"file_path": clean_ext_file_path, "kind": sym.get("kind", "")},
                    )
                    symbol_entities_by_name.setdefault(sym_name, []).append(sym_ent)
                    symbol_owner_file[sym_ent.canonical_key] = clean_ext_file_path
                    acc.record_edge(
                        source=ent,
                        target=sym_ent,
                        relation_type=RelationType.DEFINES,
                        inference_source="deterministic_ast_symbol",
                        evidence_item={"file_path": clean_ext_file_path, "symbol": sym_name},
                        chunk_ids=ext_chunk_ids,
                    )
            continue

        if ent_type == EntityType.ISSUE:
            issue_key = str(meta.get("issue_key") or ext.external_id.removeprefix("jira:")).upper()
            issue_entities[issue_key] = ent
        elif ent_type == EntityType.PULL_REQUEST:
            pr_num = str(meta.get("pr_number") or ext.external_id).lstrip("#")
            pr_entities[pr_num] = ent

        if ext.document_type == "api_spec":
            _ingest_openapi_payload(
                acc=acc,
                parent_doc_entity=ent,
                parsed_payload=payload,
                chunks=ext_chunks,
                repository=ext.repository,
                external_source=ext,
                source_file_id=str(ext.id),
                permissions=ext.permissions,
                api_op_entities=api_op_entities,
                schema_entities=schema_entities,
            )

        extra_header_parts = [
            str(ext.title or ""),
            str(meta.get("head_branch") or ""),
            str(meta.get("summary") or ""),
            " ".join(str(comp) for comp in (meta.get("components") or [])),
        ]
        combined_text = "\n".join(
            [*[p for p in extra_header_parts if p], *[c.content for c in ext_chunks]]
        )
        if ent_type == EntityType.DOCUMENT:
            doc_records_context.append(
                (ent, str(ext.id), ext.file_path, combined_text, ext_chunk_ids)
            )
        else:
            external_records_context.append((ent, combined_text, ext, ext_chunk_ids))

        if ent_type == EntityType.ISSUE:
            pending_issue_links.append((ent, combined_text, str(ext.id), ext.file_path, ext_chunk_ids))

    for ent, combined_text, ext_doc_id, ext_path, ext_chunk_ids in pending_issue_links:
        referenced_paths = {fp for fp in file_entities if fp in combined_text}
        candidate_paths = _link_issue_candidate_targets(
            acc=acc,
            issue_ent=ent,
            text=combined_text,
            source_doc_id=ext_doc_id,
            source_file_path=ext_path,
            source_chunks=ext_chunk_ids,
            exact_file_paths=referenced_paths,
            file_entities=file_entities,
            file_by_basename=file_by_basename,
            symbol_entities_by_name=symbol_entities_by_name,
            symbol_owner_file=symbol_owner_file,
        )
        if candidate_paths:
            issue_related_files[ent.canonical_key] = candidate_paths

    # Link PR/Commit MODIFIES -> File, plus deterministic REFERENCES/FIXES and inferred FIXES
    for ent, combined_text, ext, ext_chunk_ids in external_records_context:
        meta = (ext.parsed_payload or {}).get("source_metadata") or {}
        changed = meta.get("changed_files") or meta.get("files_changed") or []
        modified_paths: set[str] = set()
        for item in changed:
            fpath = str(item.get("filename") or item.get("path") if isinstance(item, dict) else item).strip()
            if fpath and fpath in file_entities:
                modified_paths.add(fpath)
                acc.record_edge(
                    source=ent,
                    target=file_entities[fpath],
                    relation_type=RelationType.MODIFIES,
                    is_inferred=False,
                    confidence=1.0,
                    inference_source="deterministic_git_changed_files",
                    evidence_item={
                        "external_source_id": str(ext.id),
                        "file_path": fpath,
                        "excerpt": f"{ext.external_id} modifies {fpath}",
                    },
                    chunk_ids=ext_chunk_ids,
                )

        if ent.entity_type in {EntityType.PULL_REQUEST, EntityType.COMMIT}:
            commit_pr_modified_files.append(
                (ent, str(ext.id), ext.file_path, modified_paths, ext_chunk_ids)
            )

        _link_text_references(
            acc=acc,
            source_entity=ent,
            text=combined_text,
            source_doc_id=str(ext.id),
            source_file_path=ext.file_path,
            source_chunks=ext_chunk_ids,
            issue_entities=issue_entities,
            pr_entities=pr_entities,
            file_entities=file_entities,
            api_op_entities=api_op_entities,
            symbol_by_name=symbol_entities_by_name,
            default_relation_for_files=RelationType.REFERENCES,
            allow_doc_inferred=False,
        )

    # Inferred FIXES when a PR/Commit modifies a file mentioned by an Issue without naming the Issue ID
    for src_ent, src_doc_id, src_path, mod_paths, s_chunks in commit_pr_modified_files:
        if not mod_paths:
            continue
        for issue_key, issue_ent in issue_entities.items():
            shared_files = mod_paths & issue_related_files.get(issue_ent.canonical_key, set())
            if shared_files:
                edge_already_verified = any(
                    d["source"].id == src_ent.id
                    and d["target"].id == issue_ent.id
                    and d["relation_type"] in {RelationType.FIXES, RelationType.REFERENCES}
                    for d in acc.pending_edges.values()
                )
                if not edge_already_verified:
                    sample_file = sorted(shared_files)[0]
                    acc.record_edge(
                        source=src_ent,
                        target=issue_ent,
                        relation_type=RelationType.FIXES,
                        is_inferred=True,
                        confidence=0.55,
                        inference_source="heuristic_shared_file_context",
                        evidence_item={
                            "document_id": src_doc_id,
                            "file_path": sample_file,
                            "excerpt": f"Both reference/modify {sample_file}",
                        },
                        chunk_ids=s_chunks,
                    )

    # Link Documents (Markdown/HTML/PDF/Config) -> Files, API Operations, Symbols (DOCUMENTS)
    for doc_ent, doc_id, doc_path, doc_text, doc_chunk_ids in doc_records_context:
        _link_text_references(
            acc=acc,
            source_entity=doc_ent,
            text=doc_text,
            source_doc_id=doc_id,
            source_file_path=doc_path,
            source_chunks=doc_chunk_ids,
            issue_entities=issue_entities,
            pr_entities=pr_entities,
            file_entities=file_entities,
            api_op_entities=api_op_entities,
            symbol_by_name=symbol_entities_by_name,
            default_relation_for_files=RelationType.DOCUMENTS,
            allow_doc_inferred=True,
        )

    return acc.flush()
