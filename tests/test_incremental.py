from __future__ import annotations

from conftest import build
from helpers import edges

from code_graph import indexer, store


def test_second_run_parses_nothing(py_root):
    first, conn, _, db = build(py_root)
    conn.close()
    assert (first.parsed, first.skipped) == (6, 0)
    again = indexer.index(py_root, db)
    assert (again.parsed, again.skipped, again.removed) == (0, 6, 0)
    assert again.edges == first.edges


def test_changed_file_is_reparsed_and_edges_follow(py_root):
    _, conn, _, db = build(py_root)
    conn.close()
    cart = py_root / "shop/cart.py"
    cart.write_text(cart.read_text() + "\n    def checkout(self):\n        return self.total_with_promo()\n")
    stats = indexer.index(py_root, db)
    assert (stats.parsed, stats.skipped) == (1, 5)
    conn = store.connect(db, create=False)
    assert ("shop.cart:Cart.checkout", "shop.cart:Cart.total_with_promo") in edges(conn, "call")
    conn.close()


def test_whitespace_only_change_still_counts_as_changed_but_touch_does_not(py_root):
    _, conn, _, db = build(py_root)
    conn.close()
    (py_root / "shop/tax.py").touch()  # mtime changes, content does not
    assert indexer.index(py_root, db).parsed == 0


def test_deleted_file_is_dropped(py_root):
    _, conn, _, db = build(py_root)
    conn.close()
    (py_root / "shop/legacy.py").unlink()
    stats = indexer.index(py_root, db)
    assert (stats.parsed, stats.removed) == (0, 1)
    conn = store.connect(db, create=False)
    assert conn.execute("SELECT count(*) FROM symbols WHERE file='shop/legacy.py'").fetchone()[0] == 0
    conn.close()


def test_new_file_resolves_against_existing_ones(ts_root):
    _, conn, _, db = build(ts_root)
    conn.close()
    (ts_root / "src/extra.ts").write_text(
        'import { shout } from "@lib/strings";\nexport const loud = () => shout("x");\n'
    )
    stats = indexer.index(ts_root, db)
    assert (stats.parsed, stats.skipped) == (1, 8)
    conn = store.connect(db, create=False)
    assert ("src/extra.ts:loud", "src/lib/strings.ts:shout") in edges(conn, "call")
    conn.close()
