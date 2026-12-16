"""Comprehensive unit tests for the Phase 5 canonical document & chunking engine."""

import pytest

from core.chunking.config import ChunkingConfig
from core.chunking.interfaces import BaseChunkingStrategy
from core.chunking.models import (
    CanonicalChunk,
    CanonicalDocument,
    ChunkValidationError,
    canonical_document_from_parse_result,
    compute_content_hash,
    validate_chunks,
)
from core.chunking.pipeline import build_default_chunking_router, chunk_canonical_document
from core.chunking.tokenizer import TokenCounter
from core.parsing.pipeline import parse_source_content


def _build_code_doc(
    *,
    doc_id: str = "doc-1",
    project_id: str = "proj-1",
    file_path: str = "src/service.py",
    source: str,
    commit_sha: str = "sha-abc123",
) -> CanonicalDocument:
    parse_result = parse_source_content(
        document_id=doc_id,
        file_path=file_path,
        raw_bytes=source.encode("utf-8"),
        source_metadata={"source_commit_sha": commit_sha},
    )
    return canonical_document_from_parse_result(
        parse_result,
        project_id=project_id,
        organization_id="org-1",
        repository_id="repo-1",
        content=source,
        source_commit_sha=commit_sha,
    )


def test_code_boundary_preservation_parent_child_and_metadata():
    source = (
        "import os\n"
        "from typing import Optional\n"
        "\n"
        "API_VERSION = 'v1'\n"
        "DEFAULT_TIMEOUT = 30\n"
        "\n"
        "class AuthService:\n"
        "    \"\"\"Handles user authentication.\"\"\"\n"
        "\n"
        "    class TokenHelper:\n"
        "        def verify(self, token: str) -> bool:\n"
        "            return bool(token)\n"
        "\n"
        "    def login(self, email: str) -> Optional[str]:\n"
        "        return email\n"
        "\n"
        "def standalone_ping() -> str:\n"
        "    return 'pong'\n"
    )
    doc = _build_code_doc(source=source)
    chunks = chunk_canonical_document(doc)

    assert len(chunks) >= 5
    by_qname = {c.metadata.get("qualified_name"): c for c in chunks}

    auth_ctx = by_qname["AuthService"]
    helper_ctx = by_qname["AuthService.TokenHelper"]
    verify_chunk = by_qname["AuthService.TokenHelper.verify"]
    login_chunk = by_qname["AuthService.login"]
    ping_chunk = by_qname["standalone_ping"]

    # Parent-child context linking
    assert auth_ctx.parent_chunk_id is None
    assert helper_ctx.parent_chunk_id == auth_ctx.chunk_id
    assert verify_chunk.parent_chunk_id == helper_ctx.chunk_id
    assert login_chunk.parent_chunk_id == auth_ctx.chunk_id
    assert ping_chunk.parent_chunk_id is None

    # Metadata & source line accuracy
    assert login_chunk.metadata["symbol_kind"] == "method"
    assert login_chunk.metadata["parent_symbol"] == "AuthService"
    assert login_chunk.metadata["imports"] == ["os", "typing"]
    assert login_chunk.metadata["language"] == "python"
    assert login_chunk.source_location == {
        "file_path": "src/service.py",
        "start_line": 14,
        "end_line": 15,
        "source_commit_sha": "sha-abc123",
    }
    assert "def login(self, email: str)" in login_chunk.content

    # Grouped small declarations retain individual symbol metadata
    grouped = by_qname["API_VERSION,DEFAULT_TIMEOUT"]
    assert grouped.metadata["chunk_role"] == "grouped_declarations"
    assert [s["name"] for s in grouped.metadata["grouped_symbols"]] == [
        "API_VERSION",
        "DEFAULT_TIMEOUT",
    ]
    assert grouped.source_location["start_line"] == 4
    assert grouped.source_location["end_line"] == 5

    # Canonical output keys match specification
    as_dict = login_chunk.to_dict()
    assert set(as_dict.keys()) == {
        "chunk_id",
        "document_id",
        "project_id",
        "content",
        "document_type",
        "metadata",
        "parent_chunk_id",
        "source_location",
        "content_hash",
        "chunk_version",
    }


