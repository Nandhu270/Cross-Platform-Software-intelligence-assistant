"""Collect real baseline measurements across all application stages for Phase 10 evaluation."""

from contextlib import contextmanager
import json
import os
import sys
import tempfile
import time
import tracemalloc
import uuid
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.contrib.auth import get_user_model  # noqa: E402
from django.db import connection, reset_queries  # noqa: E402
from django.test.utils import CaptureQueriesContext, override_settings  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.assistant.services.rag_service import get_configured_llm_provider  # noqa: E402
from apps.ingestion.models import FileProcessingStatus, Repository, RepositoryProvider, SourceFile  # noqa: E402
from apps.knowledge_base.services.chunking_service import chunk_repository_documents  # noqa: E402
from apps.knowledge_base.services.embedding_service import get_embedding_service  # noqa: E402
from apps.knowledge_base.services.qdrant_service import VectorChunkRecord, get_qdrant_service  # noqa: E402
from apps.knowledge_graph.services.graph_builder import build_project_knowledge_graph  # noqa: E402
from apps.knowledge_graph.services.graph_retrieval_service import retrieve_graph_context_for_query  # noqa: E402
from apps.operations.services.monitoring_service import METRICS_COLLECTOR  # noqa: E402
from apps.organizations.models import Membership, Organization, OrganizationRole  # noqa: E402
from apps.parsing.services.parsing_service import parse_repository_documents  # noqa: E402
from apps.projects.models import Project  # noqa: E402
from core.rag.llm_interface import LLMMessage  # noqa: E402
from core.storage.local import LocalStorageBackend  # noqa: E402

User = get_user_model()


def _sample_repo_files() -> list[tuple[str, bytes]]:
    return [
        (
            "src/auth/tokens.py",
            b"def verify_jwt(token):\n    return {'sub': token}\n\ndef require_auth(token):\n    return verify_jwt(token)\n",
        ),
        (
            "src/orders/checkout.py",
            b"from src.auth.tokens import require_auth\n\nclass CheckoutService:\n    def create_order(self, token, sku):\n        require_auth(token)\n        return {'sku': sku, 'status': 'created'}\n",
        ),
        (
            "web/client.js",
            b"import { postJson } from './http';\nexport function submitOrder(sku) {\n  return postJson('/orders', { sku });\n}\n",
        ),
        (
            "docs/architecture.md",
            b"# Orders Platform\n\n`src/orders/checkout.py` handles order creation after JWT checks.\n",
        ),
        (
            "api/openapi.yaml",
            b"openapi: 3.0.3\ninfo:\n  title: Orders API\n  version: 1.0.0\npaths:\n  /orders:\n    post:\n      operationId: createOrder\n      responses:\n        '201':\n          description: Created\n",
        ),
        (
            "tests/test_checkout.py",
            b"from src.orders.checkout import CheckoutService\n\ndef test_create_order():\n    assert CheckoutService().create_order('tok', 'sku1')['status'] == 'created'\n",
        ),
    ]


@contextmanager
def _measure_db_queries():
    stats = {"count": 0, "sql_ms": 0.0}

    def wrapper(execute, sql, params, many, context):
        t0 = time.perf_counter()
        try:
            return execute(sql, params, many, context)
        finally:
            stats["count"] += 1
            stats["sql_ms"] += (time.perf_counter() - t0) * 1000.0

    with connection.execute_wrapper(wrapper):
        yield stats


def run_benchmark(*, include_external: bool = True) -> dict:
    return _run_benchmark_inner(include_external=include_external)


