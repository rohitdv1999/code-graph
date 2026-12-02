"""Second pass: turn per-file facts into resolved edges.

Parsing is per-file and cacheable. Resolution needs the whole repository (an import in
one file points at a definition in another), so it is recomputed from the stored facts
whenever any file changed. It never touches source text.
"""

from __future__ import annotations

import json
import posixpath
import re
import sqlite3
from pathlib import Path

from code_graph.model import CALL, CLASS, IMPORT, IMPORT_SYM, METHOD

EXTERNAL = ("external",)
_JS_EXT = (".js", ".jsx", ".mjs", ".cjs")
_CTOR = {"python": "__init__", "typescript": "constructor"}


def load_tsconfig(root: Path) -> dict:
    """Read baseUrl/paths from tsconfig.json (JSON with comments and trailing commas allowed)."""
    path = root / "tsconfig.json"
    if not path.exists():
        return {}
    raw = path.read_text(encoding="utf-8", errors="replace")
    out, i, in_str = [], 0, False
    while i < len(raw):
        ch = raw[i]
        if in_str:
            out.append(ch)
            if ch == "\\":
                out.append(raw[i + 1 : i + 2])
                i += 1
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
            out.append(ch)
        elif raw.startswith("//", i):
            i = raw.find("\n", i)
            if i < 0:
                break
            continue
        elif raw.startswith("/*", i):
            i = raw.find("*/", i) + 1
            if i == 0:
                break
        else:
            out.append(ch)
        i += 1
    try:
        data = json.loads(re.sub(r",(\s*[}\]])", r"\1", "".join(out)))
    except ValueError:
        return {}
    return data.get("compilerOptions", {}) or {}


