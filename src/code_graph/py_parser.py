"""Python extraction: tree-sitter queries locate nodes, light inspection decodes them."""

from __future__ import annotations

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
(function_definition name: (identifier) @name) @def
(class_definition name: (identifier) @name) @def
"""
Q_CALLS = "(call function: (_) @callee) @call"
Q_ASSIGNS = "(assignment left: (identifier) @var right: (call function: (_) @ctor))"
Q_IDENTS = "(identifier) @id"
Q_ATTRS = "(attribute) @attr"
Q_IMPORTS = "[(import_statement) (import_from_statement)] @imp"
Q_ALL = "(assignment left: (identifier) @lhs right: [(list) (tuple)] @rhs)"

# Identifier parents in which the identifier is a binding or part of an import, not a use.
_BINDING_PARENTS = {
    "dotted_name", "aliased_import", "import_statement", "import_from_statement",
    "relative_import", "wildcard_import", "global_statement", "nonlocal_statement",
    "parameters", "lambda_parameters", "list_splat_pattern", "dictionary_splat_pattern",
    "typed_parameter", "pattern_list", "tuple_pattern", "list_pattern", "attribute",
    "as_pattern_target", "keyword_separator",
}  # fmt: skip
_NAME_FIELDS = {
    "function_definition": "name", "class_definition": "name",
    "default_parameter": "name", "typed_default_parameter": "name",
    "keyword_argument": "name", "assignment": "left", "augmented_assignment": "left",
    "for_statement": "left", "named_expression": "name", "for_in_clause": "left",
}  # fmt: skip


def _param_names(params: ts.Node | None) -> list[str]:
    names: list[str] = []
    if params is None:
        return names
    for child in params.named_children:
        if child.type == "identifier":
            names.append(text(child))
        elif child.type in ("default_parameter", "typed_default_parameter"):
            names.append(text(child.child_by_field_name("name")))
        elif child.type in ("typed_parameter", "list_splat_pattern", "dictionary_splat_pattern"):
            ident = next((c for c in child.named_children if c.type == "identifier"), None)
            if ident is not None:
                names.append(text(ident))
    return names


def _qualname(node: ts.Node, name: str) -> tuple[str, str | None] | None:
    """(qualname, parent_qualname) for a def that is not nested inside a function."""
    parts = [name]
    parent = node.parent
    while parent is not None:
        if parent.type in ("function_definition", "lambda"):
            return None
        if parent.type == "class_definition":
            parts.append(text(parent.child_by_field_name("name")))
        parent = parent.parent
    parts.reverse()
    return ".".join(parts), (".".join(parts[:-1]) or None)


def _is_use(ident: ts.Node, callee_keys: set) -> bool:
    if key(ident) in callee_keys:
        return False
    parent = ident.parent
    if parent is None or parent.type in _BINDING_PARENTS:
        return False
    field_name = _NAME_FIELDS.get(parent.type)
    return not (field_name and parent.child_by_field_name(field_name) == ident)


def parse(source: bytes, path: str, module: str) -> FileFacts:
    root = parser_root(source)
    facts = FileFacts(path=path, language="python", module=module)
    total = source.count(b"\n") + 1
    facts.symbols.append(SymbolFact(module, module.rsplit(".", 1)[-1], MODULE, 1, total))

    owners: dict[tuple, str] = {}
    params_of: dict[str, set[str]] = {}
    for m in langs.matches("python", Q_DEFS, root):
        node = m["def"][0]
        name = text(m["name"][0])
        resolved = _qualname(node, name)
        if resolved is None:
            continue
        qual, parent_qual = resolved
        qname = f"{module}:{qual}"
        in_class = parent_qual is not None
        if node.type == "class_definition":
            kind = CLASS
            sup = node.child_by_field_name("superclasses")
            bases = [c for c in (chain(n) for n in (sup.named_children if sup else [])) if c]
            params: list[str] = []
        else:
            kind = METHOD if in_class else FUNCTION
            bases = []
            params = _param_names(node.child_by_field_name("parameters"))
        decorated = node.parent is not None and node.parent.type == "decorated_definition"
        outer = node.parent if decorated else node
        sig = text(node).split("\n", 1)[0].strip()
        facts.symbols.append(
            SymbolFact(
                qname=qname, name=name, kind=kind,
                start_line=line_of(outer), end_line=node.end_point.row + 1,
                parent=f"{module}:{parent_qual}" if parent_qual else module,
                decorated=decorated, bases=bases, params=params, signature=sig,
            )
        )  # fmt: skip
        owners[key(node)] = qname
        params_of[qname] = set(params) - {"self", "cls"}

    def owner(node: ts.Node) -> str:
        cur = node.parent
        while cur is not None:
            if key(cur) in owners:
                return owners[key(cur)]
            cur = cur.parent
        return module

    callee_keys: set = set()
    for m in langs.matches("python", Q_CALLS, root):
        callee = m["callee"][0]
        callee_keys.add(key(callee))
        expr = chain(callee)
        if expr is None:
            continue
        who = owner(callee)
        if expr.split(".")[0] in params_of.get(who, ()):
            continue
        facts.refs.append(RefFact(who, "call", expr, line_of(callee)))

    for m in langs.matches("python", Q_ASSIGNS, root):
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

    for m in langs.matches("python", Q_IDENTS, root):
        ident = m["id"][0]
        if _is_use(ident, callee_keys):
            add_ref(owner(ident), text(ident), line_of(ident))
    for m in langs.matches("python", Q_ATTRS, root):
        attr = m["attr"][0]
        parent = attr.parent
        if key(attr) in callee_keys or (
            parent is not None and parent.type == "attribute" and parent.child_by_field_name("object") == attr
        ):
            continue
        if (
            parent is not None
            and parent.type in ("assignment", "augmented_assignment")
            and parent.child_by_field_name("left") == attr
        ):
            continue
        expr = chain(attr)
        if expr:
            add_ref(owner(attr), expr, line_of(attr))

    _imports(facts, root, module)
    _all_exports(facts, root)
    return facts


def parser_root(source: bytes) -> ts.Node:
    return langs.parser("python").parse(source).root_node


def _imports(facts: FileFacts, root: ts.Node, module: str) -> None:
    for m in langs.matches("python", Q_IMPORTS, root):
        node = m["imp"][0]
        line = line_of(node)
        if node.type == "import_statement":
            for item in node.children_by_field_name("name"):
                if item.type == "aliased_import":
                    spec = text(item.child_by_field_name("name"))
                    alias = text(item.child_by_field_name("alias"))
                    facts.imports.append(ImportFact(alias, spec, None, "module", alias=True, line=line))
                else:
                    spec = text(item)
                    facts.imports.append(ImportFact(spec.split(".")[0], spec, None, "module", line=line))
            continue
        mod = node.child_by_field_name("module_name")
        level, spec = 0, ""
        if mod is not None and mod.type == "relative_import":
            for c in mod.children:
                if c.type == "import_prefix":
                    level = text(c).count(".")
                elif c.type == "dotted_name":
                    spec = text(c)
        elif mod is not None:
            spec = text(mod)
        if any(c.type == "wildcard_import" for c in node.children):
            facts.imports.append(ImportFact("", spec, "*", "named", level=level, line=line))
            continue
        for item in node.children_by_field_name("name"):
            if item.type == "aliased_import":
                name = text(item.child_by_field_name("name"))
                local = text(item.child_by_field_name("alias"))
            else:
                name = local = text(item)
            facts.imports.append(ImportFact(local, spec, name, "named", level=level, line=line))


def _all_exports(facts: FileFacts, root: ts.Node) -> None:
    for m in langs.matches("python", Q_ALL, root):
        if text(m["lhs"][0]) != "__all__":
            continue
        for item in m["rhs"][0].named_children:
            if item.type == "string":
                name = "".join(text(c) for c in item.named_children if c.type == "string_content")
                facts.exports.append(ExportFact(name, name, None, line_of(item)))
