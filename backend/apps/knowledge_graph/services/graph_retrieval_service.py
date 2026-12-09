"""Permission-aware knowledge graph traversal and hybrid vector+graph retrieval service."""

import re
from collections import deque

from django.db.models import Q
from rest_framework import status

from apps.knowledge_base.models import DocumentChunk
from apps.knowledge_base.services.embedding_service import EmbeddingService
from apps.knowledge_base.services.hybrid_search_service import search_project_knowledge
from apps.knowledge_base.services.qdrant_service import QdrantService
from apps.organizations.permissions import resolve_organization_membership
from apps.projects.services.project_service import get_project_for_user
from config.exceptions import ServiceError
from apps.knowledge_graph.models import GraphEntity, GraphRelationship


def _entity_accessible(entity: GraphEntity, user_role: str) -> bool:
    perms = (entity.metadata or {}).get("permissions")
    if isinstance(perms, dict):
        allowed = perms.get("allowed_roles")
        if isinstance(allowed, list) and allowed:
            return user_role in allowed
    return True


def _serialize_entity(entity: GraphEntity) -> dict:
    return {
        "id": str(entity.id),
        "entity_type": entity.entity_type,
        "canonical_key": entity.canonical_key,
        "name": entity.name,
        "qualified_name": entity.qualified_name,
        "source_file_id": entity.source_file_id,
        "external_source_id": str(entity.external_source_id) if entity.external_source_id else None,
        "repository_id": str(entity.repository_id) if entity.repository_id else None,
        "chunk_ids": list(entity.chunk_ids or []),
        "metadata": dict(entity.metadata or {}),
    }


def _serialize_relationship(rel: GraphRelationship) -> dict:
    return {
        "id": str(rel.id),
        "relation_type": rel.relation_type,
        "source_id": str(rel.source_entity_id),
        "source_name": rel.source_entity.name,
        "source_type": rel.source_entity.entity_type,
        "target_id": str(rel.target_entity_id),
        "target_name": rel.target_entity.name,
        "target_type": rel.target_entity.entity_type,
        "is_inferred": rel.is_inferred,
        "confidence": round(float(rel.confidence), 4),
        "inference_source": rel.inference_source,
        "evidence": list(rel.evidence or []),
        "chunk_ids": list(rel.chunk_ids or []),
    }


def list_project_entities(
    *,
    user,
    project_id,
    entity_type: str | None = None,
    query: str | None = None,
) -> list[dict]:
    """List authorized graph entities inside a project with optional type and keyword filters."""
    project = get_project_for_user(user=user, project_id=project_id)
    membership = resolve_organization_membership(user=user, organization_id=project.organization_id)
    qs = GraphEntity.objects.filter(project=project)
    if entity_type:
        qs = qs.filter(entity_type=entity_type.strip().lower())
    if query and query.strip():
        q = query.strip()
        qs = qs.filter(
            Q(name__icontains=q) | Q(qualified_name__icontains=q) | Q(canonical_key__icontains=q)
        )
    return [_serialize_entity(e) for e in qs if _entity_accessible(e, membership.role)]


def list_project_relationships(
    *,
    user,
    project_id,
    relation_type: str | None = None,
    include_inferred: bool = True,
) -> list[dict]:
    """List authorized project relationships keeping inferred provenance visible."""
    project = get_project_for_user(user=user, project_id=project_id)
    membership = resolve_organization_membership(user=user, organization_id=project.organization_id)
    qs = GraphRelationship.objects.filter(project=project).select_related(
        "source_entity", "target_entity"
    )
    if relation_type:
        qs = qs.filter(relation_type=relation_type.strip().upper())
    if not include_inferred:
        qs = qs.filter(is_inferred=False)

    return [
        _serialize_relationship(rel)
        for rel in qs
        if _entity_accessible(rel.source_entity, membership.role)
        and _entity_accessible(rel.target_entity, membership.role)
    ]