class Resolver:
    def __init__(self, conn: sqlite3.Connection, root: Path):
        self.conn = conn
        self.files = {r["module"]: r for r in conn.execute("SELECT * FROM files")}
        self.symbols = {r["qname"]: r for r in conn.execute("SELECT * FROM symbols")}
        self.imports: dict[str, list] = {}
        for r in conn.execute("SELECT * FROM imports"):
            self.imports.setdefault(r["module"], []).append(r)
        self.exports: dict[str, list] = {}
        for r in conn.execute("SELECT * FROM exports"):
            self.exports.setdefault(r["module"], []).append(r)
        self.tsconfig = load_tsconfig(root)
        self.bases = {q: json.loads(s["bases"]) for q, s in self.symbols.items() if s["kind"] == CLASS}
        self.assigns: dict[tuple[str, str], str] = {}
        self._bind_cache: dict[tuple[str, str], tuple | None] = {}

    # ---- module specifier resolution -------------------------------------------------

    def lang(self, module: str) -> str:
        return self.files[module]["language"]

    def py_module_for(self, file_module: str, level: int, spec: str) -> tuple[str | None, str]:
        """(existing module or None, dotted target name) for a python import."""
        if level == 0:
            return (spec if spec in self.files else None), spec
        pkg = (
            file_module if self.files[file_module]["path"].endswith("__init__.py") else (file_module.rpartition(".")[0])
        )
        parts = pkg.split(".") if pkg else []
        parts = parts[: len(parts) - (level - 1)] if level > 1 else parts
        if level - 1 > len(pkg.split(".") if pkg else []):
            return None, ""
        target = ".".join([*parts, *([spec] if spec else [])])
        return (target if target in self.files else None), target

    def py_longest_prefix(self, spec: str) -> str | None:
        parts = spec.split(".")
        for n in range(len(parts), 0, -1):
            cand = ".".join(parts[:n])
            if cand in self.files:
                return cand
        return None

    def ts_module_for(self, file_module: str, spec: str) -> str | None:
        bases: list[str] = []
        if spec.startswith("."):
            bases.append(posixpath.normpath(posixpath.join(posixpath.dirname(file_module), spec)))
        else:
            opts = self.tsconfig
            base_url = posixpath.normpath(opts.get("baseUrl", "."))
            for pattern, targets in (opts.get("paths") or {}).items():
                prefix, star, suffix = pattern.partition("*")
                if star and spec.startswith(prefix) and spec.endswith(suffix) and len(spec) >= len(prefix + suffix):
                    middle = spec[len(prefix) : len(spec) - len(suffix)]
                    bases += [posixpath.normpath(posixpath.join(base_url, t.replace("*", middle))) for t in targets]
                elif not star and spec == pattern:
                    bases += [posixpath.normpath(posixpath.join(base_url, t)) for t in targets]
            if "baseUrl" in opts:
                bases.append(posixpath.normpath(posixpath.join(base_url, spec)))
        for base in bases:
            stems = [base]
            for ext in _JS_EXT:
                if base.endswith(ext):
                    stems.append(base[: -len(ext)])
            for stem in stems:
                for cand in (stem, f"{stem}.ts", f"{stem}.tsx", f"{stem}/index.ts", f"{stem}/index.tsx"):
                    if cand in self.files:
                        return cand
        return None

    # ---- name bindings ---------------------------------------------------------------

    def binding(self, module: str, name: str) -> tuple | None:
        k = (module, name)
        if k not in self._bind_cache:
            self._bind_cache[k] = None  # cycle guard
            self._bind_cache[k] = self._binding(module, name)
        return self._bind_cache[k]

    def _binding(self, module: str, name: str) -> tuple | None:
        q = f"{module}:{name}"
        if q in self.symbols:
            return ("symbol", q)
        for imp in self.imports.get(module, ()):
            if imp["local"] != name or imp["kind"] == "side":
                continue
            if self.lang(module) == "python":
                return self._py_import_binding(module, imp)
            return self._ts_import_binding(module, imp)
        return None

    def _py_import_binding(self, module: str, imp) -> tuple | None:
        if imp["name"] is None:
            if imp["alias"]:
                tm = self.py_longest_prefix(imp["spec"])
                return ("module", tm) if tm == imp["spec"] else (EXTERNAL if tm is None else None)
            top = imp["spec"].split(".")[0]
            return ("module", top) if top in self.files else EXTERNAL
        tm, target = self.py_module_for(module, imp["level"], imp["spec"])
        if tm is not None:
            hit = self.py_member(tm, imp["name"])
            if hit:
                return hit
        sub = f"{target}.{imp['name']}" if target else imp["name"]
        if sub in self.files:
            return ("module", sub)
        return None if tm is not None or imp["level"] else EXTERNAL

    def _ts_import_binding(self, module: str, imp) -> tuple | None:
        tm = self.ts_module_for(module, imp["spec"])
        if tm is None:
            return EXTERNAL
        if imp["kind"] == "namespace":
            return ("module", tm)
        return self.ts_export(tm, "default" if imp["kind"] == "default" else imp["name"])

    def py_member(self, module: str, name: str) -> tuple | None:
        hit = self.binding(module, name)
        if hit:
            return hit
        sub = f"{module}.{name}"
        return ("module", sub) if sub in self.files else None

    def ts_export(self, module: str, name: str, seen: frozenset = frozenset()) -> tuple | None:
        if (module, name) in seen:
            return None
        seen = seen | {(module, name)}
        entries = self.exports.get(module, ())
        for e in entries:
            if e["name"] != name:
                continue
            if e["source"] is None:
                return self.binding(module, e["local"])
            sm = self.ts_module_for(module, e["source"])
            return EXTERNAL if sm is None else self.ts_export(sm, e["local"], seen)
        if name != "default":
            for e in entries:
                if e["name"] == "*":
                    sm = self.ts_module_for(module, e["source"])
                    hit = self.ts_export(sm, name, seen) if sm else None
                    if hit:
                        return hit
        return None

    # ---- expression resolution -------------------------------------------------------

    def find_member(self, class_q: str, name: str, seen: frozenset = frozenset()) -> str | None:
        if class_q in seen:
            return None
        direct = f"{class_q}.{name}"
        if direct in self.symbols and self.symbols[direct]["kind"] == METHOD:
            return direct
        return self.find_in_bases(class_q, name, seen | {class_q})

    def find_in_bases(self, class_q: str, name: str, seen: frozenset = frozenset()) -> str | None:
        cls = self.symbols[class_q]
        for base in self.bases.get(class_q, ()):
            target = self.resolve_expr(cls["module"], cls["module"], base)
            if target and target[0] == "symbol" and self.symbols[target[1]]["kind"] == CLASS:
                hit = self.find_member(target[1], name, seen)
                if hit:
                    return hit
        return None

    def member(self, state: tuple, name: str) -> tuple | None:
        kind = state[0]
        if kind == "external":
            return EXTERNAL
        if kind == "module":
            if self.lang(state[1]) == "python":
                return self.py_member(state[1], name)
            return self.ts_export(state[1], name)
        if kind == "super":
            hit = self.find_in_bases(state[1], name)
            return ("symbol", hit) if hit else None
        if kind in ("instance", "symbol"):
            if kind == "symbol" and self.symbols[state[1]]["kind"] != CLASS:
                return None
            hit = self.find_member(state[1], name)
            return ("symbol", hit) if hit else None
        return None

    def resolve_expr(self, module: str, caller: str, expr: str, depth: int = 0) -> tuple | None:
        head, *rest = expr.split(".")
        owner_sym = self.symbols.get(caller)
        class_q = None
        if owner_sym is not None:
            parent = self.symbols.get(owner_sym["parent"]) if owner_sym["parent"] else None
            if owner_sym["kind"] == METHOD and parent is not None and parent["kind"] == CLASS:
                class_q = parent["qname"]
        state: tuple | None
        if head in ("self", "cls", "this"):
            state = ("instance", class_q) if class_q else None
        elif head == "super":
            state = ("super", class_q) if class_q else None
            if state and not rest:
                ctor = self.find_in_bases(class_q, _CTOR[self.lang(module)])
                return ("symbol", ctor) if ctor else None
        elif (caller, head) in self.assigns and depth == 0:
            made = self.resolve_expr(module, caller, self.assigns[(caller, head)], depth + 1)
            is_cls = made and made[0] == "symbol" and self.symbols[made[1]]["kind"] == CLASS
            state = ("instance", made[1]) if is_cls else None
        else:
            state = self.binding(module, head)
        for part in rest:
            if state is None:
                return None
            state = self.member(state, part)
        return state


