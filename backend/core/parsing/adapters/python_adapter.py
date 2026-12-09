"""Python Tree-sitter parser adapter."""

import tree_sitter
import tree_sitter_python

from core.parsing.models import ParsedImport, ParsedSymbol
from core.parsing.treesitter_adapter import BaseTreeSitterParser


class PythonTreeSitterParser(BaseTreeSitterParser):
    """Extracts Python modules, classes, nested classes, methods, functions, and imports."""

    supported_languages = ("python",)

    def __init__(self):
        super().__init__(
            tree_sitter_python.language(),
            parser_name="tree_sitter_python",
            parser_version="1.0.0",
        )

    def extract(
        self, root_node: tree_sitter.Node, source_bytes: bytes
    ) -> tuple[list[ParsedSymbol], list[ParsedImport]]:
        symbols: list[ParsedSymbol] = []
        imports: list[ParsedImport] = []

        def _visit(
            node: tree_sitter.Node,
            scope_stack: list[tuple[str, str]],
            decorators: list[str] | None = None,
        ) -> None:
            active_decorators = decorators or []
            parent_qname = scope_stack[-1][1] if scope_stack else None
            parent_kind = scope_stack[-1][0] if scope_stack else None

            if node.type == "decorated_definition":
                decs = [
                    self.node_text(child, source_bytes).strip()
                    for child in node.children
                    if child.type == "decorator"
                ]
                for child in node.children:
                    if child.type in {"class_definition", "function_definition"}:
                        _visit(child, scope_stack, decorators=decs)
                return

            if node.type == "import_statement":
                start_line, end_line, _, _ = self.line_span(node)
                for child in node.children:
                    if child.type == "dotted_name":
                        mod = self.node_text(child, source_bytes).strip()
                        imports.append(
                            ParsedImport(
                                module=mod,
                                names=[mod],
                                kind="import",
                                start_line=start_line,
                                end_line=end_line,
                            )
                        )
                    elif child.type == "aliased_import":
                        dotted = child.child_by_field_name("name")
                        alias = child.child_by_field_name("alias")
                        mod = (
                            self.node_text(dotted, source_bytes).strip()
                            if dotted
                            else self.node_text(child, source_bytes).strip()
                        )
                        alias_name = (
                            self.node_text(alias, source_bytes).strip()
                            if alias
                            else mod
                        )
                        imports.append(
                            ParsedImport(
                                module=mod,
                                names=[alias_name],
                                kind="import",
                                start_line=start_line,
                                end_line=end_line,
                            )
                        )
                return

            if node.type == "import_from_statement":
                start_line, end_line, _, _ = self.line_span(node)
                mod_node = node.child_by_field_name("module_name")
                mod_name = (
                    self.node_text(mod_node, source_bytes).strip()
                    if mod_node
                    else "."
                )
                imported_names: list[str] = []
                for child in node.children:
                    if child == mod_node:
                        continue
                    if child.type in {"dotted_name", "aliased_import", "wildcard_import"}:
                        imported_names.append(
                            self.node_text(child, source_bytes).strip()
                        )
                imports.append(
                    ParsedImport(
                        module=mod_name,
                        names=imported_names,
                        kind="from_import",
                        start_line=start_line,
                        end_line=end_line,
                    )
                )
                return

            if node.type == "class_definition":
                name_node = node.child_by_field_name("name")
                if name_node:
                    cls_name = self.node_text(name_node, source_bytes).strip()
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
                            modifiers=list(active_decorators),
                        )
                    )
                    body = node.child_by_field_name("body")
                    if body:
                        next_scope = [*scope_stack, ("class", qname)]
                        for child in body.children:
                            _visit(child, next_scope)
                return

            if node.type == "function_definition":
                name_node = node.child_by_field_name("name")
                if name_node:
                    fn_name = self.node_text(name_node, source_bytes).strip()
                    qname = f"{parent_qname}.{fn_name}" if parent_qname else fn_name
                    kind = "method" if parent_kind == "class" else "function"
                    modifiers = list(active_decorators)
                    if any(
                        not c.is_named and self.node_text(c, source_bytes) == "async"
                        for c in node.children
                    ):
                        modifiers.append("async")
                    s_line, e_line, s_col, e_col = self.line_span(node)
                    symbols.append(
                        ParsedSymbol(
                            name=fn_name,
                            kind=kind,
                            qualified_name=qname,
                            start_line=s_line,
                            end_line=e_line,
                            start_col=s_col,
                            end_col=e_col,
                            parent=parent_qname,
                            signature=self.first_line_signature(node, source_bytes),
                            modifiers=modifiers,
                        )
                    )
                    body = node.child_by_field_name("body")
                    if body:
                        next_scope = [*scope_stack, ("function", qname)]
                        for child in body.children:
                            _visit(child, next_scope)
                return

            # Top-level module constant/variable declarations
            if not scope_stack and node.type == "expression_statement":
                for child in node.children:
                    if child.type == "assignment":
                        left = child.child_by_field_name("left")
                        if left and left.type == "identifier":
                            decl_name = self.node_text(left, source_bytes).strip()
                            s_line, e_line, s_col, e_col = self.line_span(child)
                            symbols.append(
                                ParsedSymbol(
                                    name=decl_name,
                                    kind="declaration",
                                    qualified_name=decl_name,
                                    start_line=s_line,
                                    end_line=e_line,
                                    start_col=s_col,
                                    end_col=e_col,
                                    parent=None,
                                    signature=self.first_line_signature(
                                        child, source_bytes
                                    ),
                                )
                            )
                return

            for child in node.children:
                if child.is_named:
                    _visit(child, scope_stack)

        _visit(root_node, [])
        return symbols, imports
