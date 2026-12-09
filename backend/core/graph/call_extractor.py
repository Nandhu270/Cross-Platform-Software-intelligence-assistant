"""Tree-sitter and fallback call-site extraction for CALLS graph edges."""

import re
from dataclasses import dataclass

import tree_sitter
import tree_sitter_cpp
import tree_sitter_java
import tree_sitter_javascript
import tree_sitter_python

_GENERIC_CALL_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(")
_CALL_SKIP_NAMES = frozenset(
    {
        "if",
        "for",
        "while",
        "switch",
        "catch",
        "return",
        "sizeof",
        "typeof",
        "print",
        "len",
        "str",
        "int",
        "float",
        "bool",
        "list",
        "dict",
        "set",
        "super",
    }
)


@dataclass(frozen=True)
class CallSite:
    """Single function or method call site observed in source code."""

    caller_qualified_name: str | None
    callee_name: str
    receiver_name: str | None
    line_number: int
    excerpt: str


def _build_parser(language: str) -> tree_sitter.Parser | None:
    lang_map = {
        "python": tree_sitter_python.language,
        "javascript": tree_sitter_javascript.language,
        "java": tree_sitter_java.language,
        "cpp": tree_sitter_cpp.language,
    }
    factory = lang_map.get(language)
    if factory is None:
        return None
    return tree_sitter.Parser(tree_sitter.Language(factory()))


def _node_text(node: tree_sitter.Node | None, source_bytes: bytes) -> str:
    if node is None:
        return ""
    return source_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _extract_python_calls(root: tree_sitter.Node, source_bytes: bytes, lines: list[str]) -> list[CallSite]:
    sites: list[CallSite] = []

    def _visit(node: tree_sitter.Node, scopes: list[str]) -> None:
        next_scopes = scopes
        if node.type in {"class_definition", "function_definition"}:
            name_node = node.child_by_field_name("name")
            sym_name = _node_text(name_node, source_bytes).strip()
            if sym_name:
                qname = f"{'.'.join(scopes)}.{sym_name}" if scopes else sym_name
                next_scopes = [*scopes, sym_name] if node.type == "class_definition" else [qname]
                # Keep full dotted stack for nested functions/classes
                if scopes and node.type == "function_definition":
                    next_scopes = [*scopes, sym_name]

        if node.type == "call":
            func_node = node.child_by_field_name("function")
            line_num = node.start_point.row + 1
            excerpt = lines[line_num - 1].strip() if 0 < line_num <= len(lines) else ""
            caller = ".".join(scopes) if scopes else None
            if func_node is not None:
                if func_node.type == "identifier":
                    callee = _node_text(func_node, source_bytes).strip()
                    if callee and callee not in _CALL_SKIP_NAMES:
                        sites.append(
                            CallSite(
                                caller_qualified_name=caller,
                                callee_name=callee,
                                receiver_name=None,
                                line_number=line_num,
                                excerpt=excerpt[:240],
                            )
                        )
                elif func_node.type == "attribute":
                    attr = _node_text(func_node.child_by_field_name("attribute"), source_bytes).strip()
                    obj = _node_text(func_node.child_by_field_name("object"), source_bytes).strip()
                    if attr and attr not in _CALL_SKIP_NAMES:
                        sites.append(
                            CallSite(
                                caller_qualified_name=caller,
                                callee_name=attr,
                                receiver_name=obj or None,
                                line_number=line_num,
                                excerpt=excerpt[:240],
                            )
                        )

        for child in node.children:
            _visit(child, next_scopes)

    _visit(root, [])
    return sites


def _extract_js_java_cpp_calls(
    root: tree_sitter.Node, source_bytes: bytes, lines: list[str]
) -> list[CallSite]:
    sites: list[CallSite] = []

    def _visit(node: tree_sitter.Node, scopes: list[str]) -> None:
        next_scopes = scopes
        if node.type in {
            "class_declaration",
            "function_declaration",
            "method_definition",
            "method_declaration",
            "class_specifier",
            "function_definition",
        }:
            name_node = node.child_by_field_name("name")
            if name_node is None and node.type == "function_definition":
                decl = node.child_by_field_name("declarator")
                if decl is not None:
                    name_node = decl.child_by_field_name("declarator") or decl.child_by_field_name("name")
            sym_name = _node_text(name_node, source_bytes).strip()
            if sym_name and "(" not in sym_name:
                next_scopes = [*scopes, sym_name]

        if node.type in {"call_expression", "method_invocation"}:
            line_num = node.start_point.row + 1
            excerpt = lines[line_num - 1].strip() if 0 < line_num <= len(lines) else ""
            caller = ".".join(scopes) if scopes else None
            callee = ""
            receiver = None

            if node.type == "method_invocation":
                callee = _node_text(node.child_by_field_name("name"), source_bytes).strip()
                receiver = _node_text(node.child_by_field_name("object"), source_bytes).strip() or None
            else:
                func_node = node.child_by_field_name("function")
                if func_node is not None:
                    if func_node.type in {"identifier", "field_identifier"}:
                        callee = _node_text(func_node, source_bytes).strip()
                    elif func_node.type in {"member_expression", "field_expression", "qualified_identifier"}:
                        raw = _node_text(func_node, source_bytes).strip()
                        if "." in raw:
                            receiver, callee = raw.rsplit(".", 1)
                        elif "->" in raw:
                            receiver, callee = raw.rsplit("->", 1)
                        elif "::" in raw:
                            receiver, callee = raw.rsplit("::", 1)

            if callee and callee not in _CALL_SKIP_NAMES:
                sites.append(
                    CallSite(
                        caller_qualified_name=caller,
                        callee_name=callee,
                        receiver_name=receiver,
                        line_number=line_num,
                        excerpt=excerpt[:240],
                    )
                )

        for child in node.children:
            _visit(child, next_scopes)

    _visit(root, [])
    return sites


def extract_call_sites(language: str, source_text: str) -> list[CallSite]:
    """Extract call sites from source text using Tree-sitter (or regex fallback)."""
    if not source_text or not source_text.strip():
        return []

    lines = source_text.splitlines()
    parser = _build_parser(language)
    if parser is not None:
        source_bytes = source_text.encode("utf-8", errors="replace")
        tree = parser.parse(source_bytes)
        if language == "python":
            return _extract_python_calls(tree.root_node, source_bytes, lines)
        return _extract_js_java_cpp_calls(tree.root_node, source_bytes, lines)

    sites: list[CallSite] = []
    for line_num, line in enumerate(lines, start=1):
        stripped = line.strip()
        if stripped.startswith(("def ", "func ", "function ", "//", "#")):
            continue
        for match in _GENERIC_CALL_RE.finditer(line):
            name = match.group(1)
            if name not in _CALL_SKIP_NAMES:
                sites.append(
                    CallSite(
                        caller_qualified_name=None,
                        callee_name=name,
                        receiver_name=None,
                        line_number=line_num,
                        excerpt=stripped[:240],
                    )
                )
    return sites
