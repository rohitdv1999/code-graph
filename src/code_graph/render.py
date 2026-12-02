"""Text rendering: aligned tables, Mermaid and Graphviz DOT."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence


def table(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> str:
    cells = [[str(c) for c in r] for r in rows]
    widths = [max(len(h), *(len(r[i]) for r in cells)) if cells else len(h) for i, h in enumerate(headers)]
    line = lambda parts: "  ".join(p.ljust(w) for p, w in zip(parts, widths, strict=True)).rstrip()  # noqa: E731
    out = [line(headers), line(["-" * w for w in widths])]
    out += [line(r) for r in cells]
    return "\n".join(out)


def dumps(data: object) -> str:
    return json.dumps(data, indent=2, sort_keys=False)


def _ids(nodes: Sequence[str]) -> dict[str, str]:
    return {n: f"n{i}" for i, n in enumerate(sorted(nodes))}


def _safe(label: str) -> str:
    return re.sub(r'["\\]', "'", label)


def mermaid(nodes: set[str], edges: list[dict], focus: str | None = None, direction: str = "LR") -> str:
    ids = _ids(sorted(nodes))
    lines = [f"graph {direction}"]
    for node, nid in ids.items():
        lines.append(f'    {nid}["{_safe(node)}"]')
    for e in edges:
        arrow = "-.->" if e["kind"] == "ref" else "-->"
        lines.append(f"    {ids[e['src']]} {arrow} {ids[e['dst']]}")
    if focus and focus in ids:
        lines.append(f"    style {ids[focus]} stroke-width:3px")
    return "\n".join(lines)


def dot(nodes: set[str], edges: list[dict], focus: str | None = None, direction: str = "LR") -> str:
    ids = _ids(sorted(nodes))
    lines = ["digraph codegraph {", f"    rankdir={direction};", '    node [shape=box, fontname="Helvetica"];']
    for node, nid in ids.items():
        extra = ", penwidth=2" if node == focus else ""
        lines.append(f'    {nid} [label="{_safe(node)}"{extra}];')
    for e in edges:
        style = " [style=dashed]" if e["kind"] == "ref" else ""
        lines.append(f"    {ids[e['src']]} -> {ids[e['dst']]}{style};")
    lines.append("}")
    return "\n".join(lines)
