"""Comprehensive tests for the Phase 4 universal parsing engine."""

import pytest

from core.parsing.interfaces import BaseDocumentParser
from core.parsing.models import ParseResult, ParseValidationError, ParsedSymbol, validate_parse_result
from core.parsing.pipeline import build_default_parser_registry, parse_source_content


def test_python_nested_classes_nested_functions_imports_and_line_numbers():
    source = (
        "import os\n"
        "from typing import List as L\n"
        "\n"
        "MAX_RETRIES = 3\n"
        "\n"
        "class Outer:\n"
        "    class Inner:\n"
        "        @staticmethod\n"
        "        def compute(x):\n"
        "            def helper(v):\n"
        "                return v + 1\n"
        "            return helper(x)\n"
        "\n"
        "async def fetch_data():\n"
        "    return []\n"
    )
    res = parse_source_content(
        document_id="doc-py-1",
        file_path="src/service.py",
        raw_bytes=source.encode("utf-8"),
    )
    payload = res.to_dict()

    assert set(payload.keys()) == {
        "document_id",
        "file_path",
        "language",
        "document_type",
        "symbols",
        "imports",
        "source_metadata",
        "parser_name",
        "parser_version",
        "status",
        "errors",
    }
    assert res.status == "parsed"
    assert res.language == "python"
    assert res.document_type == "code"
    assert res.parser_name == "tree_sitter_python"
    assert res.source_metadata["semantic_analysis"] is False

    assert [(i.module, i.kind, i.start_line) for i in res.imports] == [
        ("os", "import", 1),
        ("typing", "from_import", 2),
    ]

    by_qname = {s.qualified_name: s for s in res.symbols}
    assert by_qname["MAX_RETRIES"].kind == "declaration"
    assert by_qname["MAX_RETRIES"].start_line == 4

    assert by_qname["Outer"].kind == "class"
    assert (by_qname["Outer"].start_line, by_qname["Outer"].end_line) == (6, 12)

    assert by_qname["Outer.Inner"].kind == "class"
    assert by_qname["Outer.Inner"].parent == "Outer"
    assert (by_qname["Outer.Inner"].start_line, by_qname["Outer.Inner"].end_line) == (7, 12)

    assert by_qname["Outer.Inner.compute"].kind == "method"
    assert "@staticmethod" in by_qname["Outer.Inner.compute"].modifiers
    assert (by_qname["Outer.Inner.compute"].start_line, by_qname["Outer.Inner.compute"].end_line) == (9, 12)

    assert by_qname["Outer.Inner.compute.helper"].kind == "function"
    assert (by_qname["Outer.Inner.compute.helper"].start_line, by_qname["Outer.Inner.compute.helper"].end_line) == (10, 11)

    assert by_qname["fetch_data"].kind == "function"
    assert "async" in by_qname["fetch_data"].modifiers
    assert (by_qname["fetch_data"].start_line, by_qname["fetch_data"].end_line) == (14, 15)


def test_javascript_imports_exports_classes_arrow_and_nested_functions():
    source = (
        "import React from 'react';\n"
        "const fs = require('fs');\n"
        "\n"
        "export class AuthClient {\n"
        "  async login(email) {\n"
        "    return email;\n"
        "  }\n"
        "}\n"
        "\n"
        "export function outerHandler(req) {\n"
        "  function innerCheck() {\n"
        "    return true;\n"
        "  }\n"
        "  return innerCheck();\n"
        "}\n"
        "\n"
        "export const buildUrl = (path) => `/api/${path}`;\n"
    )
    res = parse_source_content(
        document_id="doc-js-1",
        file_path="src/authClient.js",
        raw_bytes=source.encode("utf-8"),
    )

    assert res.status == "parsed"
    assert res.language == "javascript"
    assert res.parser_name == "tree_sitter_javascript"

    assert [(i.module, i.kind) for i in res.imports] == [
        ("react", "import"),
        ("fs", "require"),
    ]

    by_qname = {s.qualified_name: s for s in res.symbols}
    assert by_qname["AuthClient"].kind == "class"
    assert "export" in by_qname["AuthClient"].modifiers
    assert by_qname["AuthClient.login"].kind == "method"
    assert "async" in by_qname["AuthClient.login"].modifiers
    assert by_qname["outerHandler"].kind == "function"
    assert by_qname["outerHandler.innerCheck"].kind == "function"
    assert by_qname["buildUrl"].kind == "function"
    assert by_qname["buildUrl"].start_line == 17


