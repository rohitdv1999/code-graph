"""LLM-friendly context packs: a symbol's source plus its direct neighbours, within a token budget."""

from __future__ import annotations

from pathlib import Path

from code_graph import store
from code_graph.queries import Graph

CHARS_PER_TOKEN = 4  # coarse, tokenizer-agnostic estimate


def estimate_tokens(text: str) -> int:
    return -(-len(text) // CHARS_PER_TOKEN)


def _read_lines(root: Path, file: str) -> list[str] | None:
    try:
        return (root / file).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None


def _lang_tag(file: str) -> str:
    return {"py": "python", "ts": "typescript", "tsx": "tsx"}.get(file.rsplit(".", 1)[-1], "")


def build(graph: Graph, qname: str, budget: int = 2000) -> dict:
    """Return {"text", "tokens", "budget", "truncated", "omitted_callers", "omitted_callees"}.

    Priority order: definition source (up to 60% of the budget), then callee signatures,
    then caller call-sites. Each section is cut at a whole entry, never mid-line.
    """
    sym = graph.symbol(qname)
    root = Path(store.get_meta(graph.conn, "root") or ".")
    lines = _read_lines(root, sym["file"]) or []
    source = lines[sym["start_line"] - 1 : sym["end_line"]]
    fence = _lang_tag(sym["file"])

    header = f"# {qname}\n{sym['kind']} in {sym['file']}:{sym['start_line']}-{sym['end_line']}\n"
    callees, callers = graph.callees(qname), graph.callers(qname)
    used = estimate_tokens(header)
    truncated = False

    body: list[str] = []
    allowed = max(int(budget * 0.6), 1)
    for ln in source:
        cost = estimate_tokens(ln + "\n")
        if used + cost > min(allowed + estimate_tokens(header), budget):
            truncated = True
            break
        body.append(ln)
        used += cost
    if not source:
        body = ["(source unavailable: file missing or not readable)"]
    definition = (
        f"## Definition\n```{fence}\n" + "\n".join(body) + ("\n... (truncated)" if truncated else "") + "\n```\n"
    )
    used += estimate_tokens("## Definition\n```\n```\n") + (3 if truncated else 0)

    out = [header, definition]

    def section(title: str, items: list[dict], render) -> int:
        nonlocal used
        shown, entries = 0, []
        heading = f"## {title} ({len(items)})\n"
        if used + estimate_tokens(heading) > budget:
            return len(items)
        used += estimate_tokens(heading)
        for item in items:
            entry = render(item)
            cost = estimate_tokens(entry)
            if used + cost > budget:
                break
            entries.append(entry)
            used += cost
            shown += 1
        out.append(heading + ("".join(entries) if entries else "(none)\n"))
        return len(items) - shown

    def callee_entry(item: dict) -> str:
        s = graph.symbol(item["symbol"])
        sig = s["signature"] or s["name"]
        return f"- {item['symbol']}  [{s['file']}:{s['start_line']}]\n    {sig}\n"

    def caller_entry(item: dict) -> str:
        s = graph.symbol(item["symbol"])
        src = _read_lines(root, item["file"]) or []
        site = item["sites"][0] if item["sites"] else 0
        snippet = src[site - 1].strip() if 0 < site <= len(src) else ""
        return f"- {item['symbol']}  [{item['file']}:{site}]\n    {snippet}\n" if s else f"- {item['symbol']}\n"

    omitted_callees = section("Callees", callees, callee_entry)
    omitted_callers = section("Callers", callers, caller_entry)
    if omitted_callees or omitted_callers:
        note = f"(omitted for budget: {omitted_callers} callers, {omitted_callees} callees)\n"
        out.append(note)
        used += estimate_tokens(note)
    text = "\n".join(out)
    if estimate_tokens(text) > budget:  # joins and notes can overshoot by a few tokens
        text = text[: max(budget * CHARS_PER_TOKEN - 20, 0)].rstrip() + "\n... (cut)"
        truncated = True
    return {
        "symbol": qname,
        "text": text,
        "tokens": estimate_tokens(text),
        "budget": budget,
        "truncated": truncated,
        "omitted_callers": omitted_callers,
        "omitted_callees": omitted_callees,
    }
