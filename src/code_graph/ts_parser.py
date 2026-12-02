"""TypeScript / TSX extraction built on tree-sitter queries."""

from __future__ import annotations

import re

import tree_sitter as ts

from code_graph import langs
from code_graph.langs import chain, key, line_of, text
from code_graph.model import (
    CLASS,
    FUNCTION,
    METHOD,
    MODULE,
    ExportFact,
    FileFacts,
    ImportFact,
    RefFact,
    SymbolFact,
)

Q_DEFS = """
(function_declaration name: (identifier) @name) @def
(generator_function_declaration name: (identifier) @name) @def
(class_declaration name: (type_identifier) @name) @def
(abstract_class_declaration name: (type_identifier) @name) @def
(method_definition name: [(property_identifier) (private_property_identifier)] @name) @def
(public_field_definition
  name: [(property_identifier) (private_property_identifier)] @name
  value: [(arrow_function) (function_expression)]) @def
(variable_declarator
  name: (identifier) @name
  value: [(arrow_function) (function_expression)]) @def
"""
Q_CALLS = """
(call_expression function: (_) @callee) @call
(new_expression constructor: (_) @callee) @call
"""
Q_ASSIGNS = "(variable_declarator name: (identifier) @var value: (new_expression constructor: (_) @ctor))"
Q_IDENTS = "[(identifier) (shorthand_property_identifier) (type_identifier)] @id"
Q_MEMBERS = "(member_expression) @attr"
Q_JSX = """
(jsx_opening_element name: (identifier) @id)
(jsx_self_closing_element name: (identifier) @id)
"""
Q_IMPORTS = "(import_statement) @imp"
Q_EXPORTS = "(export_statement) @exp"

_FUNCTION_LIKE = {
    "function_declaration", "generator_function_declaration", "method_definition",
    "arrow_function", "function_expression", "generator_function",
}  # fmt: skip
_CLASSES = ("class_declaration", "abstract_class_declaration")
_BINDING_PARENTS = {
    "import_specifier", "import_clause", "namespace_import", "export_specifier",
    "formal_parameters", "array_pattern", "object_pattern", "rest_pattern",
    "member_expression", "type_parameter", "nested_type_identifier", "nested_identifier",
}  # fmt: skip
_NAME_FIELDS = {
    "function_declaration": "name", "generator_function_declaration": "name",
    "class_declaration": "name", "abstract_class_declaration": "name",
    "interface_declaration": "name", "type_alias_declaration": "name",
    "enum_declaration": "name", "variable_declarator": "name",
    "required_parameter": "pattern", "optional_parameter": "pattern",
    "assignment_expression": "left", "catch_clause": "parameter",
    "type_parameter": "name",
}  # fmt: skip
_TYPE_ONLY_RE = re.compile(r"^\s*import\s+type\b")


def _qualname(node: ts.Node, name: str) -> tuple[str, str | None] | None:
    """(qualname, parent_qualname) for a definition not nested inside a function."""
    parts = [name]
    parent = node.parent
    while parent is not None:
        if parent.type in _FUNCTION_LIKE:
            return None
        if parent.type in _CLASSES:
            parts.append(text(parent.child_by_field_name("name")))
        parent = parent.parent
    parts.reverse()
    return ".".join(parts), (".".join(parts[:-1]) or None)


def _param_names(params: ts.Node | None) -> list[str]:
    names: list[str] = []
    if params is None:
        return names
    for p in params.named_children:
        pat = p.child_by_field_name("pattern")
        if pat is not None and pat.type == "identifier":
            names.append(text(pat))
    return names


def _bases(node: ts.Node) -> list[str]:
    out: list[str] = []
    for child in node.children:
        if child.type == "class_heritage":
            for clause in child.named_children:
                if clause.type == "extends_clause":
                    out.extend(c for c in (chain(v) for v in clause.children_by_field_name("value")) if c)
    return out


