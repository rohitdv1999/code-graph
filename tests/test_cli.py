from __future__ import annotations

import json

import pytest

from code_graph.cli import main


@pytest.fixture
def indexed(py_root, capsys):
    db = py_root.parent / "cli.db"
    assert main(["index", str(py_root), "--db", str(db)]) == 0
    capsys.readouterr()
    return db


def run(capsys, *argv):
    code = main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_index_reports_counts(py_root, capsys):
    db = py_root.parent / "i.db"
    code, out, _ = run(capsys, "index", str(py_root), "--db", str(db), "--json")
    assert code == 0
    data = json.loads(out)
    assert (data["parsed"], data["skipped"], data["symbols"]) == (6, 0, 12)
    code, out, _ = run(capsys, "index", str(py_root), "--db", str(db), "--json")
    assert json.loads(out)["parsed"] == 0


def test_callers_table_and_json(indexed, capsys):
    code, out, _ = run(capsys, "callers", "total_price", "--db", str(indexed))
    assert code == 0
    assert "shop.cart:Cart.total" in out and "shop.cli:main" in out
    code, out, _ = run(capsys, "callers", "total_price", "--db", str(indexed), "--json")
    assert [c["symbol"] for c in json.loads(out)["callers"]] == ["shop.cart:Cart.total", "shop.cli:main"]


def test_impact_cycles_dead(indexed, capsys):
    _, out, _ = run(capsys, "impact", "apply_discount", "--depth", "1", "--db", str(indexed))
    assert "2 affected" in out
    _, out, _ = run(capsys, "cycles", "--db", str(indexed))
    assert out.strip() == "cycle 1: shop.pricing -> shop.tax -> shop.pricing"
    _, out, _ = run(capsys, "dead", "--db", str(indexed), "--json")
    assert [d["symbol"] for d in json.loads(out)["dead"]] == ["shop.legacy:old_format"]


def test_export_and_context_commands(indexed, capsys):
    _, out, _ = run(capsys, "export", "--format", "mermaid", "Cart.add", "--db", str(indexed))
    assert out.startswith("graph LR") and "-->" in out
    _, out, _ = run(capsys, "context", "Cart.add", "--budget", "300", "--db", str(indexed))
    assert "# shop.cart:Cart.add" in out


def test_not_found_and_ambiguous(py_root, capsys):
    (py_root / "shop/legacy.py").write_text("def add_tax(x):\n    return x\n")
    db = py_root.parent / "amb.db"
    run(capsys, "index", str(py_root), "--db", str(db))
    code, _, err = run(capsys, "callers", "add_tax", "--db", str(db))
    assert code == 2 and "shop.legacy:add_tax" in err and "shop.tax:add_tax" in err
    code, out, _ = run(capsys, "callers", "shop.tax:add_tax", "--db", str(db))
    assert code == 0 and "discounted_tax" in out
    code, _, err = run(capsys, "callers", "nope", "--db", str(db))
    assert code == 1 and "no symbol matches" in err


def test_missing_index_is_a_clean_error(tmp_path, capsys):
    code, _, err = run(capsys, "dead", "--db", str(tmp_path / "none.db"))
    assert code == 1 and "codegraph index" in err
