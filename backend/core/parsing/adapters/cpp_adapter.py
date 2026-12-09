"""C++ Tree-sitter parser adapter."""

import tree_sitter
import tree_sitter_cpp

from core.parsing.models import ParsedImport, ParsedSymbol
from core.parsing.treesitter_adapter import BaseTreeSitterParser


class CppTreeSitterParser(BaseTreeSitterParser):
    """Extracts C++ includes, namespaces, classes, structs, enums, functions, and methods."""

    supported_languages = ("cpp",)

    def __init__(self):
        super().__init__(
            tree_sitter_cpp.language(),
            parser_name="tree_sitter_cpp",
            parser_version="1.0.0",
        )

    def _find_declarator_name(
        self, node: tree_sitter.Node, source_bytes: bytes
    ) -> str | None:
        if node.type in {"identifier", "field_identifier", "type_identifier", "destructor_name"}:
            return self.node_text(node, source_bytes).strip()
        if node.type == "qualified_identifier":
            return self.node_text(node, source_bytes).strip()
        declarator = node.child_by_field_name("declarator")
        if declarator is not None:
            return self._find_declarator_name(declarator, source_bytes)
        for child in node.children:
            if child.type in {
                "function_declarator",
                "pointer_declarator",
                "reference_declarator",
                "qualified_identifier",
                "identifier",
                "field_identifier",
            }:
                found = self._find_declarator_name(child, source_bytes)
                if found:
                    return found
        return None

    def extract(
        self, root_node: tree_sitter.Node, source_bytes: bytes
    ) -> tuple[list[ParsedSymbol], list[ParsedImport]]:
        symbols: list[ParsedSymbol] = []
        imports: list[ParsedImport] = []

        def _visit(
            node: tree_sitter.Node,
            scope_stack: list[tuple[str, str]],
            extra_mods: list[str] | None = None,
        ) -> None:
            active_mods = list(extra_mods or [])
            parent_qname = scope_stack[-1][1] if scope_stack else None
            parent_kind = scope_stack[-1][0] if scope_stack else None

            if node.type == "preproc_include":
                s_line, e_line, _, _ = self.line_span(node)
                path_node = node.child_by_field_name("path")
                inc = (
                    self.node_text(path_node, source_bytes).strip().strip('<>"')
                    if path_node
                    else ""
                )
                if inc:
                    imports.append(
                        ParsedImport(
                            module=inc,
                            names=[],
                            kind="include",
                            start_line=s_line,
                            end_line=e_line,
                        )
                    )
                return

            if node.type == "template_declaration":
                mods = [*active_mods, "template"]
                for child in node.children:
                    if child.type in {
                        "class_specifier",
                        "struct_specifier",
                        "function_definition",
                        "declaration",
                        "field_declaration",
                    }:
                        _visit(child, scope_stack, extra_mods=mods)
                return

            if node.type == "namespace_definition":
                name_node = node.child_by_field_name("name")
                ns_name = (
                    self.node_text(name_node, source_bytes).strip()
                    if name_node
                    else "(anonymous)"
                )
                qname = f"{parent_qname}::{ns_name}" if parent_qname else ns_name
                s_line, e_line, s_col, e_col = self.line_span(node)
                symbols.append(
                    ParsedSymbol(
                        name=ns_name,
                        kind="namespace",
                        qualified_name=qname,
                        start_line=s_line,
                        end_line=e_line,
                        start_col=s_col,
                        end_col=e_col,
                        parent=parent_qname,
                        signature=self.first_line_signature(node, source_bytes),
                        modifiers=active_mods,
                    )
                )
                body = node.child_by_field_name("body")
                if body:
                    next_scope = [*scope_stack, ("namespace", qname)]
                    for child in body.children:
                        _visit(child, next_scope)
                return

            if node.type in {"class_specifier", "struct_specifier"}:
                body = node.child_by_field_name("body")
                name_node = node.child_by_field_name("name")
                if body is None:
                    return
                type_name = (
                    self.node_text(name_node, source_bytes).strip()
                    if name_node
                    else "(anonymous)"
                )
                kind = "class" if node.type == "class_specifier" else "struct"
                qname = f"{parent_qname}::{type_name}" if parent_qname else type_name
                s_line, e_line, s_col, e_col = self.line_span(node)
                symbols.append(
                    ParsedSymbol(
                        name=type_name,
                        kind=kind,
                        qualified_name=qname,
                        start_line=s_line,
                        end_line=e_line,
                        start_col=s_col,
                        end_col=e_col,
                        parent=parent_qname,
                        signature=self.first_line_signature(node, source_bytes),
                        modifiers=active_mods,
                    )
                )
                next_scope = [*scope_stack, (kind, qname)]
                for child in body.children:
                    _visit(child, next_scope)
                return

            if node.type == "enum_specifier":
                body = node.child_by_field_name("body")
                name_node = node.child_by_field_name("name")
                if body is not None and name_node is not None:
                    enum_name = self.node_text(name_node, source_bytes).strip()
                    qname = f"{parent_qname}::{enum_name}" if parent_qname else enum_name
                    s_line, e_line, s_col, e_col = self.line_span(node)
                    symbols.append(
                        ParsedSymbol(
                            name=enum_name,
                            kind="enum",
                            qualified_name=qname,
                            start_line=s_line,
                            end_line=e_line,
                            start_col=s_col,
                            end_col=e_col,
                            parent=parent_qname,
                            signature=self.first_line_signature(node, source_bytes),
                            modifiers=active_mods,
                        )
                    )
                return

            if node.type == "function_definition":
                decl = node.child_by_field_name("declarator")
                raw_name = self._find_declarator_name(decl, source_bytes) if decl else None
                if raw_name:
                    is_member = parent_kind in {"class", "struct"} or "::" in raw_name
                    short_name = raw_name.split("::")[-1]
                    if parent_qname and "::" not in raw_name:
                        qname = f"{parent_qname}::{raw_name}"
                    else:
                        qname = raw_name
                    s_line, e_line, s_col, e_col = self.line_span(node)
                    symbols.append(
                        ParsedSymbol(
                            name=short_name,
                            kind="method" if is_member else "function",
                            qualified_name=qname,
                            start_line=s_line,
                            end_line=e_line,
                            start_col=s_col,
                            end_col=e_col,
                            parent=parent_qname,
                            signature=self.first_line_signature(node, source_bytes),
                            modifiers=active_mods,
                        )
                    )
                return

            if node.type in {"declaration", "field_declaration"}:
                has_fn_decl = any(c.type == "function_declarator" for c in node.children)
                if has_fn_decl:
                    raw_name = self._find_declarator_name(node, source_bytes)
                    if raw_name:
                        is_member = parent_kind in {"class", "struct"} or "::" in raw_name
                        short_name = raw_name.split("::")[-1]
                        qname = (
                            f"{parent_qname}::{raw_name}"
                            if parent_qname and "::" not in raw_name
                            else raw_name
                        )
                        s_line, e_line, s_col, e_col = self.line_span(node)
                        symbols.append(
                            ParsedSymbol(
                                name=short_name,
                                kind="method" if is_member else "declaration",
                                qualified_name=qname,
                                start_line=s_line,
                                end_line=e_line,
                                start_col=s_col,
                                end_col=e_col,
                                parent=parent_qname,
                                signature=self.first_line_signature(node, source_bytes),
                                modifiers=active_mods,
                            )
                        )
                    return

                for child in node.children:
                    if child.type in {
                        "class_specifier",
                        "struct_specifier",
                        "enum_specifier",
                    }:
                        _visit(child, scope_stack, extra_mods=active_mods)
                return

            for child in node.children:
                if child.is_named:
                    _visit(child, scope_stack)

        _visit(root_node, [])
        return symbols, imports