def parse(source: bytes, path: str, module: str, lang: str = "typescript") -> FileFacts:
    root = langs.parser(lang).parse(source).root_node
    facts = FileFacts(path=path, language="typescript", module=module)
    facts.symbols.append(SymbolFact(module, module.rsplit("/", 1)[-1], MODULE, 1, source.count(b"\n") + 1))

    owners: dict[tuple, str] = {}
    params_of: dict[str, set[str]] = {}
    for m in langs.matches(lang, Q_DEFS, root):
        node = m["def"][0]
        name = text(m["name"][0])
        if node.type == "variable_declarator" and (
            node.parent is None or node.parent.type not in ("lexical_declaration", "variable_declaration")
        ):
            continue
        resolved = _qualname(node, name)
        if resolved is None:
            continue
        qual, parent_qual = resolved
        is_member = node.type in ("method_definition", "public_field_definition")
        if is_member and parent_qual is None:
            continue  # object-literal method, not a class member
        if node.type in _CLASSES:
            kind, params, bases = CLASS, [], _bases(node)
        else:
            kind = METHOD if is_member else FUNCTION
            bases = []
            fn = node.child_by_field_name("value") if node.type != "function_declaration" else node
            if node.type in ("method_definition", "generator_function_declaration"):
                fn = node
            params = _param_names(fn.child_by_field_name("parameters")) if fn is not None else []
        outer = node.parent if node.type == "variable_declarator" else node
        if outer.parent is not None and outer.parent.type == "export_statement":
            outer = outer.parent
        qname = f"{module}:{qual}"
        facts.symbols.append(
            SymbolFact(
                qname=qname, name=name, kind=kind,
                start_line=line_of(outer), end_line=node.end_point.row + 1,
                parent=f"{module}:{parent_qual}" if parent_qual else module,
                bases=bases, params=params,
                signature=text(outer).split("\n", 1)[0].strip().rstrip("{").strip(),
            )
        )  # fmt: skip
        owners[key(node)] = qname
        params_of[qname] = set(params)

    def owner(node: ts.Node) -> str:
        cur = node.parent
        while cur is not None:
            if key(cur) in owners:
                return owners[key(cur)]
            cur = cur.parent
        return module

    callee_keys: set = set()
    for m in langs.matches(lang, Q_CALLS, root):
        callee = m["callee"][0]
        callee_keys.add(key(callee))
        expr = "super" if callee.type == "super" else chain(callee)
        if expr is None:
            continue
        who = owner(callee)
        if expr.split(".")[0] in params_of.get(who, ()):
            continue
        facts.refs.append(RefFact(who, "call", expr, line_of(callee)))

    for m in langs.matches(lang, Q_ASSIGNS, root):
        ctor = chain(m["ctor"][0])
        if ctor:
            var = m["var"][0]
            facts.refs.append(RefFact(owner(var), "assign", ctor, line_of(var), text(var)))

    seen: set[tuple[str, str]] = set()

    def add_ref(who: str, expr: str, line: int) -> None:
        if expr.split(".")[0] in params_of.get(who, ()) or (who, expr) in seen:
            return
        seen.add((who, expr))
        facts.refs.append(RefFact(who, "ref", expr, line))

    for m in langs.matches(lang, Q_IDENTS, root):
        ident = m["id"][0]
        parent = ident.parent
        if key(ident) in callee_keys or parent is None or parent.type in _BINDING_PARENTS:
            continue
        field_name = _NAME_FIELDS.get(parent.type)
        if field_name and parent.child_by_field_name(field_name) == ident:
            continue
        add_ref(owner(ident), text(ident), line_of(ident))
    if lang == "tsx":
        for m in langs.matches(lang, Q_JSX, root):
            ident = m["id"][0]
            if text(ident)[:1].isupper():
                add_ref(owner(ident), text(ident), line_of(ident))
    for m in langs.matches(lang, Q_MEMBERS, root):
        node = m["attr"][0]
        parent = node.parent
        if key(node) in callee_keys:
            continue
        if parent is not None and (
            (parent.type == "member_expression" and parent.child_by_field_name("object") == node)
            or (parent.type == "assignment_expression" and parent.child_by_field_name("left") == node)
        ):
            continue
        expr = chain(node)
        if expr:
            add_ref(owner(node), expr, line_of(node))

    _imports(facts, root, lang)
    _exports(facts, root, lang)
    return facts


def _spec(node: ts.Node | None) -> str:
    if node is None:
        return ""
    return "".join(text(c) for c in node.named_children if c.type == "string_fragment")


def _imports(facts: FileFacts, root: ts.Node, lang: str) -> None:
    for m in langs.matches(lang, Q_IMPORTS, root):
        node = m["imp"][0]
        spec = _spec(node.child_by_field_name("source"))
        type_only = bool(_TYPE_ONLY_RE.match(text(node)))
        line = line_of(node)
        clause = next((c for c in node.children if c.type == "import_clause"), None)
        if clause is None:
            facts.imports.append(ImportFact("", spec, None, "side", type_only=type_only, line=line))
            continue

        for local, name, kind in _clause_bindings(clause):
            facts.imports.append(ImportFact(local, spec, name, kind, type_only=type_only, line=line))


def _clause_bindings(clause: ts.Node) -> list[tuple[str, str | None, str]]:
    out: list[tuple[str, str | None, str]] = []
    for part in clause.named_children:
        if part.type == "identifier":
            out.append((text(part), "default", "default"))
        elif part.type == "namespace_import":
            ident = next(c for c in part.named_children if c.type == "identifier")
            out.append((text(ident), None, "namespace"))
        elif part.type == "named_imports":
            for item in part.named_children:
                name = text(item.child_by_field_name("name"))
                alias = item.child_by_field_name("alias")
                out.append((text(alias) if alias is not None else name, name, "named"))
    return out


def _declared_names(decl: ts.Node) -> list[str]:
    if decl.type in ("function_declaration", "generator_function_declaration", *_CLASSES):
        return [text(decl.child_by_field_name("name"))]
    if decl.type in ("lexical_declaration", "variable_declaration"):
        return [
            text(d.child_by_field_name("name"))
            for d in decl.named_children
            if d.type == "variable_declarator" and d.child_by_field_name("name").type == "identifier"
        ]
    return []


def _exports(facts: FileFacts, root: ts.Node, lang: str) -> None:
    for m in langs.matches(lang, Q_EXPORTS, root):
        node = m["exp"][0]
        if node.parent is None or node.parent.type != "program":
            continue
        line = line_of(node)
        source = node.child_by_field_name("source")
        spec = _spec(source) if source is not None else None
        is_default = any(c.type == "default" for c in node.children)
        decl = node.child_by_field_name("declaration")
        clause = next((c for c in node.children if c.type == "export_clause"), None)
        if decl is not None:
            for n in _declared_names(decl):
                facts.exports.append(ExportFact("default" if is_default else n, n, None, line))
        elif clause is not None:
            for sp in clause.named_children:
                name = text(sp.child_by_field_name("name"))
                alias = sp.child_by_field_name("alias")
                facts.exports.append(ExportFact(text(alias) if alias is not None else name, name, spec, line))
        elif source is not None:
            facts.exports.append(ExportFact("*", "*", spec, line))
        elif is_default:
            value = node.child_by_field_name("value")
            if value is not None and value.type == "identifier":
                facts.exports.append(ExportFact("default", text(value), None, line))