def test_java_packages_interfaces_nested_classes_constructors_and_methods():
    source = (
        "package com.gridlink.core;\n"
        "import java.util.List;\n"
        "\n"
        "public interface Indexer {\n"
        "    void indexAll(List<String> items);\n"
        "}\n"
        "\n"
        "public class RepositoryService implements Indexer {\n"
        "    private final int maxRetries = 3;\n"
        "    public RepositoryService() {}\n"
        "    public static class SyncResult {\n"
        "        public int count() { return 0; }\n"
        "    }\n"
        "    public void indexAll(List<String> items) {}\n"
        "}\n"
    )
    res = parse_source_content(
        document_id="doc-java-1",
        file_path="src/main/java/com/gridlink/core/RepositoryService.java",
        raw_bytes=source.encode("utf-8"),
    )

    assert res.status == "parsed"
    assert res.language == "java"
    assert res.parser_name == "tree_sitter_java"
    assert res.imports[0].module == "java.util.List"

    by_qname = {s.qualified_name: s for s in res.symbols}
    assert by_qname["com.gridlink.core"].kind == "module"
    assert by_qname["Indexer"].kind == "interface"
    assert by_qname["Indexer.indexAll"].kind == "method"
    assert by_qname["RepositoryService"].kind == "class"
    assert by_qname["RepositoryService.maxRetries"].kind == "declaration"
    assert "constructor" in by_qname["RepositoryService.RepositoryService"].modifiers
    assert by_qname["RepositoryService.SyncResult"].kind == "class"
    assert by_qname["RepositoryService.SyncResult.count"].kind == "method"


def test_cpp_includes_namespaces_structs_classes_templates_and_methods():
    source = (
        "#include <vector>\n"
        '#include "engine.hpp"\n'
        "\n"
        "namespace engine {\n"
        "struct ChunkMeta {\n"
        "    int start_line;\n"
        "};\n"
        "class Parser {\n"
        "public:\n"
        "    class Cursor {};\n"
        "    void parse();\n"
        "};\n"
        "template <typename T>\n"
        "T identity(T val) { return val; }\n"
        "}\n"
        "void engine::Parser::parse() {}\n"
    )
    res = parse_source_content(
        document_id="doc-cpp-1",
        file_path="src/engine.cpp",
        raw_bytes=source.encode("utf-8"),
    )

    assert res.status == "parsed"
    assert res.language == "cpp"
    assert res.parser_name == "tree_sitter_cpp"
    assert [(i.module, i.kind) for i in res.imports] == [
        ("vector", "include"),
        ("engine.hpp", "include"),
    ]

    by_qname = {s.qualified_name: s for s in res.symbols}
    assert by_qname["engine"].kind == "namespace"
    assert by_qname["engine::ChunkMeta"].kind == "struct"
    assert by_qname["engine::Parser"].kind == "class"
    assert by_qname["engine::Parser::Cursor"].kind == "class"
    assert by_qname["engine::Parser::parse"].kind == "method"
    assert by_qname["engine::identity"].kind == "function"
    assert "template" in by_qname["engine::identity"].modifiers


def test_syntax_errors_record_partial_status_and_error_lines():
    broken_python = (
        "def valid_func():\n"
        "    return 1\n"
        "\n"
        "def broken_func(:\n"
        "    return 2\n"
    )
    res = parse_source_content(
        document_id="doc-broken-1",
        file_path="src/broken.py",
        raw_bytes=broken_python.encode("utf-8"),
    )

    assert res.status == "partial"
    assert res.source_metadata["has_syntax_errors"] is True
    assert len(res.errors) >= 1
    assert any(err.line == 4 for err in res.errors)
    assert any(sym.name == "valid_func" for sym in res.symbols)


