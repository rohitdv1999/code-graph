"""SQLite persistence for per-file facts and the resolved edge table."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from code_graph.model import FileFacts

SCHEMA_VERSION = "2"

_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE files (
  path TEXT PRIMARY KEY, module TEXT NOT NULL, language TEXT NOT NULL,
  hash TEXT NOT NULL, size INTEGER NOT NULL
);
CREATE TABLE symbols (
  qname TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, file TEXT NOT NULL,
  module TEXT NOT NULL, parent TEXT, start_line INTEGER NOT NULL, end_line INTEGER NOT NULL,
  decorated INTEGER NOT NULL DEFAULT 0, exported INTEGER NOT NULL DEFAULT 0,
  bases TEXT NOT NULL DEFAULT '[]', params TEXT NOT NULL DEFAULT '[]', signature TEXT NOT NULL DEFAULT ''
);
CREATE INDEX symbols_name ON symbols(name);
CREATE INDEX symbols_file ON symbols(file);
CREATE TABLE imports (
  file TEXT NOT NULL, module TEXT NOT NULL, local TEXT NOT NULL, spec TEXT NOT NULL, name TEXT,
  kind TEXT NOT NULL, level INTEGER NOT NULL, alias INTEGER NOT NULL, type_only INTEGER NOT NULL,
  line INTEGER NOT NULL
);
CREATE INDEX imports_file ON imports(file);
CREATE TABLE exports (
  file TEXT NOT NULL, module TEXT NOT NULL, name TEXT NOT NULL, local TEXT NOT NULL,
  source TEXT, line INTEGER NOT NULL
);
CREATE INDEX exports_file ON exports(file);
CREATE TABLE refs (
  file TEXT NOT NULL, caller TEXT NOT NULL, kind TEXT NOT NULL, expr TEXT NOT NULL,
  var TEXT, line INTEGER NOT NULL, resolved INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX refs_file ON refs(file);
CREATE TABLE edges (
  src TEXT NOT NULL, dst TEXT NOT NULL, kind TEXT NOT NULL, file TEXT NOT NULL,
  line INTEGER NOT NULL, type_only INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX edges_src ON edges(src, kind);
CREATE INDEX edges_dst ON edges(dst, kind);
"""


def connect(path: str | Path, *, create: bool = True) -> sqlite3.Connection:
    path = Path(path)
    if not create and not path.exists():
        raise FileNotFoundError(f"no index at {path}; run `codegraph index <path>` first")
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    has_meta = conn.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone()
    version = conn.execute("SELECT value FROM meta WHERE key='schema'").fetchone() if has_meta else None
    if version is None or version["value"] != SCHEMA_VERSION:
        if not create and has_meta:
            raise RuntimeError("index was written by an incompatible version; re-run `codegraph index`")
        reset(conn)
    return conn


def reset(conn: sqlite3.Connection) -> None:
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        conn.execute(f'DROP TABLE IF EXISTS "{name}"')
    conn.executescript(_SCHEMA)
    conn.execute("INSERT INTO meta VALUES ('schema', ?)", (SCHEMA_VERSION,))
    conn.commit()


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO meta VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def delete_file(conn: sqlite3.Connection, path: str) -> None:
    for table in ("files", "symbols", "imports", "exports", "refs"):
        col = "path" if table == "files" else "file"
        conn.execute(f"DELETE FROM {table} WHERE {col}=?", (path,))


def insert_file(conn: sqlite3.Connection, facts: FileFacts, digest: str, size: int) -> None:
    delete_file(conn, facts.path)
    conn.execute("INSERT INTO files VALUES (?,?,?,?,?)", (facts.path, facts.module, facts.language, digest, size))
    conn.executemany(
        "INSERT INTO symbols VALUES (?,?,?,?,?,?,?,?,?,0,?,?,?)",
        [
            (s.qname, s.name, s.kind, facts.path, facts.module, s.parent, s.start_line, s.end_line,
             int(s.decorated), json.dumps(s.bases), json.dumps(s.params), s.signature)
            for s in facts.symbols
        ],
    )  # fmt: skip
    conn.executemany(
        "INSERT INTO imports VALUES (?,?,?,?,?,?,?,?,?,?)",
        [
            (facts.path, facts.module, i.local, i.spec, i.name, i.kind, i.level, int(i.alias),
             int(i.type_only), i.line)
            for i in facts.imports
        ],
    )  # fmt: skip
    conn.executemany(
        "INSERT INTO exports VALUES (?,?,?,?,?,?)",
        [(facts.path, facts.module, e.name, e.local, e.source, e.line) for e in facts.exports],
    )
    conn.executemany(
        "INSERT INTO refs VALUES (?,?,?,?,?,?,0)",
        [(facts.path, r.caller, r.kind, r.expr, r.var, r.line) for r in facts.refs],
    )
