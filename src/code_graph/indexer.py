"""Walk a repository, parse changed files, and keep the SQLite index current."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from code_graph import py_parser, store, ts_parser
from code_graph.model import FileFacts
from code_graph.resolve import resolve

SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build",
    ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".codegraph", ".next", "coverage",
}  # fmt: skip
SUFFIX_LANG = {".py": "python", ".ts": "typescript", ".tsx": "tsx"}


@dataclass
class IndexStats:
    parsed: int = 0
    skipped: int = 0
    removed: int = 0
    symbols: int = 0
    edges: int = 0

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def discover(root: Path) -> list[str]:
    """Relative posix paths of every supported source file under root, sorted."""
    found: list[str] = []
    for base, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.endswith(".egg-info"))
        for name in names:
            if Path(name).suffix in SUFFIX_LANG and not name.endswith(".d.ts"):
                found.append((Path(base) / name).relative_to(root).as_posix())
    return sorted(found)


def python_module_ids(paths: list[str]) -> dict[str, str]:
    """Map python file paths to dotted module names.

    Leading directories that are not packages (no __init__.py), such as `src/`, are dropped,
    mirroring what ends up on sys.path.
    """
    inits = {p for p in paths if p.endswith("__init__.py")}
    out: dict[str, str] = {}
    for path in (p for p in paths if p.endswith(".py")):
        *dirs, filename = path.split("/")
        skip = 0
        while skip < len(dirs) and "/".join([*dirs[: skip + 1], "__init__.py"]) not in inits:
            skip += 1
        stem = filename[:-3]
        parts = dirs[skip:] + ([] if stem == "__init__" else [stem])
        out[path] = ".".join(parts) if parts else "__init__"
    return out


def module_ids(paths: list[str]) -> dict[str, str]:
    ids = python_module_ids(paths)
    ids.update({p: p for p in paths if not p.endswith(".py")})
    return ids


def parse_file(path: str, module: str, data: bytes) -> FileFacts:
    lang = SUFFIX_LANG[Path(path).suffix]
    if lang == "python":
        return py_parser.parse(data, path, module)
    return ts_parser.parse(data, path, module, lang)


def index(root: str | Path, db: str | Path) -> IndexStats:
    root = Path(root).resolve()
    conn = store.connect(db)
    stats = IndexStats()
    paths = discover(root)
    ids = module_ids(paths)
    known = {r["path"]: (r["hash"], r["module"]) for r in conn.execute("SELECT path, hash, module FROM files")}
    prior_root = store.get_meta(conn, "root")
    if prior_root is not None and prior_root != str(root):
        store.reset(conn)
        known = {}

    with conn:
        for path in sorted(set(known) - set(paths)):
            store.delete_file(conn, path)
            stats.removed += 1
        for path in paths:
            data = (root / path).read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            if known.get(path) == (digest, ids[path]):
                stats.skipped += 1
                continue
            store.insert_file(conn, parse_file(path, ids[path], data), digest, len(data))
            stats.parsed += 1
        store.set_meta(conn, "root", str(root))

    edges_exist = conn.execute("SELECT 1 FROM edges LIMIT 1").fetchone() is not None
    if stats.parsed or stats.removed or not edges_exist:
        stats.edges = resolve(conn, root)
    else:
        stats.edges = conn.execute("SELECT count(*) FROM edges").fetchone()[0]
    stats.symbols = conn.execute("SELECT count(*) FROM symbols WHERE kind != 'module'").fetchone()[0]
    conn.commit()
    conn.close()
    return stats