def resolve(conn: sqlite3.Connection, root: Path) -> int:
    """Rebuild the edges table from stored facts. Returns the number of edges."""
    r = Resolver(conn, root)
    edges: set[tuple] = set()

    for row in conn.execute("SELECT caller, var, expr FROM refs WHERE kind='assign'"):
        r.assigns[(row["caller"], row["var"])] = row["expr"]

    resolved_rows: list[tuple[int, int]] = []
    file_of = {m: f["path"] for m, f in r.files.items()}
    for row in conn.execute("SELECT rowid, * FROM refs WHERE kind IN ('call','ref')").fetchall():
        caller = row["caller"]
        module = r.symbols[caller]["module"] if caller in r.symbols else caller
        if module not in r.files:
            continue
        target = r.resolve_expr(module, caller, row["expr"])
        if target is None:
            continue
        if target == EXTERNAL:
            resolved_rows.append((2, row["rowid"]))
            continue
        if target[0] != "symbol":
            continue
        dst = target[1]
        resolved_rows.append((1, row["rowid"]))
        edges.add((caller, dst, row["kind"], row["file"], row["line"], 0))
        if row["kind"] == CALL and r.symbols[dst]["kind"] == CLASS:
            ctor = r.find_member(dst, _CTOR[r.lang(module)])
            if ctor:
                edges.add((caller, ctor, CALL, row["file"], row["line"], 0))

    for module, imps in r.imports.items():
        for imp in imps:
            _import_edges(r, edges, module, file_of[module], imp)
    for module, exps in r.exports.items():
        for e in exps:
            if e["source"] is None:
                continue
            sm = r.ts_module_for(module, e["source"]) if r.lang(module) == "typescript" else None
            if sm:
                edges.add((module, sm, IMPORT, file_of[module], e["line"], 0))
                hit = r.ts_export(sm, e["local"]) if e["local"] != "*" else None
                if hit and hit[0] == "symbol":
                    edges.add((module, hit[1], IMPORT_SYM, file_of[module], e["line"], 0))

    with conn:
        conn.execute("DELETE FROM edges")
        conn.executemany("INSERT INTO edges VALUES (?,?,?,?,?,?)", sorted(edges))
        conn.execute("UPDATE refs SET resolved=0")
        conn.executemany("UPDATE refs SET resolved=? WHERE rowid=?", resolved_rows)
        _mark_exported(conn, r)
    return len(edges)


def _import_edges(r: Resolver, edges: set, module: str, file: str, imp) -> None:
    py = r.lang(module) == "python"
    if py:
        if imp["name"] is None:
            tm = r.py_longest_prefix(imp["spec"])
            if tm and not imp["alias"]:
                tm = imp["spec"] if imp["spec"] in r.files else tm
            if tm:
                edges.add((module, tm, IMPORT, file, imp["line"], 0))
            return
        tm, target = r.py_module_for(module, imp["level"], imp["spec"])
        sub = f"{target}.{imp['name']}" if target else imp["name"]
        hit = r.binding(module, imp["local"]) if imp["local"] else None
        if hit and hit[0] == "module":
            edges.add((module, hit[1], IMPORT, file, imp["line"], 0))
        elif tm:
            edges.add((module, tm, IMPORT, file, imp["line"], 0))
        elif sub in r.files:
            edges.add((module, sub, IMPORT, file, imp["line"], 0))
        if hit and hit[0] == "symbol":
            edges.add((module, hit[1], IMPORT_SYM, file, imp["line"], 0))
        return
    tm = r.ts_module_for(module, imp["spec"])
    if tm is None:
        return
    flag = int(bool(imp["type_only"]))
    edges.add((module, tm, IMPORT, file, imp["line"], flag))
    if imp["kind"] in ("named", "default"):
        hit = r.ts_export(tm, "default" if imp["kind"] == "default" else imp["name"])
        if hit and hit[0] == "symbol":
            edges.add((module, hit[1], IMPORT_SYM, file, imp["line"], flag))


def _mark_exported(conn: sqlite3.Connection, r: Resolver) -> None:
    conn.execute("UPDATE symbols SET exported=0")
    marks: set[str] = set()
    for module, exps in r.exports.items():
        for e in exps:
            if e["source"] is None:
                hit = r.binding(module, e["local"])
                if hit and hit[0] == "symbol":
                    marks.add(hit[1])
    conn.executemany("UPDATE symbols SET exported=1 WHERE qname=?", [(q,) for q in sorted(marks)])
    conn.execute(
        "UPDATE symbols SET exported=1 WHERE kind='method' AND parent IN (SELECT qname FROM symbols WHERE exported=1)"
    )
