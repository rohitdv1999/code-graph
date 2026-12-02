"""Plain data records produced by the parsers and consumed by the store."""

from __future__ import annotations

from dataclasses import dataclass, field

# Symbol kinds
MODULE, CLASS, FUNCTION, METHOD = "module", "class", "function", "method"

# Edge kinds
CALL, REF, IMPORT, IMPORT_SYM = "call", "ref", "import", "import_sym"


@dataclass
class SymbolFact:
    qname: str
    name: str
    kind: str
    start_line: int
    end_line: int
    parent: str | None = None
    decorated: bool = False
    bases: list[str] = field(default_factory=list)
    params: list[str] = field(default_factory=list)
    signature: str = ""


@dataclass
class ImportFact:
    local: str  # name bound in the importing module ("" for side-effect imports)
    spec: str  # module specifier exactly as written (without leading dots for python)
    name: str | None  # imported member; None for whole-module imports
    kind: str  # module | named | default | namespace | side
    level: int = 0  # python relative-import depth
    alias: bool = False  # python: `import a.b as x` binds the full module
    type_only: bool = False
    line: int = 0


@dataclass
class ExportFact:
    name: str  # exported name, "default", or "*" for star re-exports
    local: str  # local name (or the name in the source module for re-exports)
    source: str | None = None  # module specifier for `export ... from`
    line: int = 0


@dataclass
class RefFact:
    caller: str  # qname of the enclosing symbol (module qname for top-level code)
    kind: str  # call | ref | assign
    expr: str  # dotted expression, e.g. "self.helper" or "mod.func"
    line: int
    var: str | None = None  # assign: the variable that receives the instance


@dataclass
class FileFacts:
    path: str
    language: str
    module: str
    symbols: list[SymbolFact] = field(default_factory=list)
    imports: list[ImportFact] = field(default_factory=list)
    exports: list[ExportFact] = field(default_factory=list)
    refs: list[RefFact] = field(default_factory=list)
