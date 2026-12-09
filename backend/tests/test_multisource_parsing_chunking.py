"""Phase 8 unit tests for multi-source parsers and specialized chunking strategies."""

import json

from core.chunking.models import canonical_document_from_parse_result
from core.chunking.pipeline import chunk_canonical_document
from core.parsing.pipeline import parse_source_content


def _build_real_pdf_bytes(
    pages_lines: list[list[str]],
    *,
    title: str = "System Architecture",
    author: str = "Platform Team",
) -> bytes:
    """Build valid multi-page PDF 1.4 bytes extractable by pypdf with real metadata."""
    objects: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    font_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    pages_placeholder_id = add_obj(b"")  # id = 2
    page_ids: list[int] = []

    for lines in pages_lines:
        stream_cmds = ["BT", "/F1 12 Tf", "50 750 Td"]
        for idx, line in enumerate(lines):
            escaped = (
                line.replace("\\", "\\\\")
                .replace("(", "\\(")
                .replace(")", "\\)")
            )
            if idx == 0:
                stream_cmds.append(f"({escaped}) Tj")
            else:
                stream_cmds.append(f"0 -18 Td ({escaped}) Tj")
        stream_cmds.append("ET")
        stream_bytes = "\n".join(stream_cmds).encode("latin-1")
        content_id = add_obj(
            b"<< /Length "
            + str(len(stream_bytes)).encode("ascii")
            + b" >>\nstream\n"
            + stream_bytes
            + b"\nendstream"
        )
        page_id = add_obj(
            f"<< /Type /Page /Parent {pages_placeholder_id} 0 R "
            f"/MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> "
            f"/Contents {content_id} 0 R >>".encode("ascii")
        )
        page_ids.append(page_id)

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[pages_placeholder_id - 1] = (
        f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")
    )
    catalog_id = add_obj(f"<< /Type /Catalog /Pages {pages_placeholder_id} 0 R >>".encode("ascii"))
    info_id = add_obj(f"<< /Title ({title}) /Author ({author}) >>".encode("ascii"))

    buf = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for idx, body in enumerate(objects, start=1):
        offsets.append(len(buf))
        buf.extend(f"{idx} 0 obj\n".encode("ascii"))
        buf.extend(body)
        buf.extend(b"\nendobj\n")

    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R /Info {info_id} 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(buf)


def _chunk_from_bytes(
    *,
    doc_id: str,
    file_path: str,
    raw_bytes: bytes,
    source_metadata: dict | None = None,
):
    parse_res = parse_source_content(
        document_id=doc_id,
        file_path=file_path,
        raw_bytes=raw_bytes,
        source_metadata=source_metadata,
    )
    text = (
        str(parse_res.source_metadata.get("extracted_text") or "")
        if parse_res.language == "pdf"
        else raw_bytes.decode("utf-8", errors="replace")
    )
    canonical = canonical_document_from_parse_result(
        parse_res,
        project_id="proj-1",
        organization_id="org-1",
        repository_id="repo-1",
        content=text,
        source_commit_sha="sha-phase8",
    )
    return parse_res, chunk_canonical_document(canonical)


def test_markdown_hierarchy_and_table_preservation():
    md = (
        "# Auth Service\n\n"
        "Overview paragraph linking to [RFC](https://example.com/rfc).\n\n"
        "## Token Validation\n\n"
        "| Claim | Required |\n"
        "| --- | --- |\n"
        "| sub | yes |\n"
        "| exp | yes |\n\n"
        "### Clock Skew\nAllow 30 seconds tolerance.\n"
    ).encode("utf-8")

    pr, chunks = _chunk_from_bytes(doc_id="doc-md", file_path="docs/auth.md", raw_bytes=md)
    assert pr.parser_name == "markdown_document_parser"
    assert pr.document_type == "documentation"
    assert len(pr.source_metadata["tables"]) == 1
    assert pr.source_metadata["tables"][0]["headers"] == ["Claim", "Required"]

    assert len(chunks) == 3
    assert chunks[1].metadata["headings"] == ["Auth Service", "Token Validation"]
    assert chunks[1].metadata["tables"][0]["rows"][0] == ["sub", "yes"]
    assert chunks[2].metadata["headings"] == ["Auth Service", "Token Validation", "Clock Skew"]


def test_html_documentation_extraction_strips_scripts_and_keeps_tables():
    html = (
        "<html><head><title>API Portal</title>"
        "<link rel='canonical' href='https://docs.example.com/api'>"
        "<script>alert('ignore me')</script></head>"
        "<body><h1>Authentication</h1><p>Use Bearer JWT headers.</p>"
        "<h2>Rate Limits</h2>"
        "<table><tr><th>Tier</th><th>RPM</th></tr><tr><td>Free</td><td>60</td></tr></table>"
        "</body></html>"
    ).encode("utf-8")

    pr, chunks = _chunk_from_bytes(doc_id="doc-html", file_path="docs/index.html", raw_bytes=html)
    assert pr.parser_name == "html_document_parser"
    assert pr.document_type == "documentation"
    assert pr.source_metadata["title"] == "API Portal"
    assert pr.source_metadata["source_url"] == "https://docs.example.com/api"
    assert len(chunks) == 2
    assert "alert('ignore me')" not in chunks[0].content
    assert chunks[1].metadata["headings"] == ["Authentication", "Rate Limits"]
    assert chunks[1].metadata["tables"][0]["headers"] == ["Tier", "RPM"]


