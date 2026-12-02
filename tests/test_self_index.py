from __future__ import annotations

from pathlib import Path

from conftest import build

SRC = Path(__file__).resolve().parents[1] / "src"


def test_indexes_its_own_source(tmp_path):
    """Dogfooding: the tool should map its own package without errors and find real edges."""
    stats, conn, graph, _ = build(SRC, tmp_path / "self.db")
    try:
        assert stats.parsed >= 10 and stats.symbols > 50
        assert "code_graph.cli:run" in {c["symbol"] for c in graph.callers("code_graph.render:table")}
        assert graph.cycles() == []
    finally:
        conn.close()
