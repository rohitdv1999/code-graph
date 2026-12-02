from __future__ import annotations

import json

from code_graph import context, render


def test_mermaid_export_is_exact(py_graph):
    nodes, es = py_graph.neighborhood("shop.cart:Cart.add", depth=1)
    out = render.mermaid(nodes, es, focus="shop.cart:Cart.add")
    assert out.splitlines() == [
        "graph LR",
        '    n0["shop.cart:Cart._count"]',
        '    n1["shop.cart:Cart.add"]',
        '    n2["shop.cli:main"]',
        "    n1 --> n0",
        "    n2 --> n1",
        "    style n1 stroke-width:3px",
    ]


def test_dot_export_marks_refs_dashed(ts_graph):
    nodes, es = ts_graph.neighborhood("src/ui/Badge.tsx:Badge", depth=1)
    out = render.dot(nodes, es, focus="src/ui/Badge.tsx:Badge")
    assert out.startswith("digraph codegraph {")
    assert 'label="src/ui/Badge.tsx:Badge", penwidth=2' in out
    assert "[style=dashed];" in out  # Panel -> Badge is a JSX reference, not a call


def test_neighborhood_depth_and_direction(py_graph):
    up, _ = py_graph.neighborhood("shop.pricing:apply_discount", depth=2, direction="callers")
    assert up == {
        "shop.pricing:apply_discount",
        "shop.pricing:total_price",
        "shop.tax:discounted_tax",
        "shop.cart:Cart.total",
        "shop.cli:main",
        "shop.cart:Cart.total_with_promo",
    }
    down, _ = py_graph.neighborhood("shop.pricing:apply_discount", depth=2, direction="callees")
    assert down == {"shop.pricing:apply_discount"}


def test_module_graph_export_has_every_module(py_graph):
    nodes, es = py_graph.module_edges()
    assert nodes == {"shop", "shop.cart", "shop.cli", "shop.pricing", "shop.tax"}
    assert len(es) == 8


def test_context_pack_contents(py_graph):
    pack = context.build(py_graph, "shop.cart:Cart.total_with_promo", budget=2000)
    text = pack["text"]
    assert "def total_with_promo(self):" in text
    assert "return discounted_tax(self.total())" in text
    assert "## Callees (2)" in text and "shop.tax:discounted_tax" in text
    assert "## Callers (1)" in text and "cart.total_with_promo()" in text  # call site snippet from cli.py
    assert not pack["truncated"] and pack["omitted_callers"] == 0
    assert pack["tokens"] <= 2000


def test_context_pack_respects_budget(py_graph):
    sizes = []
    for budget in (40, 80, 160, 400, 2000):
        pack = context.build(py_graph, "shop.cart:Cart.total_with_promo", budget=budget)
        assert pack["tokens"] <= budget, (budget, pack["tokens"])
        sizes.append(pack["tokens"])
    assert sizes == sorted(sizes)
    tiny = context.build(py_graph, "shop.cart:Cart.total_with_promo", budget=80)
    assert tiny["omitted_callers"] + tiny["omitted_callees"] > 0 or tiny["truncated"]


def test_context_json_round_trip(ts_graph):
    pack = context.build(ts_graph, "src/greeter.ts:Greeter.greet", budget=500)
    assert json.loads(json.dumps(pack))["symbol"] == "src/greeter.ts:Greeter.greet"
    assert "```typescript" in pack["text"]