def test_large_function_split_along_structural_boundaries():
    body_blocks = []
    for i in range(12):
        body_blocks.append(
            f"    if step == {i}:\n"
            f"        value_{i} = process_item(payload, index={i}, mode='strict')\n"
            f"        results.append(value_{i})\n"
        )
    source = "def huge_pipeline(payload, step):\n    results = []\n\n" + "\n".join(body_blocks) + "\n    return results\n"

    config = ChunkingConfig(target_tokens=60, max_tokens=90, overlap_tokens=15, chunk_version="1.0.0")
    doc = _build_code_doc(source=source)
    chunks = chunk_canonical_document(doc, config=config)

    parent_ctx = [c for c in chunks if c.metadata.get("chunk_role") == "parent_context"]
    parts = [c for c in chunks if c.metadata.get("chunk_role") == "symbol_part"]

    assert len(parent_ctx) == 1
    assert len(parts) >= 2
    counter = TokenCounter()
    for idx, part in enumerate(parts, start=1):
        assert part.parent_chunk_id == parent_ctx[0].chunk_id
        assert part.metadata["part_index"] == idx
        assert part.metadata["total_parts"] == len(parts)
        assert counter.count_tokens(part.content) <= config.max_tokens + 25
        assert part.source_location["start_line"] >= 1
        assert part.source_location["end_line"] >= part.source_location["start_line"]


def test_empty_documents_duplicate_content_and_stable_chunk_ids():
    empty_doc = _build_code_doc(source="   \n\n")
    assert chunk_canonical_document(empty_doc) == []

    dup_source = (
        "def alpha():\n"
        "    return 42\n\n"
        "def beta():\n"
        "    return 42\n"
    )
    doc1 = _build_code_doc(source=dup_source)
    doc2 = _build_code_doc(source=dup_source)

    chunks1 = chunk_canonical_document(doc1)
    chunks2 = chunk_canonical_document(doc2)

    assert len(chunks1) == 2
    assert chunks1[0].chunk_id != chunks1[1].chunk_id
    assert [c.chunk_id for c in chunks1] == [c.chunk_id for c in chunks2]
    assert [c.content_hash for c in chunks1] == [c.content_hash for c in chunks2]


def test_unsupported_language_fallback_and_router_extensibility():
    go_source = (
        "package main\n\n"
        "func StartServer() {\n"
        "    println(\"starting\")\n"
        "}\n\n"
        "func StopServer() {\n"
        "    println(\"stopping\")\n"
        "}\n"
    )
    go_doc = _build_code_doc(file_path="cmd/server.go", source=go_source)
    go_chunks = chunk_canonical_document(go_doc)

    assert len(go_chunks) >= 1
    assert go_chunks[0].metadata["chunker"] == "generic_fallback_chunker"
    assert go_chunks[0].metadata["language"] == "go"
    assert go_chunks[0].source_location["start_line"] == 1

    # Verify future document types (e.g. jira_issue, documentation) plug cleanly into the router
    class StubJiraChunker(BaseChunkingStrategy):
        name = "stub_jira_chunker"
        supported_document_types = ("jira_issue",)

        def chunk(self, document, *, config, token_counter):
            h = compute_content_hash(document.content)
            return [
                CanonicalChunk(
                    chunk_id="chk_jira_1",
                    document_id=document.document_id,
                    project_id=document.project_id,
                    content=document.content,
                    document_type=document.document_type,
                    metadata={"chunker": self.name},
                    parent_chunk_id=None,
                    source_location={"file_path": document.file_path, "start_line": 1, "end_line": 1},
                    content_hash=h,
                    chunk_version=config.chunk_version,
                )
            ]

    router = build_default_chunking_router()
    router.register_strategy(StubJiraChunker())
    jira_doc = CanonicalDocument(
        document_id="jira-101",
        project_id="proj-1",
        organization_id="org-1",
        repository_id="jira-conn",
        file_path="jira://PROJ-101",
        language="text",
        document_type="jira_issue",
        content="PROJ-101: Fix OAuth state mismatch.",
    )
    jira_chunks = router.chunk_document(jira_doc)
    assert len(jira_chunks) == 1
    assert jira_chunks[0].metadata["chunker"] == "stub_jira_chunker"


