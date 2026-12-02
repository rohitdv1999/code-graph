"""Graph queries over the resolved edge table."""

from __future__ import annotations

import re
import sqlite3
from collections import deque

from code_graph.model import CALL, CLASS, IMPORT, MODULE, REF

USE_KINDS = (CALL, REF)
_TEST_FILE = re.compile(r"(^|/)(test_[^/]*\.py|[^/]*_test\.py|[^/]*\.(test|spec)\.tsx?)$")


class SymbolNotFound(LookupError):
    pass


class AmbiguousSymbol(LookupError):
    def __init__(self, query: str, candidates: list[str]):
        super().__init__(f"{query!r} matches {len(candidates)} symbols")
        self.query = query
        self.candidates = candidates


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class Graph:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    # ---- symbol lookup ---------------------------------------------------------------

    def find(self, query: str) -> list[sqlite3.Row]:
        """Resolve a user-typed symbol: exact qname, then `Class.method`/`func`, then bare name."""
        q = self.conn
        rows = q.execute("SELECT * FROM symbols WHERE qname=?", (query,)).fetchall()
        if rows:
            return rows
        esc = _like_escape(query)
        rows = q.execute(
            "SELECT * FROM symbols WHERE kind != 'module' AND qname LIKE ? ESCAPE '\\' ORDER BY qname",
            (f"%:{esc}",),
        ).fetchall()
        if rows:
            return rows
        rows = q.execute("SELECT * FROM symbols WHERE kind != 'module' AND name=? ORDER BY qname", (query,)).fetchall()
        if rows:
            return rows
        return q.execute(
            "SELECT * FROM symbols WHERE kind='module' AND (qname LIKE ? ESCAPE '\\' OR qname LIKE ? ESCAPE '\\')"
            " ORDER BY qname",
            (f"%/{esc}", f"%.{esc}"),
        ).fetchall()

    def one(self, query: str) -> sqlite3.Row:
        rows = self.find(query)
        if not rows:
            raise SymbolNotFound(query)
        if len(rows) > 1:
            raise AmbiguousSymbol(query, [r["qname"] for r in rows])
        return rows[0]

    def symbol(self, qname: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM symbols WHERE qname=?", (qname,)).fetchone()

    # ---- direct neighbours -----------------------------------------------------------

    def _neighbours(self, qname: str, *, incoming: bool, exact_kinds: tuple[str, ...]) -> list[dict]:
        here, there = ("dst", "src") if incoming else ("src", "dst")
        marks = ",".join("?" * len(exact_kinds))
        rows = self.conn.execute(
            f"""SELECT e.{there} AS other, count(*) AS n, group_concat(e.line) AS lines, e.file AS file
                FROM edges e WHERE e.{here}=? AND e.kind IN ({marks}) AND e.src != e.dst
                GROUP BY e.{there}, e.file ORDER BY e.{there}""",
            (qname, *exact_kinds),
        ).fetchall()
        out: dict[str, dict] = {}
        for r in rows:
            sym = self.symbol(r["other"])
            item = out.setdefault(
                r["other"],
                {
                    "symbol": r["other"],
                    "kind": sym["kind"] if sym else "?",
                    "file": sym["file"] if sym else r["file"],
                    "line": sym["start_line"] if sym else 0,
                    "count": 0,
                    "sites": [],
                },
            )
            item["count"] += r["n"]
            item["sites"] += sorted(int(x) for x in r["lines"].split(","))
        return list(out.values())

    def _kinds_for(self, qname: str) -> tuple[str, ...]:
        sym = self.symbol(qname)
        return (IMPORT,) if sym is not None and sym["kind"] == MODULE else USE_KINDS

    def callers(self, qname: str) -> list[dict]:
        """Who uses this symbol (importers, for a module)."""
        return self._neighbours(qname, incoming=True, exact_kinds=self._kinds_for(qname))

    def callees(self, qname: str) -> list[dict]:
        return self._neighbours(qname, incoming=False, exact_kinds=self._kinds_for(qname))

    # ---- impact ----------------------------------------------------------------------

    def impact(self, qname: str, depth: int = 3) -> list[dict]:
        """Reverse transitive closure over call/ref edges, breadth first, up to `depth` hops.

        A class is seeded with its methods too: changing the class changes what its callers see.
        """
        seeds = [qname]
        sym = self.symbol(qname)
        if sym is not None and sym["kind"] == CLASS:
            seeds += [r["qname"] for r in self.conn.execute("SELECT qname FROM symbols WHERE parent=?", (qname,))]
        seen = set(seeds)
        frontier = deque((s, 0, s) for s in seeds)
        found: dict[str, dict] = {}
        marks = ",".join("?" * len(USE_KINDS))
        while frontier:
            node, d, via = frontier.popleft()
            if d >= depth:
                continue
            for r in self.conn.execute(
                f"SELECT DISTINCT src FROM edges WHERE dst=? AND kind IN ({marks}) AND src != dst ORDER BY src",
                (node, *USE_KINDS),
            ):
                src = r["src"]
                if src in seen:
                    continue
                seen.add(src)
                s = self.symbol(src)
                found[src] = {
                    "symbol": src,
                    "depth": d + 1,
                    "via": node if node != qname else qname,
                    "kind": s["kind"] if s else "?",
                    "file": s["file"] if s else "",
                    "line": s["start_line"] if s else 0,
                }
                frontier.append((src, d + 1, node))
        return sorted(found.values(), key=lambda x: (x["depth"], x["symbol"]))

    # ---- structure -------------------------------------------------------------------

    def module_graph(self, ignore_type_only: bool = False) -> dict[str, set[str]]:
        sql = "SELECT DISTINCT src, dst FROM edges WHERE kind='import' AND src != dst"
        if ignore_type_only:
            sql += " AND type_only=0"
        adj: dict[str, set[str]] = {}
        for r in self.conn.execute(sql):
            adj.setdefault(r["src"], set()).add(r["dst"])
            adj.setdefault(r["dst"], set())
        return adj

    def cycles(self, ignore_type_only: bool = False) -> list[dict]:
        """Strongly connected components of size > 1 in the module import graph."""
        adj = self.module_graph(ignore_type_only)
        out = []
        for comp in _tarjan(adj):
            if len(comp) < 2:
                continue
            members = sorted(comp)
            out.append({"modules": members, "path": _example_cycle(adj, set(comp), members[0])})
        return sorted(out, key=lambda c: c["modules"])

    def dynamic_names(self) -> set[str]:
        """Attribute names used in calls/refs we could not resolve (possible dynamic dispatch)."""
        rows = self.conn.execute(
            "SELECT DISTINCT expr FROM refs WHERE resolved=0 AND kind IN ('call','ref') AND expr LIKE '%.%'"
        )
        return {r["expr"].rsplit(".", 1)[1] for r in rows}

    def dead(self, include_exported: bool = False) -> list[dict]:
        """Functions, methods and classes nothing refers to.

        Skipped as entry points: exported symbols (TypeScript exports, python `__all__`), decorated
        python defs, dunder methods, constructors, `main`, test code, and methods whose name is used
        on some receiver we could not resolve.
        """
        hints = self.dynamic_names()
        rows = self.conn.execute(
            """SELECT s.* FROM symbols s WHERE s.kind IN ('function','method','class')
               AND NOT EXISTS (SELECT 1 FROM edges e WHERE e.dst=s.qname AND e.src != s.qname
                               AND e.kind IN ('call','ref','import_sym'))
               ORDER BY s.file, s.start_line"""
        ).fetchall()
        out = []
        for s in rows:
            name = s["name"]
            if s["exported"] and not include_exported:
                continue
            if s["decorated"] or name == "main" or name == "constructor":
                continue
            if name.startswith("__") and name.endswith("__"):
                continue
            if _TEST_FILE.search(s["file"]) or name.startswith("test_"):
                continue
            if s["kind"] == "method" and name in hints:
                continue
            out.append({"symbol": s["qname"], "kind": s["kind"], "file": s["file"], "line": s["start_line"]})
        return out

    def hotspots(self, limit: int = 10, by: str = "total", level: str = "symbol") -> list[dict]:
        """Most-connected nodes by distinct neighbours (fan-in = distinct users, fan-out = distinct uses)."""
        if level == "module":
            kinds, where = (IMPORT,), "s.kind='module'"
        else:
            kinds, where = USE_KINDS, "s.kind != 'module'"
        marks = ",".join("?" * len(kinds))
        rows = self.conn.execute(
            f"""SELECT s.qname, s.kind, s.file, s.start_line,
                 (SELECT count(DISTINCT e.src) FROM edges e
                   WHERE e.dst=s.qname AND e.src != e.dst AND e.kind IN ({marks})) AS fan_in,
                 (SELECT count(DISTINCT e.dst) FROM edges e
                   WHERE e.src=s.qname AND e.src != e.dst AND e.kind IN ({marks})) AS fan_out
                FROM symbols s WHERE {where}""",
            (*kinds, *kinds),
        ).fetchall()
        items = [
            {
                "symbol": r["qname"], "kind": r["kind"], "file": r["file"], "line": r["start_line"],
                "fan_in": r["fan_in"], "fan_out": r["fan_out"], "total": r["fan_in"] + r["fan_out"],
            }
            for r in rows
            if r["fan_in"] + r["fan_out"] > 0
        ]  # fmt: skip
        items.sort(key=lambda x: (-x[by], -x["total"], x["symbol"]))
        return items[:limit]

    def stats(self) -> dict:
        one = lambda sql: self.conn.execute(sql).fetchone()[0]  # noqa: E731
        return {
            "files": one("SELECT count(*) FROM files"),
            "modules": one("SELECT count(*) FROM symbols WHERE kind='module'"),
            "classes": one("SELECT count(*) FROM symbols WHERE kind='class'"),
            "functions": one("SELECT count(*) FROM symbols WHERE kind IN ('function','method')"),
            "call_edges": one("SELECT count(*) FROM edges WHERE kind IN ('call','ref')"),
            "import_edges": one("SELECT count(*) FROM edges WHERE kind='import'"),
            "unresolved_refs": one(
                "SELECT count(*) FROM refs WHERE resolved=0 AND kind IN ('call','ref') AND expr LIKE '%.%'"
            ),
        }  # fmt: skip

    # ---- subgraphs for export --------------------------------------------------------

    def neighborhood(self, qname: str, depth: int = 1, direction: str = "both") -> tuple[set[str], list[dict]]:
        """Nodes and call/ref edges within `depth` hops of qname."""
        marks = ",".join("?" * len(USE_KINDS))
        nodes, edges = {qname}, {}
        frontier = {qname}
        for _ in range(depth):
            nxt: set[str] = set()
            for node in frontier:
                if direction in ("both", "callees"):
                    for r in self.conn.execute(
                        f"SELECT DISTINCT src, dst, kind FROM edges WHERE src=? AND src != dst AND kind IN ({marks})",
                        (node, *USE_KINDS),
                    ):
                        edges[(r["src"], r["dst"], r["kind"])] = dict(r)
                        nxt.add(r["dst"])
                if direction in ("both", "callers"):
                    for r in self.conn.execute(
                        f"SELECT DISTINCT src, dst, kind FROM edges WHERE dst=? AND src != dst AND kind IN ({marks})",
                        (node, *USE_KINDS),
                    ):
                        edges[(r["src"], r["dst"], r["kind"])] = dict(r)
                        nxt.add(r["src"])
            frontier = nxt - nodes
            nodes |= nxt
        return nodes, sorted(edges.values(), key=lambda e: (e["src"], e["dst"], e["kind"]))

    def module_edges(self) -> tuple[set[str], list[dict]]:
        adj = self.module_graph()
        edges = [{"src": s, "dst": d, "kind": IMPORT} for s in sorted(adj) for d in sorted(adj[s])]
        return set(adj), edges


def _tarjan(adj: dict[str, set[str]]) -> list[list[str]]:
    """Iterative Tarjan strongly-connected components."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    comps: list[list[str]] = []
    counter = 0
    for root in sorted(adj):
        if root in index:
            continue
        work = [(root, iter(sorted(adj[root])))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, it = work[-1]
            advanced = False
            for nxt in it:
                if nxt not in index:
                    index[nxt] = low[nxt] = counter
                    counter += 1
                    stack.append(nxt)
                    on_stack.add(nxt)
                    work.append((nxt, iter(sorted(adj[nxt]))))
                    advanced = True
                    break
                if nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                comp = []
                while True:
                    top = stack.pop()
                    on_stack.discard(top)
                    comp.append(top)
                    if top == node:
                        break
                comps.append(comp)
    return comps


def _example_cycle(adj: dict[str, set[str]], comp: set[str], start: str) -> list[str]:
    """Shortest cycle through `start` staying inside its component, as [start, ..., start]."""
    prev: dict[str, str] = {}
    queue = deque([start])
    seen = {start}
    while queue:
        node = queue.popleft()
        for nxt in sorted(adj[node] & comp):
            if nxt == start:
                path = [node]
                while path[-1] != start:
                    path.append(prev[path[-1]])
                return [*reversed(path), start]
            if nxt not in seen:
                seen.add(nxt)
                prev[nxt] = node
                queue.append(nxt)
    return [start]
