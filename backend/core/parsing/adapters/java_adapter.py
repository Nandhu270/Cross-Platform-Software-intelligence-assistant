"""Java Tree-sitter parser adapter."""

import tree_sitter
import tree_sitter_java

from core.parsing.models import ParsedImport, ParsedSymbol
from core.parsing.treesitter_adapter import BaseTreeSitterParser


class JavaTreeSitterParser(BaseTreeSitterParser):
    """Extracts Java packages, imports, classes, interfaces, enums, methods, and constructors."""

    supported_languages = ("java",)

    def __init__(self):
        super().__init__(
            tree_sitter_java.language(),
            parser_name="tree_sitter_java",
            parser_version="1.0.0",
        )

    def _extract_modifiers(
        self, node: tree_sitter.Node, source_bytes: bytes
    ) -> list[str]:
        mods: list[str] = []
        for child in node.children:
            if child.type == "modifiers":
                mods.extend(self.node_text(child, source_bytes).split())
        return mods

    def extract(
        self, root_node: tree_sitter.Node, source_bytes: bytes
    ) -> tuple[list[ParsedSymbol], list[ParsedImport]]:
        symbols: list[ParsedSymbol] = []
        imports: list[ParsedImport] = []

        def _visit(node: tree_sitter.Node, scope_stack: list[str]) -> None:
            parent_qname = scope_stack[-1] if scope_stack else None

            if node.type == "package_declaration":
                for child in node.children:
                    if child.type in {"scoped_identifier", "identifier"}:
                        pkg = self.node_text(child, source_bytes).strip()
                        s_line, e_line, s_col, e_col = self.line_span(node)
                        symbols.append(
                            ParsedSymbol(
                                name=pkg,
                                kind="module",
                                qualified_name=pkg,
                                start_line=s_line,
                                end_line=e_line,
                                start_col=s_col,
                                end_col=e_col,
                                parent=None,
                                signature=self.first_line_signature(node, source_bytes),
                            )
                        )
                        break
                return

            if node.type == "import_declaration":
                s_line, e_line, _, _ = self.line_span(node)
                mod = ""
                for child in node.children:
                    if child.type in {"scoped_identifier", "identifier"}:
                        mod = self.node_text(child, source_bytes).strip()
                        break
                if mod:
                    has_wildcard = any(c.type == "asterisk" for c in node.children)
                    full_mod = f"{mod}.*" if has_wildcard else mod
                    imports.append(
                        ParsedImport(
                            module=full_mod,
                            names=[full_mod.split(".")[-1]],
                            kind="import",
                            start_line=s_line,
                            end_line=e_line,
                        )
                    )
                return

            type_kind_map = {
                "class_declaration": "class",
                "interface_declaration": "interface",
                "enum_declaration": "enum",
                "record_declaration": "class",
            }
            if node.type in type_kind_map:
                name_node = node.child_by_field_name("name")
                if name_node:
                    type_name = self.node_text(name_node, source_bytes).strip()
                    qname = f"{parent_qname}.{type_name}" if parent_qname else type_name
                    mods = self._extract_modifiers(node, source_bytes)
                    if node.type == "record_declaration":
                        mods.append("record")
                    s_line, e_line, s_col, e_col = self.line_span(node)
                    symbols.append(
                        ParsedSymbol(
                            name=type_name,
                            kind=type_kind_map[node.type],
                            qualified_name=qname,
                            start_line=s_line,
                            end_line=e_line,
                            start_col=s_col,
                            end_col=e_col,
                            parent=parent_qname,
                            signature=self.first_line_signature(node, source_bytes),
                            modifiers=mods,
                        )
                    )
                    body = node.child_by_field_name("body")
                    if body:
                        next_scope = [*scope_stack, qname]
                        for child in body.children:
                            _visit(child, next_scope)
                return

            if node.type in {"method_declaration", "constructor_declaration"}:
                name_node = node.child_by_field_name("name")
                if name_node:
                    method_name = self.node_text(name_node, source_bytes).strip()
                    qname = (
                        f"{parent_qname}.{method_name}" if parent_qname else method_name
                    )
                    mods = self._extract_modifiers(node, source_bytes)
                    if node.type == "constructor_declaration":
                        mods.append("constructor")
                    s_line, e_line, s_col, e_col = self.line_span(node)
                    symbols.append(
                        ParsedSymbol(
                            name=method_name,
                            kind="method",
                            qualified_name=qname,
                            start_line=s_line,
                            end_line=e_line,
                            start_col=s_col,
                            end_col=e_col,
                            parent=parent_qname,
                            signature=self.first_line_signature(node, source_bytes),
                            modifiers=mods,
                        )
                    )
                return

            if node.type in {"field_declaration", "constant_declaration"}:
                mods = self._extract_modifiers(node, source_bytes)
                s_line, e_line, s_col, e_col = self.line_span(node)
                for child in node.children:
                    if child.type == "variable_declarator":
                        var_name_node = child.child_by_field_name("name")
                        if var_name_node:
                            field_name = self.node_text(var_name_node, source_bytes).strip()
                            qname = (
                                f"{parent_qname}.{field_name}"
                                if parent_qname
                                else field_name
                            )
                            symbols.append(
                                ParsedSymbol(
                                    name=field_name,
                                    kind="declaration",
                                    qualified_name=qname,
                                    start_line=s_line,
                                    end_line=e_line,
                                    start_col=s_col,
                                    end_col=e_col,
                                    parent=parent_qname,
                                    signature=self.first_line_signature(
                                        node, source_bytes
                                    ),
                                    modifiers=mods,
                                )
                            )
                return

            for child in node.children:
                if child.is_named:
                    _visit(child, scope_stack)

        _visit(root_node, [])
        return symbols, imports
