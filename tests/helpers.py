from __future__ import annotations


def edges(conn, kind: str) -> set[tuple[str, str]]:
    rows = conn.execute("SELECT DISTINCT src, dst FROM edges WHERE kind=?", (kind,))
    return {(r["src"], r["dst"]) for r in rows}