def test_empty_file_unsupported_language_and_large_file_handling():
    empty_res = parse_source_content(
        document_id="doc-empty",
        file_path="src/empty.py",
        raw_bytes=b"   \n\n",
    )
    assert empty_res.status == "empty"
    assert empty_res.symbols == []
    assert empty_res.errors == []

    go_source = "package main\n\nfunc Serve() {}\nstruct Config {}\n"
    go_res = parse_source_content(
        document_id="doc-go",
        file_path="cmd/server.go",
        raw_bytes=go_source.encode("utf-8"),
    )
    assert go_res.status == "fallback"
    assert go_res.language == "go"
    assert go_res.parser_name == "generic_fallback_parser"
    assert go_res.file_path == "cmd/server.go"
    assert any(s.name == "Serve" and s.start_line == 3 for s in go_res.symbols)

    md_res = parse_source_content(
        document_id="doc-md",
        file_path="README.md",
        raw_bytes=b"# Title\n\n## Architecture\nDetails here.\n",
    )
    assert md_res.status == "parsed"
    assert md_res.parser_name == "markdown_document_parser"
    assert md_res.document_type == "documentation"
    assert [(s.name, s.kind, s.start_line) for s in md_res.symbols] == [
        ("Title", "section", 1),
        ("Architecture", "section", 3),
    ]

    large_res = parse_source_content(
        document_id="doc-large",
        file_path="src/huge.py",
        raw_bytes=b"x = 1\n" * 100,
        max_file_size_bytes=50,
    )
    assert large_res.status == "skipped_large"
    assert len(large_res.errors) == 1


def test_primary_parser_crash_falls_back_without_discarding_file():
    registry = build_default_parser_registry()

    class _CrashingParser:
        name = "crashing_parser"
        version = "0.1.0"
        supported_languages = ("python",)
        supported_document_types = ("code",)

        def can_parse(self, *, language, document_type, file_path):
            return language == "python"

        def parse(self, **kwargs):
            raise RuntimeError("Simulated parser crash")

    registry._code_parsers.insert(0, _CrashingParser())
    res = parse_source_content(
        document_id="doc-crash",
        file_path="src/crash.py",
        raw_bytes=b"def ok():\n    pass\n",
        registry=registry,
    )
    assert res.status == "failed"
    assert res.parser_name == "generic_fallback_parser"
    assert any("Simulated parser crash" in err.message for err in res.errors)


def test_document_parser_interface_extensibility_and_result_validation():
    class StubMarkdownDocParser(BaseDocumentParser):
        name = "stub_markdown_parser"
        version = "1.0.0"
        supported_languages = ("markdown",)

        def parse(self, *, document_id, file_path, content, language, document_type, source_metadata=None):
            return ParseResult(
                document_id=document_id,
                file_path=file_path,
                language=language,
                document_type=document_type,
                symbols=[
                    ParsedSymbol(
                        name="DocRoot",
                        kind="section",
                        qualified_name="DocRoot",
                        start_line=1,
                        end_line=1,
                    )
                ],
                parser_name=self.name,
                parser_version=self.version,
                status="parsed",
            )

    registry = build_default_parser_registry()
    registry.register_document_parser(StubMarkdownDocParser())
    res = parse_source_content(
        document_id="doc-ext",
        file_path="docs/guide.md",
        raw_bytes=b"# Guide\n",
        registry=registry,
    )
    assert res.parser_name == "stub_markdown_parser"
    assert res.status == "parsed"

    with pytest.raises(ParseValidationError):
        validate_parse_result(
            ParseResult(
                document_id="d1",
                file_path="a.py",
                language="python",
                document_type="code",
                symbols=[
                    ParsedSymbol(
                        name="bad",
                        kind="function",
                        qualified_name="bad",
                        start_line=10,
                        end_line=5,
                    )
                ],
                parser_name="p",
                parser_version="1.0",
                status="parsed",
            )
        )
