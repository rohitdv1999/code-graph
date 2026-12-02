"""Tree-sitter language loading and query helpers."""

from __future__ import annotations

import re
from functools import cache

import tree_sitter as ts
import tree_sitter_python as tspy
import tree_sitter_typescript as tsts

CHAIN_RE = re.compile(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*")

_LANGS = {
    "python": lambda: tspy.language(),
    "typescript": lambda: tsts.language_typescript(),
    "tsx": lambda: tsts.language_tsx(),
}


@cache
def language(name: str) -> ts.Language:
    return ts.Language(_LANGS[name]())


@cache
def parser(name: str) -> ts.Parser:
    return ts.Parser(language(name))


@cache
def _query(name: str, source: str) -> ts.Query:
    return ts.Query(language(name), source)


def matches(name: str, source: str, node: ts.Node) -> list[dict[str, list[ts.Node]]]:
    """Run a query and return one {capture: [nodes]} dict per match."""
    cursor = ts.QueryCursor(_query(name, source))
    return [caps for _, caps in cursor.matches(node)]


def text(node: ts.Node | None) -> str:
    return node.text.decode("utf-8", "replace") if node is not None else ""


def key(node: ts.Node) -> tuple[int, int, str]:
    return (node.start_byte, node.end_byte, node.type)


def line_of(node: ts.Node) -> int:
    return node.start_point.row + 1


def chain(node: ts.Node) -> str | None:
    """Dotted expression text if `node` is a plain a.b.c chain, else None."""
    raw = text(node).replace("?.", ".").replace("super()", "super")
    return raw if CHAIN_RE.fullmatch(raw) else None
