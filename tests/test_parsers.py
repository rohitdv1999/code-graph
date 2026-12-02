from __future__ import annotations

from code_graph import py_parser, ts_parser


def symbols(facts):
    return {s.qname: (s.kind, s.start_line, s.end_line) for s in facts.symbols}


def test_python_definitions_spans_and_nesting():
    src = b"""
class A(Base):
    def f(self, x, *rest):
        def inner():
            return x
        return inner()

    @property
    def p(self):
        return 1


def top():
    class Local:
        pass
"""
    facts = py_parser.parse(src, "m.py", "m")
    assert symbols(facts) == {
        "m": ("module", 1, 16),
        "m:A": ("class", 2, 10),
        "m:A.f": ("method", 3, 6),
        "m:A.p": ("method", 8, 10),  # span starts at the decorator
        "m:top": ("function", 13, 15),
    }
    by_name = {s.name: s for s in facts.symbols}
    assert by_name["A"].bases == ["Base"] and by_name["p"].decorated
    assert by_name["f"].params == ["self", "x", "rest"]
    # the nested function is not a symbol; its call is attributed to the enclosing method
    assert [(r.caller, r.kind, r.expr) for r in facts.refs if r.caller == "m:A.f"] == [("m:A.f", "call", "inner")]


def test_python_relative_imports_and_all():
    src = b"from . import a\nfrom ..pkg.mod import b as c, d\nimport x.y as z\n__all__ = ['a', 'd']\n"
    facts = py_parser.parse(src, "p/m.py", "p.m")
    got = [(i.local, i.spec, i.name, i.level, i.alias) for i in facts.imports]
    assert got == [
        ("a", "", "a", 1, False),
        ("c", "pkg.mod", "b", 2, False),
        ("d", "pkg.mod", "d", 2, False),
        ("z", "x.y", None, 0, True),
    ]
    assert [e.name for e in facts.exports] == ["a", "d"]


def test_python_parameters_shadow_module_names():
    src = b"def helper(): ...\n\ndef f(helper):\n    return helper()\n"
    facts = py_parser.parse(src, "m.py", "m")
    assert [r for r in facts.refs if r.caller == "m:f"] == []


def test_typescript_definitions_and_exports():
    src = b"""
export function a() {}
const b = () => a();
export default class K extends Base {
  m() { return a(); }
  field = () => 1;
}
export { b as bee };
export * from "./other";
"""
    facts = ts_parser.parse(src, "m.ts", "m.ts")
    assert set(symbols(facts)) == {"m.ts", "m.ts:a", "m.ts:b", "m.ts:K", "m.ts:K.m", "m.ts:K.field"}
    assert [(e.name, e.local, e.source) for e in facts.exports] == [
        ("a", "a", None),
        ("default", "K", None),
        ("bee", "b", None),
        ("*", "*", "./other"),
    ]


def test_typescript_imports_all_forms():
    src = (
        b'import D, { a as b, c } from "./x";\nimport * as ns from "./y";\n'
        b'import "./side";\nimport type { T } from "./t";\n'
    )
    facts = ts_parser.parse(src, "m.ts", "m.ts")
    got = [(i.local, i.name, i.kind, i.type_only) for i in facts.imports]
    assert got == [
        ("D", "default", "default", False),
        ("b", "a", "named", False),
        ("c", "c", "named", False),
        ("ns", None, "namespace", False),
        ("", None, "side", False),
        ("T", "T", "named", True),
    ]
