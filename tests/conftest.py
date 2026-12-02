from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from code_graph import indexer, store
from code_graph.queries import Graph

FIXTURES = Path(__file__).parent / "fixtures"


def copy_project(name: str, dest: Path) -> Path:
    target = dest / name
    shutil.copytree(FIXTURES / name, target)
    return target


@pytest.fixture
def py_root(tmp_path) -> Path:
    return copy_project("py_project", tmp_path)


@pytest.fixture
def ts_root(tmp_path) -> Path:
    return copy_project("ts_project", tmp_path)


def build(root: Path, db: Path | None = None):
    db = db or root.parent / f"{root.name}.db"
    stats = indexer.index(root, db)
    conn = store.connect(db, create=False)
    return stats, conn, Graph(conn), db


@pytest.fixture
def py_graph(py_root):
    stats, conn, graph, _ = build(py_root)
    yield graph
    conn.close()


@pytest.fixture
def ts_graph(ts_root):
    stats, conn, graph, _ = build(ts_root)
    yield graph
    conn.close()