def traverse_graph(
    *,
    user,
    project_id,
    entity_id,
    depth: int = 2,
    relation_types: list[str] | None = None,
    include_inferred: bool = True,
) -> dict:
    """Perform permission-checked BFS traversal around a graph entity up to N hops."""
    project = get_project_for_user(user=user, project_id=project_id)
    membership = resolve_organization_membership(user=user, organization_id=project.organization_id)
    clamped_depth = max(1, min(int(depth or 2), 4))

    root = GraphEntity.objects.filter(id=entity_id, project=project).first()
    if root is None or not _entity_accessible(root, membership.role):
        raise ServiceError(
            message="Graph entity not found for this project.",
            code="entity_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    rel_filter = [r.strip().upper() for r in (relation_types or []) if r and r.strip()]
    visited_nodes: dict[str, GraphEntity] = {str(root.id): root}
    collected_edges: dict[str, GraphRelationship] = {}
    queue = deque([(root, 0)])

    while queue:
        current, dist = queue.popleft()
        if dist >= clamped_depth:
            continue

        rel_qs = GraphRelationship.objects.filter(
            project=project
        ).filter(
            Q(source_entity=current) | Q(target_entity=current)
        ).select_related("source_entity", "target_entity")

        if rel_filter:
            rel_qs = rel_qs.filter(relation_type__in=rel_filter)
        if not include_inferred:
            rel_qs = rel_qs.filter(is_inferred=False)

        for rel in rel_qs:
            if not (
                _entity_accessible(rel.source_entity, membership.role)
                and _entity_accessible(rel.target_entity, membership.role)
            ):
                continue
            collected_edges[str(rel.id)] = rel
            neighbor = (
                rel.target_entity if rel.source_entity_id == current.id else rel.source_entity
            )
            nid = str(neighbor.id)
            if nid not in visited_nodes:
                visited_nodes[nid] = neighbor
                queue.append((neighbor, dist + 1))

    return {
        "root_entity": _serialize_entity(root),
        "depth": clamped_depth,
        "nodes": [_serialize_entity(n) for n in visited_nodes.values()],
        "edges": [_serialize_relationship(r) for r in collected_edges.values()],
    }


def retrieve_graph_context_for_query(
    *,
    user,
    project_id,
    query: str,
    seed_chunk_ids: list[str] | None = None,
    depth: int = 1,
    include_inferred: bool = True,
    limit: int = 15,
) -> dict:
    """Locate graph entities matching vector chunk IDs or query terms and return 1-hop context."""
    project = get_project_for_user(user=user, project_id=project_id)
    membership = resolve_organization_membership(user=user, organization_id=project.organization_id)

    seed_chunk_set = {c for c in (seed_chunk_ids or []) if c}
    query_tokens = [
        tok
        for tok in re.findall(r"[A-Za-z0-9_/\-.#]{3,}", query or "")
        if tok.lower() not in {"how", "what", "does", "with", "the", "and", "for", "where"}
    ]

    all_entities = list(GraphEntity.objects.filter(project=project))
    seed_entities: list[GraphEntity] = []
    for ent in all_entities:
        if not _entity_accessible(ent, membership.role):
            continue
        ent_chunks = set(ent.chunk_ids or [])
        if seed_chunk_set and (ent_chunks & seed_chunk_set):
            seed_entities.append(ent)
            continue
        haystack = f"{ent.name} {ent.qualified_name} {ent.canonical_key}".lower()
        if any(tok.lower() in haystack for tok in query_tokens):
            seed_entities.append(ent)

    if not seed_entities:
        return {
            "matched_entities": [],
            "verified_relationships": [],
            "inferred_relationships": [],
            "neighbor_chunk_ids": [],
        }

    seed_entities = seed_entities[:limit]
    seed_ids = [e.id for e in seed_entities]
    rel_qs = (
        GraphRelationship.objects.filter(project=project)
        .filter(Q(source_entity_id__in=seed_ids) | Q(target_entity_id__in=seed_ids))
        .select_related("source_entity", "target_entity")
    )
    if not include_inferred:
        rel_qs = rel_qs.filter(is_inferred=False)

    verified_rels: list[dict] = []
    inferred_rels: list[dict] = []
    neighbor_chunk_ids: list[str] = []
    seen_neighbor_chunks: set[str] = set(seed_chunk_set)

    for rel in rel_qs:
        if not (
            _entity_accessible(rel.source_entity, membership.role)
            and _entity_accessible(rel.target_entity, membership.role)
        ):
            continue
        # Skip noisy org->project structural edge unless explicitly few relationships exist
        if rel.source_entity.entity_type == "organization":
            continue

        serialized = _serialize_relationship(rel)
        if rel.is_inferred:
            inferred_rels.append(serialized)
        else:
            verified_rels.append(serialized)

        for candidate_ent in (rel.source_entity, rel.target_entity):
            for cid in candidate_ent.chunk_ids or []:
                if cid not in seen_neighbor_chunks:
                    seen_neighbor_chunks.add(cid)
                    neighbor_chunk_ids.append(cid)

    return {
        "matched_entities": [_serialize_entity(e) for e in seed_entities],
        "verified_relationships": verified_rels[:25],
        "inferred_relationships": inferred_rels[:15],
        "neighbor_chunk_ids": neighbor_chunk_ids[:limit],
    }


def fetch_authorized_chunks_by_ids(
    *,
    user,
    project_id,
    chunk_ids: list[str],
) -> list[dict]:
    """Hydrate Qdrant-compatible chunk dicts from relational DocumentChunks for graph neighbors."""
    if not chunk_ids:
        return []
    project = get_project_for_user(user=user, project_id=project_id)
    membership = resolve_organization_membership(user=user, organization_id=project.organization_id)

    db_chunks = list(
        DocumentChunk.objects.filter(project=project, chunk_id__in=chunk_ids)
        .select_related("external_source", "parsed_document", "repository")
    )
    out: list[dict] = []
    for c in db_chunks:
        meta = c.metadata or {}
        perms = meta.get("permissions") if isinstance(meta.get("permissions"), dict) else {}
        allowed = perms.get("allowed_roles")
        if isinstance(allowed, list) and allowed and membership.role not in allowed:
            continue
        doc_id = (
            str(c.external_source_id)
            if c.external_source_id
            else (str(c.parsed_document.source_file_id) if c.parsed_document_id else c.chunk_id)
        )
        out.append(
            {
                "id": c.chunk_id,
                "score": 0.45,
                "via_graph": True,
                "payload": {
                    "tenant_id": str(project.organization_id),
                    "project_id": str(project.id),
                    "chunk_id": c.chunk_id,
                    "document_id": doc_id,
                    "repository_id": str(c.repository_id) if c.repository_id else "",
                    "external_source_id": str(c.external_source_id) if c.external_source_id else "",
                    "document_type": c.document_type,
                    "source_type": meta.get("source_type", "github"),
                    "source_url": meta.get("source_url", ""),
                    "language": c.language,
                    "file_path": c.file_path,
                    "start_line": c.start_line,
                    "end_line": c.end_line,
                    "symbol_name": meta.get("symbol_name", ""),
                    "qualified_name": meta.get("qualified_name", ""),
                    "source_commit_sha": (c.source_location or {}).get("source_commit_sha", ""),
                    "page_number": meta.get("page_number"),
                    "api_path": meta.get("api_path", ""),
                    "http_method": meta.get("http_method", ""),
                    "issue_key": meta.get("issue_key", ""),
                    "pr_number": meta.get("pr_number", ""),
                    "commit_sha": meta.get("commit_sha", ""),
                    "content": c.content,
                },
            }
        )
    return out


def hybrid_search_with_graph(
    *,
    user,
    project_id,
    query: str,
    mode: str = "hybrid",
    limit: int = 10,
    include_inferred: bool = True,
    metadata_filters: dict | None = None,
    embedding_service: EmbeddingService | None = None,
    qdrant_service: QdrantService | None = None,
) -> dict:
    """Combine Qdrant vector retrieval with knowledge graph expansion and relationship facts."""
    vector_hits = search_project_knowledge(
        user=user,
        project_id=project_id,
        query=query,
        mode=mode,
        limit=limit,
        metadata_filters=metadata_filters,
        embedding_service=embedding_service,
        qdrant_service=qdrant_service,
    )
    seed_chunk_ids = [
        str((hit.get("payload") or {}).get("chunk_id") or hit.get("id") or "")
        for hit in vector_hits
    ]
    graph_context = retrieve_graph_context_for_query(
        user=user,
        project_id=project_id,
        query=query,
        seed_chunk_ids=seed_chunk_ids,
        include_inferred=include_inferred,
    )
    graph_neighbor_chunks = fetch_authorized_chunks_by_ids(
        user=user,
        project_id=project_id,
        chunk_ids=graph_context["neighbor_chunk_ids"][: max(2, limit // 2)],
    )
    return {
        "vector_results": vector_hits,
        "graph_neighbor_chunks": graph_neighbor_chunks,
        "graph_context": graph_context,
    }
