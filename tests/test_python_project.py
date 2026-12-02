from __future__ import annotations

import pytest
from helpers import edges

from code_graph.queries import SymbolNotFound


def test_exact_call_edges(py_graph):
    assert edges(py_graph.conn, "call") == {
        ("shop.cart:Cart.add", "shop.cart:Cart._count"),  # self.method()
        ("shop.cart:Cart.total", "shop.pricing:total_price"),
        ("shop.cart:Cart.total_with_promo", "shop.cart:Cart.total"),
        ("shop.cart:Cart.total_with_promo", "shop.tax:discounted_tax"),
        ("shop.cli", "shop.cli:main"),  # module-level `if __name__` call
        ("shop.cli:main", "shop.cart:Cart"),  # cart_mod.Cart(): aliased `import ... as`
        ("shop.cli:main", "shop.cart:Cart.__init__"),  # constructor edge
        ("shop.cli:main", "shop.cart:Cart.add"),  # cart = Cart(); cart.add(): local instance
        ("shop.cli:main", "shop.cart:Cart.total_with_promo"),
        ("shop.cli:main", "shop.pricing:total_price"),  # `from shop import total_price` via re-export
        ("shop.pricing:total_price", "shop.pricing:apply_discount"),
        ("shop.pricing:total_price", "shop.tax:add_tax"),  # `from .tax import add_tax as with_tax`
        ("shop.tax:discounted_tax", "shop.pricing:apply_discount"),  # `from . import pricing`; pricing.f()
        ("shop.tax:discounted_tax", "shop.tax:add_tax"),
    }


def test_exact_import_edges(py_graph):
    assert edges(py_graph.conn, "import") == {
        ("shop", "shop.cart"),
        ("shop", "shop.pricing"),
        ("shop.cart", "shop.pricing"),
        ("shop.cart", "shop.tax"),
        ("shop.cli", "shop"),
        ("shop.cli", "shop.cart"),
        ("shop.pricing", "shop.tax"),
        ("shop.tax", "shop.pricing"),
    }


def test_callers_and_callees(py_graph):
    callers = py_graph.callers("shop.pricing:total_price")
    assert [(c["symbol"], c["sites"]) for c in callers] == [
        ("shop.cart:Cart.total", [17]),
        ("shop.cli:main", [9]),
    ]
    callees = py_graph.callees("shop.cart:Cart.total_with_promo")
    assert [c["symbol"] for c in callees] == ["shop.cart:Cart.total", "shop.tax:discounted_tax"]


def test_symbol_lookup_forms(py_graph):
    assert py_graph.one("Cart.add")["qname"] == "shop.cart:Cart.add"
    assert py_graph.one("apply_discount")["qname"] == "shop.pricing:apply_discount"
    assert py_graph.one("shop.pricing")["kind"] == "module"
    with pytest.raises(SymbolNotFound):
        py_graph.one("missing")


def test_impact_levels(py_graph):
    hit = {(r["symbol"], r["depth"]) for r in py_graph.impact("shop.pricing:apply_discount", depth=3)}
    assert hit == {
        ("shop.pricing:total_price", 1),
        ("shop.tax:discounted_tax", 1),
        ("shop.cart:Cart.total", 2),
        ("shop.cart:Cart.total_with_promo", 2),
        ("shop.cli:main", 2),
        ("shop.cli", 3),
    }
    shallow = {r["symbol"] for r in py_graph.impact("shop.pricing:apply_discount", depth=1)}
    assert shallow == {"shop.pricing:total_price", "shop.tax:discounted_tax"}


def test_impact_of_class_includes_its_methods(py_graph):
    hit = {r["symbol"] for r in py_graph.impact("shop.cart:Cart", depth=1)}
    assert hit == {"shop.cli:main"}


def test_cycle_between_pricing_and_tax(py_graph):
    cycles = py_graph.cycles()
    assert [c["modules"] for c in cycles] == [["shop.pricing", "shop.tax"]]
    assert cycles[0]["path"] == ["shop.pricing", "shop.tax", "shop.pricing"]


def test_dead_code(py_graph):
    assert [d["symbol"] for d in py_graph.dead()] == ["shop.legacy:old_format"]


def test_hotspots(py_graph):
    top = py_graph.hotspots(limit=2)
    assert [(h["symbol"], h["fan_in"], h["fan_out"]) for h in top] == [
        ("shop.cli:main", 1, 5),
        ("shop.pricing:total_price", 2, 2),
    ]
    by_in = py_graph.hotspots(limit=1, by="fan_in")
    assert by_in[0]["symbol"] == "shop.pricing:total_price"  # fan-in ties break on total degree
    modules = py_graph.hotspots(limit=1, level="module")
    assert modules[0]["symbol"] in {"shop.pricing", "shop.tax", "shop.cart"}


def test_exports_from_dunder_all(py_graph):
    rows = py_graph.conn.execute("SELECT qname FROM symbols WHERE exported=1 ORDER BY qname").fetchall()
    assert [r["qname"] for r in rows] == [
        "shop.cart:Cart",
        "shop.cart:Cart.__init__",
        "shop.cart:Cart._count",
        "shop.cart:Cart.add",
        "shop.cart:Cart.total",
        "shop.cart:Cart.total_with_promo",
        "shop.pricing:total_price",
    ]
