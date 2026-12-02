"""Command line interface: `codegraph <command>`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from code_graph import __version__, context, indexer, render, store
from code_graph.queries import AmbiguousSymbol, Graph, SymbolNotFound

DEFAULT_DB = Path(".codegraph") / "graph.db"


def _find_db(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit)
    here = Path.cwd().resolve()
    for folder in [here, *here.parents]:
        candidate = folder / DEFAULT_DB
        if candidate.exists():
            return candidate
    return here / DEFAULT_DB


def _common(p: argparse.ArgumentParser, *, symbol: bool = False) -> None:
    if symbol:
        p.add_argument("symbol", help="qualified name, Class.method, or bare name")
    p.add_argument("--db", help="index database (default: nearest .codegraph/graph.db)")
    p.add_argument("--json", action="store_true", help="machine-readable output")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="codegraph", description="Map a Python/TypeScript repo into a call graph.")
    ap.add_argument("--version", action="version", version=f"codegraph {__version__}")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("index", help="(re)index a repository; unchanged files are skipped")
    p.add_argument("path", nargs="?", default=".")
    p.add_argument("--db", help="where to store the index (default: <path>/.codegraph/graph.db)")
    p.add_argument("--json", action="store_true")

    for name, help_ in (("callers", "who uses this symbol"), ("callees", "what this symbol uses")):
        p = sub.add_parser(name, help=help_)
        _common(p, symbol=True)

    p = sub.add_parser("impact", help="everything that transitively depends on a symbol")
    _common(p, symbol=True)
    p.add_argument("--depth", type=int, default=3)

    p = sub.add_parser("cycles", help="module import cycles")
    _common(p)
    p.add_argument("--ignore-type-only", action="store_true", help="skip `import type` edges")

    p = sub.add_parser("dead", help="dead-code candidates")
    _common(p)
    p.add_argument("--include-exported", action="store_true", help="also list exported symbols nobody uses")

    p = sub.add_parser("hotspots", help="highest fan-in / fan-out symbols")
    _common(p)
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--by", choices=["total", "fan_in", "fan_out"], default="total")
    p.add_argument("--level", choices=["symbol", "module"], default="symbol")

    p = sub.add_parser("export", help="export a subgraph as Mermaid, DOT or JSON")
    p.add_argument("symbol", nargs="?", help="centre of the subgraph (omit for the module import graph)")
    p.add_argument("--format", choices=["mermaid", "dot", "json"], default="mermaid")
    p.add_argument("--depth", type=int, default=1)
    p.add_argument("--direction", choices=["both", "callers", "callees"], default="both")
    p.add_argument("--db")

    p = sub.add_parser("context", help="source + direct callers/callees within a token budget")
    _common(p, symbol=True)
    p.add_argument("--budget", type=int, default=2000, help="approximate token budget (default 2000)")

    p = sub.add_parser("stats", help="index summary")
    _common(p)
    return ap


def _graph(args: argparse.Namespace) -> Graph:
    return Graph(store.connect(_find_db(args.db), create=False))


def _symbol(graph: Graph, query: str) -> str:
    return graph.one(query)["qname"]


def _loc(row: dict) -> str:
    return f"{row['file']}:{row['line']}"


def run(args: argparse.Namespace) -> str:
    cmd = args.command
    if cmd == "index":
        root = Path(args.path).resolve()
        if not root.is_dir():
            raise FileNotFoundError(f"not a directory: {args.path}")
        db = Path(args.db) if args.db else root / DEFAULT_DB
        stats = indexer.index(root, db)
        if args.json:
            return render.dumps({"db": str(db), **stats.as_dict()})
        return (
            f"indexed {root}\n"
            f"  parsed {stats.parsed}, unchanged {stats.skipped}, removed {stats.removed}\n"
            f"  {stats.symbols} symbols, {stats.edges} edges -> {db}"
        )

    graph = _graph(args)
    if cmd in ("callers", "callees"):
        qname = _symbol(graph, args.symbol)
        rows = graph.callers(qname) if cmd == "callers" else graph.callees(qname)
        if args.json:
            return render.dumps({"symbol": qname, cmd: rows})
        if not rows:
            return f"{qname}: no {cmd}"
        return f"{cmd} of {qname}\n" + render.table(
            ["SYMBOL", "KIND", "DEFINED AT", "CALL LINES"],
            [(r["symbol"], r["kind"], _loc(r), ",".join(map(str, r["sites"]))) for r in rows],
        )
    if cmd == "impact":
        qname = _symbol(graph, args.symbol)
        rows = graph.impact(qname, args.depth)
        if args.json:
            return render.dumps({"symbol": qname, "depth": args.depth, "impact": rows})
        if not rows:
            return f"{qname}: nothing depends on it within depth {args.depth}"
        return f"impact of {qname} (depth {args.depth}, {len(rows)} affected)\n" + render.table(
            ["DEPTH", "SYMBOL", "KIND", "WHERE", "VIA"],
            [(r["depth"], r["symbol"], r["kind"], _loc(r), r["via"]) for r in rows],
        )
    if cmd == "cycles":
        cycles = graph.cycles(args.ignore_type_only)
        if args.json:
            return render.dumps({"cycles": cycles})
        if not cycles:
            return "no import cycles"
        return "\n".join(f"cycle {i}: {' -> '.join(c['path'])}" for i, c in enumerate(cycles, 1))
    if cmd == "dead":
        rows = graph.dead(args.include_exported)
        if args.json:
            return render.dumps({"dead": rows})
        if not rows:
            return "no dead-code candidates"
        return render.table(["SYMBOL", "KIND", "WHERE"], [(r["symbol"], r["kind"], _loc(r)) for r in rows])
    if cmd == "hotspots":
        rows = graph.hotspots(args.limit, args.by, args.level)
        if args.json:
            return render.dumps({"hotspots": rows})
        return render.table(
            ["SYMBOL", "KIND", "FAN-IN", "FAN-OUT", "WHERE"],
            [(r["symbol"], r["kind"], r["fan_in"], r["fan_out"], _loc(r)) for r in rows],
        )
    if cmd == "export":
        focus = _symbol(graph, args.symbol) if args.symbol else None
        if focus:
            nodes, edges = graph.neighborhood(focus, args.depth, args.direction)
        else:
            nodes, edges = graph.module_edges()
        if args.format == "json":
            return render.dumps({"focus": focus, "nodes": sorted(nodes), "edges": edges})
        return (render.mermaid if args.format == "mermaid" else render.dot)(nodes, edges, focus)
    if cmd == "context":
        qname = _symbol(graph, args.symbol)
        pack = context.build(graph, qname, args.budget)
        return render.dumps(pack) if args.json else pack["text"]
    if cmd == "stats":
        stats = graph.stats()
        if args.json:
            return render.dumps(stats)
        return "\n".join(f"{k:>16}  {v}" for k, v in stats.items())
    raise AssertionError(cmd)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        print(run(args))
    except SymbolNotFound as exc:
        print(f"error: no symbol matches {exc.args[0]!r}", file=sys.stderr)
        return 1
    except AmbiguousSymbol as exc:
        print(f"error: {exc}; use one of:", file=sys.stderr)
        for cand in exc.candidates:
            print(f"  {cand}", file=sys.stderr)
        return 2
    except (FileNotFoundError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0
