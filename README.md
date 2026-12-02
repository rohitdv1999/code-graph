# code-graph

Map a Python / TypeScript repository into a graph of modules, classes, functions, imports and call
edges, then ask it questions: *what calls this?*, *what breaks if I change this?*, *which modules
form an import cycle?*, *what is never used?*

It is built on [tree-sitter](https://tree-sitter.github.io/) queries, stores everything in a single
SQLite file, and re-indexes incrementally by content hash. There is also a `context` command that
packs a symbol's source and its direct callers/callees into a token budget, which is the piece you
want when an LLM agent needs to reason about one function without reading the whole repo.

## Why

Grep finds text. An editor's "find usages" needs a running language server per language. I wanted
something in between: a small, scriptable, language-agnostic index that answers structural
questions about a mixed Python/TypeScript repo from the command line, as JSON for tools, or as a
Mermaid/DOT diagram for a pull request. The trade-offs behind the design are in
[docs/design.md](docs/design.md).

## Example

`codegraph export --format mermaid run --depth 2 --direction callees` on the TypeScript fixture in
`tests/fixtures/ts_project`:

```mermaid
graph LR
    n0["src/greeter.ts:Greeter"]
    n1["src/greeter.ts:Greeter.constructor"]
    n2["src/greeter.ts:Greeter.decorate"]
    n3["src/greeter.ts:Greeter.greet"]
    n4["src/index.ts:run"]
    n5["src/lib/strings.ts:exclaim"]
    n6["src/lib/strings.ts:shout"]
    n7["src/math/extra.ts:triple"]
    n8["src/math/index.ts:double"]
    n3 --> n2
    n4 --> n0
    n4 --> n1
    n4 --> n3
    n4 --> n6
    n4 --> n7
    n4 --> n8
    n6 --> n5
    style n4 stroke-width:3px
```

Notice what was resolved without any type checker: `shout` is imported as `yell` through the
`@lib/*` path alias from `tsconfig.json`, `triple` is imported as `thrice` through a re-export in
`math/index.ts`, and `greeter.greet()` is attributed to `Greeter.greet` because `greeter` was
assigned from `new Greeter(...)`.

```console
$ codegraph impact exclaim --depth 3
impact of src/lib/strings.ts:exclaim (depth 3, 4 affected)
DEPTH  SYMBOL                    KIND      WHERE                 VIA
-----  ------------------------  --------  --------------------  --------------------------
1      src/lib/strings.ts:shout  function  src/lib/strings.ts:3  src/lib/strings.ts:exclaim
2      src/index.ts:run          function  src/index.ts:5        src/lib/strings.ts:shout
2      src/ui/Badge.tsx:label    function  src/ui/Badge.tsx:3    src/lib/strings.ts:shout
3      src/ui/Badge.tsx:Badge    function  src/ui/Badge.tsx:7    src/ui/Badge.tsx:label

$ codegraph cycles
cycle 1: src/format.ts -> src/greeter.ts -> src/format.ts

$ codegraph dead
SYMBOL                      KIND      WHERE
--------------------------  --------  --------------------
src/lib/strings.ts:whisper  function  src/lib/strings.ts:7
```

## Features

- **Definitions**: functions, methods, classes, arrow-function constants, with file and line spans
  (decorators and `export` keywords included in the span).
- **Imports**: Python absolute, relative (`from ..pkg import x`), aliased and package forms;
  TypeScript relative, `index` files, `.js`-suffixed ESM specifiers, `tsconfig.json`
  `baseUrl`/`paths`, default, named, namespace and type-only imports.
- **Re-exports**: followed through Python `__init__` imports and TypeScript `export { x } from`,
  `export * from` and `export { a as b }`.
- **Call sites**, resolved best-effort through local scope, imported names, `self` / `cls` /
  `this` / `super` (including inherited methods), module attributes (`mod.func()`), constructors
  (`Class()` / `new Class()`), and local variables assigned from a constructor.
- **References** that are not calls (JSX elements, base classes, type annotations, callbacks
  passed by name) so "unused" does not mean "never called".
- **Queries**: `callers`, `callees`, `impact` (reverse transitive closure with depth), import
  `cycles` (Tarjan SCC, with a concrete example path), `dead` code candidates, `hotspots`
  (fan-in / fan-out), at symbol or module level.
- **Output**: aligned tables, `--json`, Mermaid and Graphviz DOT subgraphs.
- **`context`**: the symbol's source plus direct callers (with the call-site line) and callees
  (with signatures), cut to a token budget.
- **Incremental**: files are keyed by SHA-256; unchanged files are never re-parsed.

## Quick start

```bash
pip install -e ".[dev]"          # Python 3.10+
codegraph index path/to/repo     # writes path/to/repo/.codegraph/graph.db
cd path/to/repo
codegraph callers Cart.add
codegraph impact total_price --depth 3
codegraph cycles
codegraph dead
codegraph export --format mermaid Cart.total_with_promo --depth 2
codegraph context Cart.total_with_promo --budget 2000
```

Symbols can be given as a full name (`shop.cart:Cart.add`, `src/index.ts:run`), as
`Class.method` / `function`, or as a bare name. Ambiguous names exit with code 2 and list the
candidates.

## Commands

| Command | What it does |
| --- | --- |
| `codegraph index <path>` | Build or update the index. Prints parsed / unchanged / removed counts. |
| `codegraph callers <sym>` | Direct users of a symbol, with call lines. For a module: its importers. |
| `codegraph callees <sym>` | What a symbol uses. |
| `codegraph impact <sym> --depth N` | Everything that transitively depends on it, by depth. |
| `codegraph cycles [--ignore-type-only]` | Module import cycles. |
| `codegraph dead [--include-exported]` | Defined but never referenced, not an entry point. |
| `codegraph hotspots [--by fan_in\|fan_out\|total] [--level module]` | Most connected nodes. |
| `codegraph export --format mermaid\|dot\|json [sym] [--depth N] [--direction callers\|callees\|both]` | Subgraph around a symbol; without a symbol, the module import graph. |
| `codegraph context <sym> --budget N` | LLM-ready pack: definition, callers, callees. |
| `codegraph stats` | Counts, including unresolved attribute calls. |

Every query command accepts `--json` and `--db <file>`; without `--db` the nearest
`.codegraph/graph.db` above the working directory is used.

## Layout

```
src/code_graph/
  langs.py       tree-sitter languages, query helper
  py_parser.py   Python facts: symbols, imports, __all__, refs
  ts_parser.py   TypeScript/TSX facts: symbols, imports, exports, refs
  store.py       SQLite schema and per-file persistence
  resolve.py     second pass: imports and references -> edges
  indexer.py     file discovery, hashing, incremental driver
  queries.py     callers, impact, cycles, dead code, hotspots
  render.py      tables, Mermaid, DOT
  context.py     token-budgeted context packs
  cli.py         argparse front end
tests/fixtures/  a small Python package and a small TypeScript project with known structure
```

## Tests

```bash
pytest                # about a second
ruff check . && ruff format --check .
```

The fixtures contain a known import cycle, a known dead function, a method call through
`self`/`this`, aliased imports and a re-export. The tests assert the exact edge sets and the exact
answers to every query, that a second `index` run parses zero files, and that editing one file
reparses exactly that file and updates its edges.

## Limitations and next steps

This is a static, syntax-level tool. It does not run a type checker, so anything that needs types
is unresolved rather than guessed.

- Method calls on parameters, return values or fields (`obj.method()` where `obj` is not a local
  assigned from a constructor) are not resolved. They are counted (`codegraph stats`) and their
  method names make same-named methods immune from the dead-code report.
- Dynamic dispatch, `getattr`, decorators that register callbacks, monkey patching,
  `module.exports` / `require`, dynamic `import()` and `from x import *` are invisible.
- Inheritance lookup follows bases depth-first, not full C3 MRO.
- Only the root `tsconfig.json` is read (no `extends`, no project references). Plain `.js` is not
  indexed.
- The incremental unit is the file; cross-file resolution is recomputed from stored facts on every
  change. That is fast (it never re-reads source) but not minimal.

Ideas I would build next: embedding search over symbols, an MCP tool server wrapping these
queries, type-annotation-based receiver resolution, and `git diff` driven impact reports
("which callers does this PR touch?"). See [docs/design.md](docs/design.md).

## License

MIT, see [LICENSE](LICENSE).
