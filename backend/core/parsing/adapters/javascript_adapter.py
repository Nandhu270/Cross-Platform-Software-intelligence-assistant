"""JavaScript Tree-sitter parser adapter."""

import tree_sitter
import tree_sitter_javascript

from core.parsing.models import ParsedImport, ParsedSymbol
from core.parsing.treesitter_adapter import BaseTreeSitterParser


class JavaScriptTreeSitterParser(BaseTreeSitterParser):
    """Extracts JS classes, methods, functions, arrow functions, imports, and exports."""

    supported_languages = ("javascript",)

    def __init__(self):
        super().__init__(
            tree_sitter_javascript.language(),
            parser_name="tree_sitter_javascript",
            parser_version="1.0.0",
        )

    def _extract_require_module(
        self, call_node: tree_sitter.Node, source_bytes: bytes
    ) -> str | None:
        fn_node = call_node.child_by_field_name("function")
        if not fn_node or self.node_text(fn_node, source_bytes).strip() != "require":
            return None
        args_node = call_node.child_by_field_name("arguments")
        if not args_node:
            return None
        for arg in args_node.children:
            if arg.type == "string":
                return self.node_text(arg, source_bytes).strip().strip("'\"")
        return None

    def extract(
        self, root_node: tree_sitter.Node, source_bytes: bytes
    ) -> tuple[list[ParsedSymbol], list[ParsedImport]]:
        symbols: list[ParsedSymbol] = []
        imports: list[ParsedImport] = []

        def _visit(
            node: tree_sitter.Node,
            scope_stack: list[tuple[str, str]],
            extra_modifiers: list[str] | None = None,
        ) -> None:
            active_mods = list(extra_modifiers or [])
            parent_qname = scope_stack[-1][1] if scope_stack else None

            if node.type == "import_statement":
                s_line, e_line, _, _ = self.line_span(node)
                source_node = node.child_by_field_name("source")
                mod = (
                    self.node_text(source_node, source_bytes).strip().strip("'\"")
                    if source_node
                    else ""
                )
                names: list[str] = []
                for child in node.children:
                    if child.type == "import_clause":
                        names.append(self.node_text(child, source_bytes).strip())
                if mod:
                    imports.append(
                        ParsedImport(
                            module=mod,
                            names=names,
                            kind="import",
                            start_line=s_line,
                            end_line=e_line,
                        )
                    )
                return

            if node.type == "export_statement":
                mods = [*active_mods, "export"]
                if any(
                    not c.is_named and self.node_text(c, source_bytes) == "default"
                    for c in node.children
                ):
                    mods.append("default")

                decl = node.child_by_field_name("declaration")
                source_node = node.child_by_field_name("source")
                if source_node:
                    s_line, e_line, _, _ = self.line_span(node)
                    mod = self.node_text(source_node, source_bytes).strip().strip("'\"")
                    imports.append(
                        ParsedImport(
                            module=mod,
                            names=[],
                            kind="export_from",
                            start_line=s_line,
                            end_line=e_line,
                        )
                    )

                handled_child = False
                for child in node.children:
                    if child.type in {
                        "class_declaration",
                        "function_declaration",
                        "generator_function_declaration",
                        "lexical_declaration",
                        "variable_declaration",
                    }:
                        _visit(child, scope_stack, extra_modifiers=mods)
                        handled_child = True
                    elif decl is not None and child == decl:
                        _visit(child, scope_stack, extra_modifiers=mods)
                        handled_child = True

                if not handled_child:
                    s_line, e_line, s_col, e_col = self.line_span(node)
                    symbols.append(
                        ParsedSymbol(
                            name="default" if "default" in mods else "export",
                            kind="export",
                            qualified_name="default" if "default" in mods else "export",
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

            if node.type == "class_declaration":
                name_node = node.child_by_field_name("name")
                cls_name = (
                    self.node_text(name_node, source_bytes).strip()
                    if name_node
                    else "AnonymousClass"
                )
                qname = f"{parent_qname}.{cls_name}" if parent_qname else cls_name
                s_line, e_line, s_col, e_col = self.line_span(node)
                symbols.append(
                    ParsedSymbol(
                        name=cls_name,
                        kind="class",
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
                    next_scope = [*scope_stack, ("class", qname)]
                    for child in body.children:
                        _visit(child, next_scope)
                return

            if node.type == "method_definition":
                name_node = node.child_by_field_name("name")
                if name_node:
                    method_name = self.node_text(name_node, source_bytes).strip()
                    qname = (
                        f"{parent_qname}.{method_name}" if parent_qname else method_name
                    )
                    mods = list(active_mods)
                    if any(
                        not c.is_named
                        and self.node_text(c, source_bytes) in {"async", "static", "get", "set"}
                        for c in node.children
                    ):
                        for c in node.children:
                            txt = self.node_text(c, source_bytes)
                            if not c.is_named and txt in {"async", "static", "get", "set"}:
                                mods.append(txt)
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
                    body = node.child_by_field_name("body")
                    if body:
                        next_scope = [*scope_stack, ("function", qname)]
                        for child in body.children:
                            _visit(child, next_scope)
                return

            if node.type in {"function_declaration", "generator_function_declaration"}:
                name_node = node.child_by_field_name("name")
                fn_name = (
                    self.node_text(name_node, source_bytes).strip()
                    if name_node
                    else "anonymous"
                )
                qname = f"{parent_qname}.{fn_name}" if parent_qname else fn_name
                mods = list(active_mods)
                if any(
                    not c.is_named and self.node_text(c, source_bytes) == "async"
                    for c in node.children
                ):
                    mods.append("async")
                s_line, e_line, s_col, e_col = self.line_span(node)
                symbols.append(
                    ParsedSymbol(
                        name=fn_name,
                        kind="function",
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
                    next_scope = [*scope_stack, ("function", qname)]
                    for child in body.children:
                        _visit(child, next_scope)
                return

            if node.type in {"lexical_declaration", "variable_declaration"}:
                for child in node.children:
                    if child.type != "variable_declarator":
                        continue
                    var_name_node = child.child_by_field_name("name")
                    val_node = child.child_by_field_name("value")
                    if not var_name_node:
                        continue
                    var_name = self.node_text(var_name_node, source_bytes).strip()
                    s_line, e_line, s_col, e_col = self.line_span(child)

                    if val_node and val_node.type == "call_expression":
                        req_mod = self._extract_require_module(val_node, source_bytes)
                        if req_mod:
                            imports.append(
                                ParsedImport(
                                    module=req_mod,
                                    names=[var_name],
                                    kind="require",
                                    start_line=s_line,
                                    end_line=e_line,
                                )
                            )
                            continue

                    if val_node and val_node.type in {
                        "arrow_function",
                        "function_expression",
                        "generator_function",
                    }:
                        qname = f"{parent_qname}.{var_name}" if parent_qname else var_name
                        mods = list(active_mods)
                        if any(
                            not c.is_named and self.node_text(c, source_bytes) == "async"
                            for c in val_node.children
                        ):
                            mods.append("async")
                        symbols.append(
                            ParsedSymbol(
                                name=var_name,
                                kind="function",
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
                        fn_body = val_node.child_by_field_name("body")
                        if fn_body:
                            next_scope = [*scope_stack, ("function", qname)]
                            for body_child in fn_body.children:
                                _visit(body_child, next_scope)
                        continue

                    if not scope_stack:
                        symbols.append(
                            ParsedSymbol(
                                name=var_name,
                                kind="export" if "export" in active_mods else "declaration",
                                qualified_name=var_name,
                                start_line=s_line,
                                end_line=e_line,
                                start_col=s_col,
                                end_col=e_col,
                                parent=None,
                                signature=self.first_line_signature(node, source_bytes),
                                modifiers=active_mods,
                            )
                        )
                return

            for child in node.children:
                if child.is_named:
                    _visit(child, scope_stack)

        _visit(root_node, [])
        return symbols, imports
