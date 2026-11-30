from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
import re


_TYPES = {"class_declaration", "interface_declaration", "struct_declaration", "record_declaration", "enum_declaration"}
_METHODS = {"method_declaration", "constructor_declaration"}
_CALLS = {"invocation_expression", "method_invocation"}


@dataclass(frozen=True)
class _Method:
    path: str
    owner: str
    name: str
    arity: int

    @property
    def qualified(self):
        return f"{self.owner}.{self.name}"


def source_call_graph(file_text: dict[str, str]) -> tuple[set[str], list[dict], list[dict]]:
    try:
        from tree_sitter import Language, Parser
        import tree_sitter_c_sharp
        import tree_sitter_java

        parsers = {".cs": Parser(Language(tree_sitter_c_sharp.language())),
                   ".java": Parser(Language(tree_sitter_java.language()))}
    except (ImportError, TypeError, ValueError):
        return set(), [], []

    parsed = set()
    symbols = []
    calls = []
    owner_counts = Counter()
    methods = defaultdict(list)
    for path, text in file_text.items():
        suffix = Path(path).suffix.lower()
        parser = parsers.get(suffix)
        if parser is None:
            continue
        tree = parser.parse(text.encode("utf-8"))
        root = tree.root_node
        if root.has_error:
            continue
        parsed.add(path)
        for owner_node in (node for node in _walk(root) if node.type in _TYPES):
            owner = _text(owner_node.child_by_field_name("name"))
            body = owner_node.child_by_field_name("body")
            if not owner or body is None:
                continue
            owner_counts[suffix, owner] += 1
            fields = _field_types(body)
            for declaration in (node for node in body.named_children if node.type in _METHODS):
                name = _text(declaration.child_by_field_name("name"))
                if not name:
                    continue
                parameters = declaration.child_by_field_name("parameters")
                parameter_types = _named_types(parameters.named_children if parameters else [])
                arity = len(_children(parameters))
                method = _Method(path, owner, name, arity)
                methods[suffix, owner, name, arity].append(method)
                symbols.append({"symbol_type": "method", "qualified_name": method.qualified, "file_path": path,
                                "line_start": declaration.start_point.row + 1, "line_end": declaration.end_point.row + 1,
                                "metadata": {"confidence": "ast", "parameter_count": arity}})
                declaring_body = declaration.child_by_field_name("body")
                nodes = list(_walk(declaring_body, skip=_TYPES | _METHODS | {"local_function_statement"}))
                locals_ = {_text(node.child_by_field_name("name")) for node in nodes if node.type == "variable_declarator"}
                bindings = {name: kind for name, kind in (fields | parameter_types).items() if name not in locals_}
                for node in nodes:
                    if node.type in _CALLS:
                        receiver, target, arguments = _invocation(node)
                        if target:
                            bound_type = fields.get(receiver[5:]) if receiver.startswith("this.") else bindings.get(receiver)
                            calls.append((method, receiver, target, arguments, node.start_point.row + 1,
                                          bound_type or "", receiver in locals_))

    edges = []
    for method, receiver, target, arity, line, declared_type, shadowed in calls:
        suffix = Path(method.path).suffix.lower()
        local = receiver in ("", "this")
        target_owner = method.owner if local else declared_type or receiver
        candidates = methods[suffix, target_owner, target, arity]
        if local:
            candidates = [item for item in candidates if item.path == method.path]
        elif shadowed or owner_counts[suffix, target_owner] != 1:
            candidates = []
        resolved = len(candidates) == 1
        target_name = candidates[0].qualified if resolved else f"{receiver}.{target}" if receiver else target
        edges.append({"source_symbol": method.qualified, "target_symbol": target_name, "edge_type": "method_call",
                      "file_path": method.path, "line_start": line,
                      "metadata": {"confidence": "ast" if resolved else "unresolved", "argument_count": arity}})
    return parsed, symbols, edges


def _walk(root, skip=frozenset()):
    pending = [root] if root is not None else []
    while pending:
        node = pending.pop()
        if node.type not in skip:
            yield node
            pending.extend(reversed(node.named_children))


def _children(node):
    return [child for child in node.named_children if not child.is_extra] if node is not None else []


def _text(node):
    return node.text.decode("utf-8", errors="replace") if node is not None else ""


def _named_types(declarations, declared_type=""):
    return {_text(node.child_by_field_name("name")): declared_type or _type_name(node.child_by_field_name("type"))
            for node in declarations if node.child_by_field_name("name") is not None}


def _type_name(node):
    name = _text(node).partition("<")[0].rstrip("?").rsplit(".", 1)[-1]
    return name if re.fullmatch(r"\w+", name) else ""


def _field_types(body):
    bindings = {}
    for field in (node for node in body.named_children if node.type == "field_declaration"):
        declaration = next((node for node in field.named_children if node.type == "variable_declaration"), field)
        variables = [node for node in declaration.named_children if node.type == "variable_declarator"]
        bindings.update(_named_types(variables, _type_name(declaration.child_by_field_name("type"))))
    return bindings


def _invocation(node):
    arguments = node.child_by_field_name("arguments")
    if node.type == "method_invocation":
        return _text(node.child_by_field_name("object")), _text(node.child_by_field_name("name")), len(_children(arguments))
    function = node.child_by_field_name("function")
    if function is None:
        return "", "", 0
    receiver = ""
    if function.type == "member_access_expression":
        receiver = _text(function.child_by_field_name("expression") or function.child(0))
        function = function.child_by_field_name("name")
    name = _text(function).partition("<")[0]
    return receiver, name if re.fullmatch(r"@?\w+", name) else "", len(_children(arguments))
