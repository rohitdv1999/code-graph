# Design notes

## Goal

Answer structural questions about a Python/TypeScript repository (callers, blast radius, cycles,
dead code) quickly, offline, and in a form that both a person and an LLM agent can consume. The
index must survive being rebuilt on every save, so it has to be cheap to update.

## Why tree-sitter

I weighed three options.

**Regex.** Fine for `def name(`, hopeless for everything that matters here: multi-line imports,
`import { a as b, type C }`, decorators, nested scopes, strings that look like code. Every
heuristic that fixes one case breaks another, and there is no way to ask "which function encloses
this call".

**One native AST per language** (`ast` for Python, the TypeScript compiler API for TS). These are
the most accurate, but they are two unrelated APIs in two runtimes, with different node models,
error behaviour and performance. Supporting a third language means a third integration. A broken
file raises instead of yielding a partial tree.

**tree-sitter.** One API, one query language, many grammars. It is error tolerant: a file that
is mid-edit still produces a tree, and the unparseable region becomes an `ERROR` node instead of
failing the index. It is fast (incremental parsing is built in, though I only use whole-file
parses) and the queries are declarative. A definition is
`(function_definition name: (identifier) @name) @def`, not a visitor class.

The cost is that tree-sitter gives syntax only. It has no symbol table and no types. I accept that
and put a small, explicit resolver on top of the facts instead of pretending the parse tree is a
semantic model.

## Pipeline

```
files --hash--> parse (per file, cached) --> facts in SQLite --> resolve (whole repo) --> edges
```

1. **Parse** (`py_parser`, `ts_parser`). Queries locate definitions, calls, imports, identifier
   uses and constructor assignments. The parser then walks parents to find the *enclosing symbol*
   of each node. Output is language-neutral facts: symbols, imports, exports, and references
   expressed as dotted strings (`self.helper`, `mod.func`). Nothing in a fact depends on another
   file, which is what makes it cacheable by content hash.
2. **Resolve** (`resolve.py`). Needs the whole repository: an import in one file points at a
   definition in another. It runs over the stored facts, never over source text, and rewrites the
   `edges` table.
3. **Query** (`queries.py`). Plain SQL plus a few graph algorithms over `edges`.

Splitting parse from resolve is the main design decision. Parse is the expensive part and is
strictly per-file, so it is cached. Resolve is cheap, so it is recomputed in full rather than
patched, which removes a whole class of stale-edge bugs.

## Data model

| table | contents |
| --- | --- |
| `files` | path, module id, language, SHA-256 |
| `symbols` | qualified name, kind (module, class, function, method), span, parent, bases, params, signature, exported flag |
| `imports`, `exports` | the facts as written, including relative level, alias, type-only |
| `refs` | every call / reference / constructor assignment, with enclosing symbol and line |
| `edges` | resolved `call`, `ref`, `import` (module to module) and `import_sym` (module to symbol) |

Qualified names are `module:qualname`. Python modules are dotted (`shop.cart:Cart.add`), with
non-package leading directories such as `src/` dropped to mirror `sys.path`. TypeScript modules
are their relative path (`src/greeter.ts:Greeter.greet`), which is unambiguous and needs no
extension guessing.

Nested functions and classes inside functions are deliberately not symbols; calls made inside
them are attributed to the enclosing top-level function or method. This keeps the graph at the
granularity people reason about.

## Resolution

For a reference `a.b.c` made inside symbol `S` of module `M`:

1. Resolve the head `a`: `self`/`cls`/`this` map to the enclosing class, `super` to its bases, a
   local variable assigned from a constructor to an instance of that class, otherwise a module
   binding (a symbol defined in `M`, or an import).
2. Walk the remaining parts: a module resolves `b` as a submodule, a definition or a re-export; a
   class or instance resolves `b` as a method, looking through base classes.
3. If the result is a class being called, also add the edge to its constructor.

Imports are resolved by language rules: Python absolute and relative levels; TypeScript relative
paths, directory `index` files, `.js`-to-`.ts` ESM specifiers, and `tsconfig` `paths`. Re-exports
are followed with a cycle guard (`export { x } from`, `export *`, Python `__init__` imports).

### Known limits

- **Dynamic dispatch.** `obj.method()` where `obj` is a parameter, a field or a return value has no
  static answer without types. These refs stay unresolved. To avoid false dead-code reports, a
  method whose name appears in any unresolved attribute call is not reported as dead.
- **Re-exports** are followed through named, aliased and star exports, but not through
  `export =`, `module.exports`, or conditional exports.
- **Python.** `from x import *`, `__getattr__` module hooks, `getattr`, metaclasses and decorators
  that register or wrap callables are invisible. Base-class lookup is depth-first, not C3.
- **TypeScript.** Only the root `tsconfig.json` is read. Overloads, declaration merging, and
  structural typing (an object literal satisfying an interface) are not modelled.
- **Shadowing.** Function parameters shadow module names, but other local rebinding does not.
- **Over-approximation of "referenced".** A name that appears in an import list counts as
  referenced even if the importing code never uses it.

Every one of these errs toward *missing an edge* rather than *inventing one*. A wrong edge is
worse than a missing one for impact analysis, so the resolver prefers unresolved over guessed.

## Queries and complexity

Let `F` be bytes of changed source, `R` references, `E` edges, `V` symbols.

- **Index.** Hashing is O(all bytes), parsing O(F) for changed files only, resolution
  O(R * d) with `d` the length of the dotted chain plus base-class depth; name bindings are
  memoised. Resolution is rewritten wholesale only when a file changed.
- **callers / callees.** One indexed lookup on `edges(dst)` or `edges(src)`.
- **impact.** Breadth-first over reverse edges, O(V + E) bounded by depth. A class is seeded with
  its methods.
- **cycles.** Iterative Tarjan SCC over the module import graph, O(V + E) with no recursion limit
  concern; a shortest cycle through the smallest member is reported as an example.
- **dead.** A single anti-join of definitions against incoming `call`/`ref`/`import_sym` edges.
  Entry points are excluded: exports (TypeScript `export`, Python `__all__`, methods of exported
  classes), decorated Python definitions, dunder methods, constructors, `main`, and test code.
  `--include-exported` lifts the export exclusion to find unused public API.
- **hotspots.** Distinct fan-in and fan-out per symbol (or module), counted from `edges`.

## Context packs

`codegraph context` is meant to be pasted into an LLM prompt. Priority order under the budget:
the symbol's own source (up to 60% of the budget), then callee signatures, then callers with the
exact call-site line. Entries are cut whole, and the output states how many were omitted. Tokens are
estimated as `ceil(chars / 4)`, which is tokenizer-agnostic; the pack is trimmed so the estimate
never exceeds the budget.

## Ideas

- **Embedding search over symbols.** Embed `signature + docstring + first lines` per symbol, store
  vectors beside `symbols`, and let `context` start from a natural-language query. The graph then
  expands the semantic hit with its neighbours.
- **MCP tool wrapper.** Expose `callers`, `impact`, `dead` and `context` as tools so an agent can
  call them directly instead of shelling out. The JSON output shapes are already stable for this.
- **Diff-driven impact.** Map a `git diff` to changed symbols via spans, then run `impact` on the
  set to report which callers a pull request touches.
- **Type-assisted receivers.** Use parameter annotations and `self.x: Type` to resolve more
  `obj.method()` calls.
- **Cross-language edges.** HTTP route and client-call matching between a TypeScript front end and
  a Python service.
