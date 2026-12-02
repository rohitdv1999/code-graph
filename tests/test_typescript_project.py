from __future__ import annotations

from conftest import build
from helpers import edges

from code_graph import indexer


def test_exact_call_and_ref_edges(ts_graph):
    assert edges(ts_graph.conn, "call") == {
        ("src/format.ts:describe", "src/format.ts:format"),
        ("src/greeter.ts:Greeter.decorate", "src/format.ts:format"),
        ("src/greeter.ts:Greeter.greet", "src/greeter.ts:Greeter.decorate"),  # this.method()
        ("src/index.ts:run", "src/greeter.ts:Greeter"),  # new Greeter()
        ("src/index.ts:run", "src/greeter.ts:Greeter.constructor"),
        ("src/index.ts:run", "src/greeter.ts:Greeter.greet"),  # const greeter = new Greeter(); greeter.greet()
        ("src/index.ts:run", "src/lib/strings.ts:shout"),  # `shout as yell` + tsconfig "@lib/*" path
        ("src/index.ts:run", "src/math/index.ts:double"),  # "./math" -> math/index.ts
        ("src/index.ts:run", "src/math/extra.ts:triple"),  # `triple as thrice` through a re-export
        ("src/lib/strings.ts:shout", "src/lib/strings.ts:exclaim"),  # arrow-function const
        ("src/ui/Badge.tsx:Badge", "src/ui/Badge.tsx:label"),
        ("src/ui/Badge.tsx:label", "src/lib/strings.ts:shout"),
    }
    assert edges(ts_graph.conn, "ref") == {
        ("src/format.ts:describe", "src/greeter.ts:Greeter"),  # type annotation
        ("src/ui/Panel.tsx:Panel", "src/ui/Badge.tsx:Badge"),  # <Badge /> in JSX
    }


def test_exact_import_edges(ts_graph):
    assert edges(ts_graph.conn, "import") == {
        ("src/format.ts", "src/greeter.ts"),
        ("src/greeter.ts", "src/format.ts"),
        ("src/index.ts", "src/greeter.ts"),
        ("src/index.ts", "src/lib/strings.ts"),
        ("src/index.ts", "src/math/index.ts"),
        ("src/math/index.ts", "src/math/extra.ts"),
        ("src/ui/Badge.tsx", "src/lib/strings.ts"),
        ("src/ui/Panel.tsx", "src/ui/Badge.tsx"),
    }


def test_cycle_and_type_only_flag(ts_graph, tmp_path):
    cycles = ts_graph.cycles()
    assert cycles == [
        {"modules": ["src/format.ts", "src/greeter.ts"], "path": ["src/format.ts", "src/greeter.ts", "src/format.ts"]}
    ]
    # the same shape written with `import type` is not a runtime cycle
    root = tmp_path / "typed"
    (root / "src").mkdir(parents=True)
    (root / "src/a.ts").write_text('import { b } from "./b";\nexport const a = () => b();\n')
    (root / "src/b.ts").write_text('import type { a } from "./a";\nexport function b(): typeof a | void {}\n')
    _, conn, graph, _ = build(root)
    assert len(graph.cycles()) == 1
    assert graph.cycles(ignore_type_only=True) == []
    conn.close()


def test_dead_code_and_exports(ts_graph):
    assert [d["symbol"] for d in ts_graph.dead()] == ["src/lib/strings.ts:whisper"]
    unused_exports = {d["symbol"] for d in ts_graph.dead(include_exported=True)}
    assert unused_exports == {
        "src/lib/strings.ts:whisper",
        "src/format.ts:describe",
        "src/index.ts:run",  # public entry point, nobody in this repo imports it
        "src/ui/Panel.tsx:Panel",
    }


def test_callers_impact(ts_graph):
    assert [c["symbol"] for c in ts_graph.callers("src/lib/strings.ts:shout")] == [
        "src/index.ts:run",
        "src/ui/Badge.tsx:label",
    ]
    hit = {(r["symbol"], r["depth"]) for r in ts_graph.impact("src/lib/strings.ts:exclaim", depth=3)}
    assert hit == {
        ("src/lib/strings.ts:shout", 1),
        ("src/index.ts:run", 2),
        ("src/ui/Badge.tsx:label", 2),
        ("src/ui/Badge.tsx:Badge", 3),
    }
    assert [c["symbol"] for c in ts_graph.callers("src/math/index.ts")] == ["src/index.ts"]  # importers of a module


def test_class_members_and_bases(tmp_path):
    root = tmp_path / "inherit"
    root.mkdir()
    (root / "base.ts").write_text("export class Base {\n  hello(): string { return 'hi'; }\n}\n")
    (root / "child.ts").write_text(
        "import { Base } from './base';\n"
        "export class Child extends Base {\n"
        "  run() { return this.hello(); }\n"
        "  more() { return super.hello(); }\n"
        "}\n"
    )
    _, conn, graph, _ = build(root)
    assert edges(conn, "call") == {
        ("child.ts:Child.run", "base.ts:Base.hello"),
        ("child.ts:Child.more", "base.ts:Base.hello"),
    }
    conn.close()


def test_module_discovery_skips_vendor_dirs(ts_root):
    (ts_root / "node_modules/pkg").mkdir(parents=True)
    (ts_root / "node_modules/pkg/x.ts").write_text("export const x = 1;\n")
    (ts_root / "src/types.d.ts").write_text("declare const y: number;\n")
    assert indexer.discover(ts_root) == [
        "src/format.ts",
        "src/greeter.ts",
        "src/index.ts",
        "src/lib/strings.ts",
        "src/math/extra.ts",
        "src/math/index.ts",
        "src/ui/Badge.tsx",
        "src/ui/Panel.tsx",
    ]