def test_chunk_validation_rejects_corrupted_hashes_lines_and_broken_parents():
    bad_hash_chunk = CanonicalChunk(
        chunk_id="chk_1",
        document_id="doc-1",
        project_id="proj-1",
        content="valid text",
        document_type="code",
        metadata={},
        parent_chunk_id=None,
        source_location={"file_path": "a.py", "start_line": 1, "end_line": 1},
        content_hash="wrong_hash",
        chunk_version="1.0.0",
    )
    with pytest.raises(ChunkValidationError):
        validate_chunks([bad_hash_chunk])

    good_text = "def ok(): pass"
    missing_parent_chunk = CanonicalChunk(
        chunk_id="chk_2",
        document_id="doc-1",
        project_id="proj-1",
        content=good_text,
        document_type="code",
        metadata={},
        parent_chunk_id="chk_missing",
        source_location={"file_path": "a.py", "start_line": 1, "end_line": 1},
        content_hash=compute_content_hash(good_text),
        chunk_version="1.0.0",
    )
    with pytest.raises(ChunkValidationError):
        validate_chunks([missing_parent_chunk])


def test_oversized_java_enum_and_single_long_line_enforces_max_chars():
    # Regression test mirroring ErrorCode.java (huge container preamble > 32000 chars before method)
    enum_entries = ",\n".join(
        f'    E{i}("Validation failure description number {i} for entity attribute check")'
        for i in range(600)
    )
    java_src = (
        "package org.example;\n\n"
        "public enum ErrorCode {\n"
        f"{enum_entries};\n\n"
        "    private final String message;\n"
        "    ErrorCode(String message) { this.message = message; }\n"
        "    public String getMessage() { return message; }\n"
        "}\n"
    )
    assert len(java_src) > 40000

    config = ChunkingConfig(max_chars=8000)
    java_doc = _build_code_doc(source=java_src, file_path="src/ErrorCode.java")
    java_chunks = chunk_canonical_document(java_doc, config=config)
    assert len(java_chunks) >= 5
    assert all(len(c.content) <= 8000 for c in java_chunks)

    # Single-line 40,000-char payload also respects max_chars cleanly
    single_line_doc = _build_code_doc(
        source="const DATA = '" + ("A" * 40000) + "';\n",
        file_path="src/huge.js",
    )
    js_chunks = chunk_canonical_document(single_line_doc, config=config)
    assert len(js_chunks) >= 5
    assert all(len(c.content) <= 8000 for c in js_chunks)


def test_java_class_parent_context_preserves_field_types():
    java_src = (
        "package org.hisp.dhis.dashboard;\n\n"
        "public class Dashboard {\n"
        "  private Layout layout;\n"
        "  private List<String> allowedFilters;\n"
        "  private EmbeddedDashboard embedded;\n"
        "  public Dashboard(String name) {}\n"
        "  public Layout getLayout() { return layout; }\n"
        "}\n"
    )
    doc = _build_code_doc(source=java_src, file_path="Dashboard.java")
    chunks = chunk_canonical_document(doc)
    parent_ctx = next(c for c in chunks if c.metadata.get("chunk_role") == "parent_context")
    assert "private Layout layout;" in parent_ctx.content
    assert "private List<String> allowedFilters;" in parent_ctx.content
    assert "private EmbeddedDashboard embedded;" in parent_ctx.content