def _run_benchmark_inner(*, include_external: bool = True) -> dict:
    report: dict = {"database_engine": connection.settings_dict.get("ENGINE", "")}

    uid = uuid.uuid4().hex[:8]
    user = User.objects.create_user(
        email=f"bench_{uid}@example.com",
        password="BenchPassword!123",
        full_name="Benchmark Runner",
    )
    org = Organization.objects.create(name=f"Bench Org {uid}", slug=f"bench-org-{uid}", owner=user)
    Membership.objects.create(organization=org, user=user, role=OrganizationRole.OWNER)
    project = Project.objects.create(organization=org, name=f"Bench Project {uid}", created_by=user)
    repo = Repository.objects.create(
        project=project,
        connected_by=user,
        provider=RepositoryProvider.GITHUB,
        repository_url=f"https://github.com/bench/{uid}",
        repository_identifier=f"bench/{uid}",
        default_branch="main",
        latest_commit_sha=f"benchsha{uid}",
    )

    sample_files = _sample_repo_files()
    try:
        with tempfile.TemporaryDirectory() as tmp_dir:
            storage = LocalStorageBackend(Path(tmp_dir))
            tracemalloc.start()

            # 1. Ingestion + storage persistence benchmark on real MySQL DB
            with _measure_db_queries() as q_ingest:
                t0 = time.perf_counter()
                for fpath, raw in sample_files:
                    key = f"repositories/{repo.id}/{fpath}"
                    storage.save(key, raw)
                    import hashlib
                    from core.ingestion.filters import detect_language

                    SourceFile.objects.create(
                        repository=repo,
                        file_path=fpath,
                        file_name=Path(fpath).name,
                        extension=Path(fpath).suffix,
                        detected_language=detect_language(fpath),
                        content_hash=hashlib.sha256(raw).hexdigest(),
                        file_size=len(raw),
                        storage_key=key,
                        source_commit_sha=repo.latest_commit_sha,
                        processing_status=FileProcessingStatus.STORED,
                    )
                ingest_ms = (time.perf_counter() - t0) * 1000.0

            # 2. Parsing time (cold & incremental)
            with _measure_db_queries() as q_parse:
                t0 = time.perf_counter()
                parsed_docs = parse_repository_documents(
                    user=user, repository_id=repo.id, storage=storage
                )
                parse_cold_ms = (time.perf_counter() - t0) * 1000.0

            t0 = time.perf_counter()
            parse_repository_documents(user=user, repository_id=repo.id, storage=storage)
            parse_inc_ms = (time.perf_counter() - t0) * 1000.0

            # 3. Chunk generation time (cold & incremental)
            with _measure_db_queries() as q_chunk:
                t0 = time.perf_counter()
                chunks = chunk_repository_documents(
                    user=user, repository_id=repo.id, storage=storage
                )
                chunk_cold_ms = (time.perf_counter() - t0) * 1000.0

            t0 = time.perf_counter()
            chunk_repository_documents(user=user, repository_id=repo.id, storage=storage)
            chunk_inc_ms = (time.perf_counter() - t0) * 1000.0

            # 4. Graph build time
            with _measure_db_queries() as q_graph:
                t0 = time.perf_counter()
                graph_summary = build_project_knowledge_graph(
                    user=user, project_id=project.id, storage=storage
                )
                graph_ms = (time.perf_counter() - t0) * 1000.0

            current_mem, peak_mem = tracemalloc.get_traced_memory()
            tracemalloc.stop()

            embed_batch_ms = None
            embed_query_ms = None
            qdrant_upsert_ms = None
            qdrant_search_ms = None
            llm_ms = None
            llm_model = ""
            llm_tokens = 0
            hits = []

            if include_external:
                # 5. Live Cloudflare BGE-M3 embedding batch (1 API call for all chunks)
                embedder = get_embedding_service()
                t0 = time.perf_counter()
                embeddings = embedder.embed_documents([c.content for c in chunks])
                embed_batch_ms = (time.perf_counter() - t0) * 1000.0

                t0 = time.perf_counter()
                q_emb = embedder.embed_query("How does CheckoutService check JWT authentication?")
                embed_query_ms = (time.perf_counter() - t0) * 1000.0

                # 6. Live Qdrant Cloud upsert, search, and cleanup (scoped to ephemeral bench tenant)
                qdrant = get_qdrant_service()
                records = [
                    VectorChunkRecord(
                        tenant_id=str(org.id),
                        project_id=str(project.id),
                        chunk_id=c.chunk_id,
                        dense_vector=emb.dense,
                        sparse_vector=emb.sparse,
                        source_type="benchmark",
                        language=c.language,
                        file_path=c.file_path,
                        extra_payload={
                            "document_id": str(c.parsed_document.source_file_id),
                            "repository_id": str(repo.id),
                            "document_type": c.document_type,
                            "start_line": c.start_line,
                            "end_line": c.end_line,
                            "content": c.content,
                        },
                    )
                    for c, emb in zip(chunks, embeddings, strict=True)
                ]
                t0 = time.perf_counter()
                qdrant.upsert_chunks(records)
                qdrant_upsert_ms = (time.perf_counter() - t0) * 1000.0

                t0 = time.perf_counter()
                hits = qdrant.search_hybrid(
                    tenant_id=str(org.id),
                    project_id=str(project.id),
                    query_dense=q_emb.dense,
                    query_sparse=q_emb.sparse,
                    limit=5,
                )
                qdrant_search_ms = (time.perf_counter() - t0) * 1000.0

                qdrant.delete_chunks(
                    tenant_id=str(org.id),
                    project_id=str(project.id),
                    chunk_ids=[c.chunk_id for c in chunks],
                )

                # 7. Live Groq LLM latency (1 minimal completion request)
                llm = get_configured_llm_provider()
                t0 = time.perf_counter()
                llm_resp = llm.generate(
                    messages=[
                        LLMMessage(
                            role="user",
                            content="Respond concisely: verify_jwt is called by CheckoutService.",
                        )
                    ],
                    max_tokens=512,
                )
                llm_ms = (time.perf_counter() - t0) * 1000.0
                llm_model = llm_resp.model
                llm_tokens = llm_resp.usage.total_tokens

            # Graph retrieval latency on MySQL
            with _measure_db_queries() as q_graph_ret:
                t0 = time.perf_counter()
                graph_ctx = retrieve_graph_context_for_query(
                    user=user,
                    project_id=project.id,
                    query="CheckoutService create_order",
                    seed_chunk_ids=[h["payload"]["chunk_id"] for h in hits if h.get("payload")],
                )
                graph_retrieval_ms = (time.perf_counter() - t0) * 1000.0

            # 8. HTTP API error & latency check via APIClient + METRICS_COLLECTOR
            METRICS_COLLECTOR.reset()
            client = APIClient(HTTP_HOST="localhost")
            client.get("/api/ops/health/")
            client.force_authenticate(user=user)
            client.get("/api/ops/readiness/")
            client.get(f"/api/projects/{project.id}/")
            client.get(f"/api/projects/{uuid.uuid4()}/")  # intentional 404
            metrics_snap = METRICS_COLLECTOR.snapshot()

            report.update(
                {
                    "sample_files": len(sample_files),
                    "parsed_docs": len(parsed_docs),
                    "chunks_count": len(chunks),
                    "graph_entities": graph_summary["entities_count"],
                    "graph_relationships": graph_summary["relationships_count"],
                    "timings_ms": {
                        "ingestion_and_storage": round(ingest_ms, 2),
                        "parsing_cold": round(parse_cold_ms, 2),
                        "parsing_incremental": round(parse_inc_ms, 2),
                        "chunking_cold": round(chunk_cold_ms, 2),
                        "chunking_incremental": round(chunk_inc_ms, 2),
                        "graph_build": round(graph_ms, 2),
                        "embedding_batch_cloudflare": round(embed_batch_ms, 2) if embed_batch_ms is not None else None,
                        "embedding_query_cloudflare": round(embed_query_ms, 2) if embed_query_ms is not None else None,
                        "qdrant_upsert": round(qdrant_upsert_ms, 2) if qdrant_upsert_ms is not None else None,
                        "qdrant_hybrid_search": round(qdrant_search_ms, 2) if qdrant_search_ms is not None else None,
                        "graph_retrieval": round(graph_retrieval_ms, 2),
                        "groq_llm_completion": round(llm_ms, 2) if llm_ms is not None else None,
                    },
                    "memory": {
                        "current_kb": round(current_mem / 1024.0, 2),
                        "peak_pipeline_kb": round(peak_mem / 1024.0, 2),
                    },
                    "database_queries": {
                        "ingestion": {"count": q_ingest["count"], "sql_ms": round(q_ingest["sql_ms"], 2)},
                        "parsing": {"count": q_parse["count"], "sql_ms": round(q_parse["sql_ms"], 2)},
                        "chunking": {"count": q_chunk["count"], "sql_ms": round(q_chunk["sql_ms"], 2)},
                        "graph_build": {"count": q_graph["count"], "sql_ms": round(q_graph["sql_ms"], 2)},
                        "graph_retrieval": {"count": q_graph_ret["count"], "sql_ms": round(q_graph_ret["sql_ms"], 2)},
                    },
                    "llm_sample": {
                        "model": llm_model,
                        "total_tokens": llm_tokens,
                    },
                    "search_hits_returned": len(hits),
                    "graph_edges_retrieved": len(graph_ctx["verified_relationships"])
                    + len(graph_ctx["inferred_relationships"]),
                    "http_metrics": metrics_snap,
                }
            )
    finally:
        # Remove temporary benchmark records from MySQL cleanly
        project.delete()
        org.delete()
        user.delete()

    return report


if __name__ == "__main__":
    local_only = "--local-only" in sys.argv
    print(json.dumps(run_benchmark(include_external=not local_only), indent=2))