def test_pdf_extraction_preserves_pages_headings_tables_and_metadata():
    pdf_bytes = _build_real_pdf_bytes(
        [
            ["1. Architecture Overview", "Module | Owner", "Auth | Security"],
            ["2. Deployment Guide", "Run migrations before starting workers."],
        ],
        title="Platform Spec",
        author="Ada Lovelace",
    )
    pr, chunks = _chunk_from_bytes(doc_id="doc-pdf", file_path="specs/platform.pdf", raw_bytes=pdf_bytes)
    assert pr.parser_name == "pdf_document_parser"
    assert pr.status == "parsed"
    assert pr.source_metadata["page_count"] == 2
    assert pr.source_metadata["title"] == "Platform Spec"
    assert pr.source_metadata["author"] == "Ada Lovelace"

    assert len(chunks) == 2
    assert chunks[0].metadata["page_number"] == 1
    assert "Architecture Overview" in chunks[0].content
    assert chunks[0].metadata["tables"][0]["headers"] == ["Module", "Owner"]
    assert chunks[1].metadata["page_number"] == 2
    assert "Deployment Guide" in chunks[1].content


def test_openapi_operation_and_shared_schema_reference_extraction():
    openapi_yaml = (
        "openapi: 3.0.3\n"
        "info:\n"
        "  title: Orders API\n"
        "  version: '2.1.0'\n"
        "servers:\n"
        "  - url: https://api.example.com\n"
        "paths:\n"
        "  /orders:\n"
        "    post:\n"
        "      operationId: createOrder\n"
        "      summary: Create a new order\n"
        "      security:\n"
        "        - bearerAuth: [orders:write]\n"
        "      requestBody:\n"
        "        content:\n"
        "          application/json:\n"
        "            schema:\n"
        "              $ref: '#/components/schemas/OrderCreate'\n"
        "      responses:\n"
        "        '201':\n"
        "          description: Created\n"
        "          content:\n"
        "            application/json:\n"
        "              schema:\n"
        "                $ref: '#/components/schemas/OrderRecord'\n"
        "components:\n"
        "  schemas:\n"
        "    OrderCreate:\n"
        "      type: object\n"
        "      properties:\n"
        "        sku:\n"
        "          type: string\n"
        "    OrderRecord:\n"
        "      type: object\n"
        "      properties:\n"
        "        id:\n"
        "          type: string\n"
    ).encode("utf-8")

    pr, chunks = _chunk_from_bytes(doc_id="doc-api", file_path="openapi/orders.yaml", raw_bytes=openapi_yaml)
    assert pr.parser_name == "openapi_document_parser"
    assert pr.document_type == "api_spec"

    op_chunks = [c for c in chunks if c.metadata["chunk_role"] == "api_operation"]
    schema_chunks = [c for c in chunks if c.metadata["chunk_role"] == "api_schema"]
    assert len(op_chunks) == 1
    assert len(schema_chunks) == 2

    op = op_chunks[0]
    assert op.metadata["api_path"] == "/orders"
    assert op.metadata["http_method"] == "POST"
    assert op.metadata["operation_id"] == "createOrder"
    assert set(op.metadata["referenced_schemas"]) == {"OrderCreate", "OrderRecord"}
    assert "sku" in json.dumps(op.metadata["request_schema"])
    assert "201" in op.metadata["response_schemas"]
    assert op.metadata["security"] == [{"bearerAuth": ["orders:write"]}]

    order_create_chunk = next(c for c in schema_chunks if c.metadata["schema_name"] == "OrderCreate")
    assert order_create_chunk.metadata["referenced_by_operations"] == ["POST /orders"]


def test_json_yaml_structured_parsing_and_malformed_error_handling():
    yaml_cfg = (
        "database:\n"
        "  host: mysql.internal\n"
        "  port: 3306\n"
        "services:\n"
        "  - name: auth\n"
        "    replicas: 2\n"
    ).encode("utf-8")
    pr, chunks = _chunk_from_bytes(doc_id="doc-yaml", file_path="deploy/config.yaml", raw_bytes=yaml_cfg)
    assert pr.parser_name == "json_yaml_document_parser"
    assert pr.document_type == "config"
    assert [c.metadata["key_path"] for c in chunks] == ["database", "services"]
    assert pr.source_metadata["tables"][0]["headers"] == ["name", "replicas"]

    bad_json = b'{"broken": [1, 2,'
    bad_pr = parse_source_content(document_id="doc-bad", file_path="bad.json", raw_bytes=bad_json)
    assert bad_pr.status == "partial"
    assert len(bad_pr.errors) == 1


def test_unsupported_binary_content_rejected_explicitly():
    res = parse_source_content(
        document_id="doc-bin",
        file_path="reports/budget.xlsx",
        raw_bytes=b"PK\x03\x04\x00\x00binary-spreadsheet",
    )
    assert res.status == "failed"
    assert any("Binary" in err.message for err in res.errors)
