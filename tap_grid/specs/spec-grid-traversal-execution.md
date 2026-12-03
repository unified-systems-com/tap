# gryphon Execution Specification

> **Development doctrine (standing filter).** Before any change to the Gryphon language, executor, or tests, consult [`doc-gryphon-commandments.md`](../../docs/doc-gryphon-commandments.md) — the standing thou-shalt/shalt-not doctrine for all Gryphon work (RFC-2119 commandments with Reason + Enforcement, plus a Forthcoming section). Requirements here SHOULD stay consistent with it; it cites requirements here as its Enforcement anchors.

## Philosophy

gryphon text is compiled by TAP into an internal execution plan and does not execute directly as
raw backend code. This preserves the service-layer control TAP already wants for searches and
future AI-authored query definitions — and makes gryphon useful as a safer trust boundary than
direct backend query execution.

**Gryphon commandment guidance.** Any change to Gryphon validation, lowering, executor dispatch,
SQL capture, result packaging, or lowering-ladder usage must read and apply
[`doc-gryphon-commandments.md`](../../docs/doc-gryphon-commandments.md). The
commandments are not a substitute for this spec; they are the standing development discipline for
preserving read-only execution, bind-parameter safety, semantic conservation, and validation.

## Goals

|    |              |                                                                          |
| :---: | ---       | ---                                                                      |
| 1. | Safe          | Execution is read-only and scoped to TAP-managed graph data              |
| 2. | Backend-agnostic | gryphon text does not commit to one execution engine at rest        |
| 3. | Auditable     | Grammar file is a readable, diffable spec artifact for gryphon syntax   |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-grid-traversal-exec-pipeline | [Execution Pipeline](#execution-pipeline) | Implemented | Normalize → parse → validate → compile → execute → package |
| req-grid-traversal-exec-row-materialization | [Row Materialization Backend](#row-materialization-backend) | Implemented | The **row-projection** half of the Package stage is one shared backend fed a resolved `MaterializationPlan`; every pattern shape dispatches to build a queryset + plan (Layer A) then feeds the *same* projection / DISTINCT / ORDER BY / LIMIT row tail (Layer B); JSON projection lowered to Postgres. Envelope serialization is out of scope |
| req-grid-traversal-exec-compiler | [Compiler Strategy](#compiler-strategy) | Implemented | lark as v1 parser; grammar.lark is the spec artifact |
| req-grid-traversal-exec-lowering | [Lowering Ladder](#lowering-ladder) | Implemented | Graduated rung order for lowering a query below the ORM; rung 1 (ORM) is the live backend, rungs 2–5 the sanctioned escalation path |
| req-grid-traversal-exec-scope.sec | [gryphon Safety Scope](#gryphon-safety-scope) | Implemented | Read-only, TAP-scoped, unsupported syntax rejected, inputs validated |
| req-grid-traversal-exec-sql-capture | [SQL Capture Seam](#sql-capture-seam) | Implemented | `execute_wrapper`-based SQL capture for Gridkin snapshots and `gryphon explain` |
| req-grid-traversal-exec-stored-query-surface.sec | [Stored-Query Execution Surface](#stored-query-execution-surface) | Backlog | `/api/v1/gryphon/execute` accepts caller-SUPPLIED query text (`GryphonQueryIn.query: str`), and the arrangement runtime POSTs its stored Gryphon back from the browser (`tap_viz/static/tap_viz/js/runtime/arrangement.js`) — so the server cannot distinguish a stored query from a substituted one, and `grid.read` alone confers arbitrary traversal. Deferred: harmless on a single-tenant demo instance where full-graph read is the intent, but load-bearing for any instance holding data a reader should not see in full. Named remedies: post an arrangement id and resolve the query server-side (removes the surface, the Grafana shared-dashboard answer), or split caller-supplied execution into its own capability (gates it). NOT needed for demo_mode |
| req-grid-traversal-exec-compiled-trace | [Compiled Trace Artifact](#compiled-trace-artifact) | Backlog | Developer/test-only structured trace of what Gryphon parsed, lowered, executed, and packaged; exposes SQL + params plus result-shape / policy / postprocess metadata for AI QC and plan review without exposing live ORM objects |
| req-grid-traversal-exec-searchable.sec | [Opt-In Searchability Gate](#opt-in-searchability-gate) | Proposed | A `BaseModel` type is resolvable as a Gryphon query type only if it explicitly opts in (`GRYPHON_SEARCHABLE`, default-deny); non-opted types are rejected at the Validate stage. Narrows scope.sec "TAP-approved" → "TAP-approved **and searchable**"; surfaced through the existing registry-backed type-discovery surface, no new grid table |
| req-grid-traversal-exec-table-guard.sec | [Compiled-Query Table-Scope Guard](#compiled-query-table-scope-guard) | Proposed | Before any queryset executes, the tables it references (`query.alias_map`) must be within the searchable + spine allowlist, else block + `security` Flaw. Shape-agnostic belt-and-suspenders on the emitted query — catches a scope escape no matter which dispatch shape built it; same allowlist as the searchability gate and the DB role |
| req-grid-traversal-exec-resource-bounds.sec | [Query Resource Bounds](#query-resource-bounds) | Proposed | Hard, always-on resource caps on Gryphon reads: role-pinned `statement_timeout` / `lock_timeout` / `temp_file_limit` / `work_mem` on `tap_gryphon_ro` (time, disk, memory) plus an application default result-row cap. Bounds the *damage* of a runaway query regardless of shape. A pre-execution cost gate (`pg_plan_filter`) is the named, deferred escalation, not v0 |
| req-grid-traversal-exec-read-scope | [Read Scope](#read-scope) | Partially Implemented | Every Gryphon read runs under one `ReadScope`, applied to the root relation, every joined edge and both endpoints; default `LiveNow` excludes tombstoned nodes/edges; widening is explicit and capability-gated; an unscoped compiled query fails closed before execution. Part 1 (engine) built; Part 2 (Gridkin property campaign) is the follow-up |
| req-grid-traversal-exec-temporal-scope | [Temporal Read Scope](#temporal-read-scope) | Proposed | Backlog: `AsOf(t)` / `Between(t1, t2)` extend the read scope for history search through the same choke point; the spine's missing history table is the known blocker |


### Execution Pipeline
----
RID: `req-grid-traversal-exec-pipeline`

Status: `Implemented`

gryphon text passes through a defined pipeline before any backend query runs.

#### Implementation

Execution flow:

1. **Normalize** — join `list[str]` to a single string; strip leading/trailing whitespace
2. **Parse** — run lark parser against the grammar; produce a TAP AST
3. **Validate** — check node labels and edge types against the registry; validate required
   `$var` names are present in `inputs`; reject unsupported clauses or functions
4. **Compile** — lower the validated AST into a TAP execution plan (v1: ORM query structure)
5. **Execute** — run the plan through a TAP-controlled backend using the read-only DB alias
6. **Package** — normalize results into the consumer's expected format (graph envelope or
   row projection per `RETURN` semantics)

The compiler backend is intentionally unspecified at the storage level. TAP may target:

- ORM for simple cases (v1)
- SQL for richer graph walks
- another future read-only execution backend

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-traversal-exec-pipeline-1 | gryphon Is Parsed Before Execution | Implemented | gryphon text is parsed into TAP-controlled structure before backend execution. | |
| req-grid-traversal-exec-pipeline-2 | gryphon Is Backend-Agnostic At Rest | Implemented | Stored gryphon text is not itself backend-specific SQL or ORM code. | |
| req-grid-traversal-exec-pipeline-3 | Compilation Produces Tap-Controlled Plan | Implemented | TAP compiles validated gryphon text into an internal execution plan. | |
| req-grid-traversal-exec-pipeline-4 | Results Are Normalized | Implemented | Execution results are normalized into the canonical envelope before return. | |

#### Future
Once execution backends stabilize, publish exact lowering rules from traversal syntax into
SQL or ORM plans in this spec.


### Row Materialization Backend
----
RID: `req-grid-traversal-exec-row-materialization`

Status: `Implemented`

The **row-projection half** of the Package stage (`req-grid-traversal-exec-pipeline`, step 6) is a **single shared backend**, not a per-dispatch reimplementation. Scope is deliberately bounded to **row projection only**: graph-envelope serialization is a *separate* concern with genuinely different needs (see [Scope boundary](#scope-boundary-rows-not-envelopes) below) and is **out of scope** for this requirement. The executor separates two concerns that today are fused inside every row-producing dispatch function:

- **Layer A — Pattern → (QuerySet + MaterializationPlan)** (shape-specific, dispatched): each MATCH shape builds a Django queryset with the right JOINs/filters, **and resolves its `RETURN` clause into a `MaterializationPlan`** — see the plan object below. A single-model scan, an `Edge`-rooted chain (`_build_chain_queryset`), and a LEFT-JOIN + `Count(filter=)` for `OPTIONAL MATCH` differ essentially and stay dispatched.
- **Layer B — MaterializationPlan → rows** (shape-agnostic): given the plan, produce the row-projection `rows` list. Logically identical regardless of how the queryset was built, and is **one** backend.

#### Background And Motivation

The row tail is currently re-implemented **four times**:

| Tail | Current site | Projection mechanism | ORDER BY / LIMIT |
| --- | --- | --- | --- |
| type-scan rows | `_execute_type_scan` | Python `_project_node` (walks JSON in Python) | `_apply_order_limit_typescan` |
| edge-chain non-aggregate | `_compute_rows` (non-agg branch) | `.values()` | `_resolve_order_cols` |
| edge-chain aggregate | `_compute_rows` (agg branch) | `.values().annotate(Count)` | `_resolve_order_cols` |
| OPTIONAL MATCH | `_execute_optional_match` | `.values().annotate(Count)` | `_resolve_order_cols` |

The uuid-stringify idiom (`str(val) if hasattr(val, "hex")`) is hand-copied into each. This is an **emergent** structure, not a designed one — dispatch functions that each grew a full row tail — and the duplication is a standing tax with a bug-generating signature: every cross-cutting row feature must be applied *N times* (`ORDER BY` landed in two tails, `LIMIT` in two, the `DISTINCT` design (`req-grid-gryphon-distinct`) had to touch three or four). Two silent-wrong-answer classes surfaced directly from this shape during the DISTINCT design review:

- a projection/aggregate path (the OPTIONAL MATCH tail) that a new row-flag does not know about and **silently drops** it (`GRY-ARCH-3`);
- a per-tail ordering detail (the type-scan's inherited `order_by("entity__name")`) that **poisons** a downstream operation (`SELECT DISTINCT`) in one tail but not the others.

The fix is structural, and it is the comparative study's central prescription (`doc-gryphon-comparative-findings.md`): **shrink the Python glue between the pattern and the trusted plan; reliability is structure, not another careful feature.** Collapsing the four tails into one backend makes both bug classes *inexpressible* (`GRY-ARCH-4`) rather than test-caught: a row feature lands in one place and reaches every shape, and a per-tail ordering divergence has nowhere to live.

This is **not** a new IR (`GRY-ARCH-6`): the Django QuerySet plus the PostgreSQL plan remains the borrowed IR; the `MaterializationPlan` is a thin *resolved-projection* descriptor, not a logical-plan layer. The target already substantially exists — `_execute_advanced` already factors Layer A into `_build_clause_queryset` and Layer B into `_compute_rows`, and `_resolve_order_cols` is already shared — so the work is largely *routing the two non-conforming shapes (type-scan, OPTIONAL MATCH) through the existing seams*, not inventing them.

#### The MaterializationPlan (why not just `(queryset, bindings)`)

A loose `(queryset, bindings)` contract is **insufficient**, because two shapes carry state that bindings alone do not:

- **OPTIONAL MATCH's zero-preserving COUNT is local state.** The correct count is `Count(edge_path, filter=opt_q)` — where `edge_path` and `opt_q` are computed inside `_execute_optional_match`, not derivable from `COUNT(g)` plus `g`'s binding. A generic backend that only sees `COUNT(g)` would build the wrong (non-filtered) count.
- **Path resolution is shape-relative.** Type-scan resolves field paths model-relative (`_typescan_orm_path` → `tags__Project`); the advanced path resolves `Edge`-chain-root-relative (`_resolve_orm_path`). The backend must not have to know which.

So Layer A hands Layer B a resolved **`MaterializationPlan`**: the queryset plus an ordered list of **projection descriptors**, each one either

- a **group-by column** — a fully-resolved ORM expression (the builder has *already* applied its shape's path resolver) + user alias + declared field type (for JSON type fidelity); or
- an **aggregate column** — a fully-built annotation expression (edge-chain `Count(g_id)`; OPTIONAL MATCH `Count(edge_path, filter=opt_q)`, carrying its hidden local state *into* the plan) + user alias —

plus the `distinct` flag, `order_by`, and `limit`. The backend applies the plan uniformly (annotate group expressions → `.values(group_internals)` → `.annotate(agg_expressions)` → DISTINCT → tiebroken ORDER BY → LIMIT → uuid-stringify → rows) and never inspects pattern shape or resolves a path itself. Concretely this is a `Binding.resolve(field_path)`-style typed resolver per shape (not loose dicts), so the contract is explicit and the wrong-count / wrong-prefix traps are structurally closed.

Two contract details are made explicit rather than left implicit — both preserved **byte-identically** by this refactor:

- **`distinct` + aggregate is rejected in the backend, before execution.** When `plan.distinct` is set *and* any aggregate descriptor is present, `materialize_rows` raises `SearchExecutionError` rather than letting a generic `.distinct()` drift onto an annotated (GROUP BY) queryset. Placing the rejection in the backend makes it the **single structural home** for the aggregate-return-DISTINCT rejection (`req-grid-gryphon-distinct-14`) across every shape — including OPTIONAL MATCH, whose plan always carries a `Count`. (During this refactor `plan.distinct` is always `False`, since DISTINCT is unbuilt; the rule is specified now so the DISTINCT feature inherits it for free — `GRY-SEC-4`, lay the edge while the surface is open.)
- **Output key order follows the RETURN projection; duplicate output keys are refused at parse.** Row-dict key order is the RETURN projection order within each kind: the group-key (non-aggregate) items first, in RETURN order, then the aggregate items, in RETURN order, so `RETURN COUNT(a) AS c, f.name AS n` yields keys `n, c` on every shape. That is the order the backend has always produced, preserved exactly; a JSON consumer reads keys by name, not position (AI review of PR 1560 found the earlier wording, "follows the RETURN projection order", overstated it). Two RETURN items that resolve to the same output key are **refused** with `GryphonParseError`, which every execute entry point surfaces as `SearchExecutionError`, naming the key and the remedy (give each item its own name with `AS`). The output key is the explicit `AS` alias, else the default key of an unaliased path: its last dot-step name, else its variable. That default is defined once, `ast_nodes.return_item_key`, and both the refusal and every row shape use it. So `RETURN a.name, b.name` and `RETURN a.name, a.data.kind AS name` collide like two explicit aliases, and so does a group key against an aggregate alias. The **single structural home is the parser** (`parser._validate_return_keys`), not the backend: every row shape (type-scan, edge-chain, OPTIONAL MATCH) is parsed through it before dispatch, so the refusal fires before any SQL runs and also at `Search` save validation. The backend can therefore assume unique keys. A RETURN of bare variables only is a graph envelope, which has no row keys, so `RETURN a, a` is not checked. **Known, deliberate behaviour (owner ruling 2026-12-03, Q10a):** a variable repeated in a bare-variable RETURN is accepted and has no effect. `RETURN a, a` returns exactly what `RETURN a` returns, each node once, because a graph envelope holds a set of nodes and edges, not columns, so nothing is dropped. Cypher would refuse it. Gryphon accepts it because the refusal exists to stop a silently lost column, and here none is lost. Before the 2026-12-03 ruling, duplicates collapsed **last-write-wins** (the `row[user] = …` overwrite), silently dropping every column but the last.

#### Scope boundary: rows, not envelopes

Graph-envelope serialization is **explicitly out of scope** and stays on its current sites, because it needs state the row plan does not carry: `_collect_graph_envelope` takes the original `PathPattern` and recovers **anonymous structural edges** that are not in `bindings` at all. Unifying envelopes would require a richer plan carrying structural hop descriptors — a larger design that is deferred until (a) the row backend has proven the plan object and (b) there is demand. Folding "rows-vs-envelope shaping" into this backend now would be the exact over-reach this requirement avoids; the earlier draft's claim that the backend owns envelope shaping is retracted.

#### Implementation

- **One `materialize_rows(plan)` entry point** owns the whole row tail: annotate group/aggregate expressions, `.values()`, `DISTINCT`, `ORDER BY` (tiebroken), `LIMIT`, uuid-stringify. It is a generalization of today's `_compute_rows`, reached by **every** row shape via the plan.
- **Layer A stays three shape-builders**, each producing a `MaterializationPlan`; the type-scan and OPTIONAL MATCH paths are refactored to build a plan and call `materialize_rows`, as `_execute_advanced` already does. The four inlined tails (`_project_node`'s projection loop, `_apply_order_limit_typescan`, the OPTIONAL MATCH inline tail, the duplicate uuid-stringify loops) are **deleted** (`GRY-ARCH-4`).
- **JSON projection is lowered to PostgreSQL, not walked in Python.** The type-scan tail walks nested `data`-lane fields in Python (`_resolve_envelope_path`'s `dict.get`) only because it was written independently of the WHERE lowering — which already resolves `n.data.tags.Project` to a Postgres JSON path via `_typescan_orm_path`. The plan's group-by descriptor reuses that same resolver, so a JSON scalar sub-key is projected in SQL through `.values(...)`. **Operator precision:** projection uses the **JSON-returning** transform (`->` / `#>`, Django `KeyTransform`) so the decoded Python type is preserved, *not* the text-returning `->>` / `#>>` (`KeyTextTransform`) that WHERE uses for string comparison — a live Django probe confirms `.values("tags__team")` lowers through `->`. Two behaviors are reproduced exactly (byte-identical), each pinned by a **new** scenario (below):
  - **Type fidelity:** a JSON number projects as `int`, not `"10"`; the declared schema (`GRY-SEM-1`) drives the expected type.
  - **Absent-key vs JSON-null:** the `dict.get` walk collapses missing-key and stored-JSON-`null` both to `None`; the `.values()` projection reproduces that collapse. The finer `GRY-SEM-3` distinction is **deferred** (Future), not smuggled into this refactor.
- **JSON RETURN-projection parity scenarios are authored *before* the code change** (`GRY-TEST-5`, the reproduce-first discipline). The existing JSON Gridkin scenarios are **WHERE-focused**; there is no RETURN-projection coverage, so "byte-identical" has no teeth until it exists. New scenarios pin the *current* executor's behavior for the **conformant** cases — a scalar sub-key projection, an absent key, a stored JSON `null`, and "walk into a scalar gives `None`" — as expected-correct, held invariant across the refactor.
- **The nested-container projection case is a *preserved non-conformance*, not blessed parity.** The type-scan Python path today returns a nested object/array for `RETURN n.data.tags` (a container value), which **violates `req-grid-gryphon-rows-5`** ("row values are primitives only") — a pre-existing spec-vs-code divergence this design surfaced. A parity scenario for the container case therefore **documents preserved current behavior explicitly labelled as a `req-grid-gryphon-rows-5` non-conformance**, not as endorsed semantics; the refactor keeps it byte-identical (it does not fix *or* worsen it), and reconciling the contract (enforce primitives-only by rejecting a container projection, or relax `rows-5`) is a separate, opt-in change named in Future. Canonizing the violation as "correct" is explicitly avoided.
- **The five lowering-ladder invariants (`req-grid-traversal-exec-lowering-2`) hold unchanged** — read-only alias, bind-parameterized values, dimension scoping, canonical-envelope normalization, capture visibility — the backend stays at rung 1. Deterministic-SQL discipline (`GRY-ARCH-9`, sorted `pk__in`, tiebroken `ORDER BY`) is applied once in the backend.
- **Behavior is byte-identical.** This changes *structure*, not results: every existing Gridkin expected-envelope (plus the new JSON-projection scenarios) stays green with **zero** oracle edits; captured-SQL snapshots may shift only where a tail emitted needlessly-different SQL, and each shift is eyeballed and oracle-confirmed before regeneration (`GRY-TEST-1/6`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-traversal-exec-row-materialization-1 | Single Row Backend | Implemented | One `materialize_rows(plan)` backend owns projection, DISTINCT, ORDER BY, LIMIT, and uuid-stringify for row projections; no dispatch function reimplements the row tail. | Rows only; envelopes out of scope |
| req-grid-traversal-exec-row-materialization-2 | Every Row Shape Routes Through It | Implemented | Type-scan, edge-chain (single- and multi-hop), and OPTIONAL MATCH reach row results through `materialize_rows`; each Layer-A builder produces a `MaterializationPlan`. | |
| req-grid-traversal-exec-row-materialization-3 | Plan Carries Resolved Descriptors | Implemented | The plan carries fully-resolved group-by expressions and aggregate expressions — including OPTIONAL MATCH's zero-preserving `Count(edge_path, filter=opt_q)` — so no shape-local state (filtered count, path prefix) bypasses the backend. | Closes the loose-`(queryset, bindings)` trap |
| req-grid-traversal-exec-row-materialization-4 | Old Row Tails Deleted | Implemented | `_project_node`'s projection loop, `_apply_order_limit_typescan`, the OPTIONAL MATCH inline tail, and the duplicate uuid-stringify loops are removed, not left as dead alternates. | `GRY-ARCH-4` |
| req-grid-traversal-exec-row-materialization-5 | Envelopes Explicitly Out Of Scope | Implemented | Graph-envelope serialization is unchanged and not routed through this backend; it needs structural (anonymous-edge) state the row plan does not carry. | Deferred to Future |
| req-grid-traversal-exec-row-materialization-6 | JSON Projected In Postgres | Implemented | Nested `data`-lane scalar projection compiles to a Postgres JSON extraction via the shared resolver using the JSON-returning transform (`->`/`KeyTransform`), not a Python `dict.get` walk and not the `->>` text transform. | |
| req-grid-traversal-exec-row-materialization-7 | JSON Type Fidelity Preserved | Implemented | A JSON scalar sub-key projects with its declared type (a JSON number is an `int`, not text), pinned by a new scenario. | |
| req-grid-traversal-exec-row-materialization-8 | Absent-Key vs JSON-Null Unchanged | Implemented | The Postgres projection reproduces the current collapse (missing key and stored JSON `null` both → `None`); the finer `GRY-SEM-3` distinction is deferred. | Keeps the refactor byte-identical |
| req-grid-traversal-exec-row-materialization-9 | JSON RETURN Parity Scenarios Authored First | Implemented | New Gridkin scenarios pin the *current* executor's RETURN-projection JSON behavior for the **conformant** cases (scalar sub-key, absent key, stored null, walk-into-scalar→None) **before** the code change, extending the regression net that "byte-identical" depends on. | Reproduce-first, `GRY-TEST-5` |
| req-grid-traversal-exec-row-materialization-10 | Cross-Cutting Feature Lands Once | Implemented | A row-level feature (DISTINCT, ORDER BY, LIMIT, a future SKIP / numeric aggregate) is implemented in the backend once and reaches every shape; a path cannot silently omit it. | Forecloses the DISTINCT-review P1a class |
| req-grid-traversal-exec-row-materialization-11 | Byte-Identical Behavior | Implemented | Every existing Gridkin expected-envelope, plus the new JSON-projection scenarios, stays green with zero oracle edits; SQL-snapshot diffs are audited one by one and oracle-confirmed before regeneration. | The refactor safety bar |
| req-grid-traversal-exec-row-materialization-12 | Rung-1 Invariants Hold | Implemented | The backend stays at rung 1; read-only alias, bind-parameterization, dimension scoping, canonical envelope, capture visibility, and deterministic SQL are preserved. | `req-grid-traversal-exec-lowering-2`, `GRY-ARCH-9` |
| req-grid-traversal-exec-row-materialization-13 | Container Projection Is Preserved Non-Conformance | Implemented | The nested-container projection case is pinned as *preserved current behavior labelled a `req-grid-gryphon-rows-5` non-conformance*, not blessed parity; the refactor neither fixes nor worsens it, and reconciliation is deferred to Future. | Does not canonize the violation |
| req-grid-traversal-exec-row-materialization-14 | DISTINCT Flag Fails Closed In Backend | Implemented | `materialize_rows` never silently ignores `plan.distinct`: an aggregate-bearing plan rejects with the aggregate message (`req-grid-gryphon-distinct-14`, the single structural home across every shape incl. OPTIONAL MATCH); a non-aggregate plan rejects "not implemented yet" until `req-grid-gryphon-distinct` wires the real `.values().distinct()`. Both fire before execution. | `plan.distinct` is unreachable via a query today (`ReturnClause` has no `distinct` field) but fails closed if set — never a silent no-op (`GRY-ARCH-3`); pinned by a below-service-layer backend test |
| req-grid-traversal-exec-row-materialization-15 | Output Key Order Preserved; Duplicate Output Keys Refused | Implemented | Row-dict key order is the RETURN order within each kind: group keys first, then aggregates. Two RETURN items in a row projection that resolve to the same output key are refused at parse (`GryphonParseError`, surfaced as `SearchExecutionError`) with a message naming the key and the `AS` remedy, before any SQL runs. An output key is the `AS` alias, else the unaliased path's last dot-step name, else its variable, so explicit aliases, implicit keys and aggregate aliases all collide alike. The parser is the single structural home, and a bare-variable graph-envelope RETURN is not checked. | HISTORY (2026-12-03): owner ruling Q8a. Until then duplicates collapsed last-write-wins, preserved byte-identically by the row-backend refactor, and rejection was named in Future. The footgun report that triggered the ruling came from writing agent-tool worked examples (`docs/misc/doc-dev-gryphon-wishlist.md`). Unifying the default key changed one reachable output: the edge-chain shape keyed an unaliased bracket-terminated path (`RETURN a.dimensions["k"]`) by its first step (`dimensions`), while type-scan, OPTIONAL MATCH and ORDER BY used the variable (`a`). All shapes now use the variable. Pinned by `TestGryphonDuplicateReturnKeys` in `tap_grid/tests/test_gryphon.py`. Follow-on (2026-12-03, owner ruling Q11a, tap#1558): that edge-chain path (`RETURN a.dimensions["k"]`) is now refused on every shape under -16, so the keying change has no reachable output today. |
| req-grid-traversal-exec-row-materialization-16 | RETURN Projection Boundary Not Widened, On Every Row Shape | Implemented | The resolvers RETURN shares with WHERE (`_typescan_orm_path`, `_resolve_orm_path`) are deliberately more permissive than a v1 RETURN projection: they accept bracket-key steps (`data.tags["k"]`) and multi-step walks into JSON-typed spine fields (`dimensions["k"]`, `dimensions.<k>`), both valid in a WHERE predicate. Routing RETURN through them MUST NOT widen the projectable surface on any row shape. One RETURN-side guard (`_reject_non_projectable_return_path`) runs on every non-aggregate RETURN item of a row projection in a pre-dispatch pass above the dispatch fork and before any LOOKUP is resolved, so no SQL runs on any shape; every row tail (type-scan plain and aggregate, edge-chain `_compute_rows`, OPTIONAL MATCH `_execute_optional_match`) calls it again as a backstop before the path is resolved. A path whose first step is not a dot-step (`x["name"]`) is refused by the same guard. It reproduces the pre-unification `_resolve_envelope_path` acceptance set (the `data` lane admits dot-steps only; spine fields are not walked into; the `display` lane is refused with the extended-layer hint), so the reject→accept boundary is byte-identical too, not only accepted results, and identical across shapes. MIN / MAX arguments are not projections and are not gated by it. | Byte-identical covers rejections, not just results; `GRY-ARCH-3`. Widening RETURN to match WHERE is Future. HISTORY (2026-12-03): owner ruling Q11a, tap#1558. Until then the guard ran on the type-scan tails only. The edge-chain and OPTIONAL MATCH tails resolved RETURN paths through the WHERE resolvers and accepted `x.data.tags["k"]`, `x.dimensions["k"]` and `x.dimensions.k` on a mandatory variable (with correct values; a boundary inconsistency that predates the row-unification refactor). They are now refused on every shape, and OPTIONAL MATCH gives the `display` lane the same extended-layer message as type-scan. Pinned by `TestGryphonReturnProjectionBoundaryEveryShape` in `tap_grid/tests/test_gryphon.py`. Follow-on (2026-12-03, review of PR 1574): the guard ran only in the row tails, after `_prepare_temporal` had read a LOOKUP row, so a single-hop query with a LOOKUP temporal filter and a refused path issued one SELECT before refusing; and the plain type-scan tail skipped a leading bracket step (`a["name"]`), dropping the column silently. Now a pre-dispatch pass (`_reject_non_projectable_return_paths`) refuses first and the tails all call the guard; pinned by `test_refused_return_path_issues_no_query` (every shape, including `x["name"]`) and `test_refused_return_path_runs_no_lookup_read` in `tap_grid/tests/test_gryphon_temporal_offset.py`. |

#### Future

- **Envelope-serialization unification.** Fold the ~5 envelope sites into a shared backend once there is demand — and only behind a richer plan that carries **structural hop descriptors** (the anonymous-edge state `_collect_graph_envelope` needs), proven first on the row plan.
- **Reconcile the `req-grid-gryphon-rows-5` container non-conformance.** The type-scan path returns nested containers for a container-valued projection, violating the primitives-only row contract. Resolve it deliberately — either enforce the contract (reject a container projection loudly) or relax `rows-5` — as a separate change with its own behavior-change budget, not inside this byte-identical refactor. (This is the reconciliation the DISTINCT container boundary, `req-grid-gryphon-distinct-6`, also points at.)
- **Widen RETURN projection to match WHERE.** RETURN projection is intentionally narrower than WHERE in v1 (dot-step `data` lane only; no multi-step walk into JSON-typed spine fields like `dimensions`). The unification revealed the asymmetry — WHERE and RETURN now share one resolver but RETURN gates the extra surface off (`req-grid-traversal-exec-row-materialization-16`). Aligning RETURN's accepted surface with WHERE's (bracket keys, `dimensions.<k>` projection) is a deliberate future capability with its own spec + Gridkin scenarios, not a side effect of this byte-identical refactor.
- **Absent-key vs JSON-null distinction** (`GRY-SEM-3`): a later, opt-in, oracle-first change to distinguish a missing key from a stored JSON `null` (via `#>` + `jsonb_typeof`), deliberately *not* bundled into this byte-identical refactor.
- Once `WITH` pipelining lands (`GRY-F-5`), the backend is the natural seam for per-stage `WHERE` attachment and value carry-through — designed toward, not built ahead of demand (`GRY-ARCH-6`).
- `req-grid-gryphon-distinct` lands as the first row feature *added into* this backend rather than across the four tails — the worked proof that the structure holds.


### Compiler Strategy
----
RID: `req-grid-traversal-exec-compiler`

Status: `Implemented`

TAP uses `lark` as the v1 parser library. The grammar file (`grammar.lark`) is the authoritative
syntax specification for gryphon.

#### Implementation

**Parser:** `lark` (pure Python, LALR(1) by default). Chosen over hand-rolling because the
grammar surface (MATCH/WHERE/RETURN, patterns, filters, combinators, bounded repetition, JSON
path access, `$vars`, `AS` aliases) is large enough that a grammar library pays for itself in
maintainability. Chosen over a full Cypher parser because a Cypher parser accepts `CREATE`,
`MERGE`, `SET`, `DELETE` — rejecting those semantically rather than at the grammar level
produces confusing errors for users writing valid Cypher that TAP does not support.

**Grammar file location:** `tap_grid/traversal/grammar.lark`

The grammar file is:
- the canonical, diffable record of what gryphon syntax TAP accepts
- checked in alongside the implementation
- referenced in tests as the parsing source of truth
- updated whenever the language surface changes; a grammar change is a spec change

**AST:** Lark tree is transformed into frozen Python dataclasses (defined in
`tap_grid/traversal/ast_nodes.py`) via a `lark.Transformer` subclass. The transformer is
the only place that interprets lark tree node names.

**Error surface:** Parse failures raise `TraversalParseError` (a `tap_grid.exceptions` subclass)
with a human-readable message and line/column information from lark.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-traversal-exec-compiler-1 | Lark Used As V1 Parser | Implemented | The v1 gryphon parser is implemented with the lark library. | |
| req-grid-traversal-exec-compiler-2 | Grammar File Is Spec Artifact | Implemented | `grammar.lark` is the authoritative gryphon syntax specification, checked in alongside the implementation. | |
| req-grid-traversal-exec-compiler-3 | Parse Tree Transforms To Frozen AST | Implemented | Lark tree output is transformed into TAP frozen dataclasses, not consumed directly. | |
| req-grid-traversal-exec-compiler-4 | Parse Errors Raise TraversalParseError | Implemented | Failed parses surface as `TraversalParseError` with message and position information. | |

#### Future
If TAP later needs a richer query planner (query optimization, multiple backends, cost
estimation), consider whether the grammar-to-AST step should produce a logical plan IR before
lowering to a physical plan. The physical-lowering step such an IR would target is governed by
the [Lowering Ladder](#lowering-ladder) (`req-grid-traversal-exec-lowering`) — the IR is the
structural seam, the ladder is the per-node lowering choice.


### Lowering Ladder
----
RID: `req-grid-traversal-exec-lowering`

Status: `Implemented`

When a query shape outgrows the Django ORM, the compiler escalates through a fixed,
graduated set of lowering mechanisms — the *lowering ladder*. The ladder exists so that
"reach for raw SQL" is a deliberate, ordered, reviewable decision rather than an ad-hoc one,
and so that every rung keeps the guarantees the ORM provides for free.

#### Background

gryphon does not compile to SQL directly — it compiles to Django ORM `QuerySet`s, and Django
renders the SQL (see `req-grid-traversal-exec-sql-capture`). The ORM is doing load-bearing work
beneath every query: bind-parameter safety, the `search_readonly` alias, dimension scoping, and
returning model instances the envelope serializers understand. Any mechanism that leaves the
ORM has to re-earn each of those by hand. The ladder makes the cost of each step explicit.

This requirement does not pre-build rungs 2–5. It records the *order to climb in* and the
*invariants that hold at every rung*, so that the variable-length-path (`WITH RECURSIVE`) and
`WITH`-pipelining work — both of which will need rung 4 — has a documented contract to lower
against. It is the future-seam discipline applied to compilation strategy: name the seams and
the selection order; build a rung only when a query shape forces it.

#### Implementation

**The lowering principle.** The compiler lowers a query to the **lowest rung that can express
it**. Each step up the ladder is a deliberate escalation that should be visible and justified in
review — never reached for as a convenience when a lower rung would do.

**The rungs.**

| Rung | Mechanism | Reach for it when | Cost |
| :---: | --- | --- | --- |
| 1 | Django ORM `QuerySet` composition (`.filter`, `.annotate`, `Count(filter=Q)`, `Exists`, `Subquery`, `Window`) | The query is expressible as ORM queryset composition. The default, and the only rung the current executor uses. | None beyond the ORM's own. |
| 2 | ORM + a `Func` / `Expression` subclass wrapping a PostgreSQL function | A built-in or custom PG function must appear in a `SELECT` expression (`jsonb_path_query`, a window function, a custom aggregate). | A small, reviewed `Func` subclass. Stays inside the ORM — no guarantee is lost. |
| 3 | A `RawSQL` expression embedded in an otherwise-ORM `QuerySet` | Exactly one expression cannot be said in the ORM, but the surrounding query can. | The raw fragment must be hand-parameterized; the rest of the query keeps the ORM's guarantees. |
| 4 | A hand-written SQL template executed via `connection` | The query *shape* is beyond the ORM — chiefly `WITH RECURSIVE` for variable-length paths, and `WITH`-clause pipelining with intermediate materialization. | The whole statement is hand-authored: parameterization, the read-only alias, and dimension scoping become the compiler's responsibility, not the ORM's. |
| 5 | A persistent stored **function** created by a migration, invoked from rung 2–4 | A rung-4 SQL body is genuinely reused across many queries and benefits from being parsed and planned once by PostgreSQL. | A second implementation language (PL/pgSQL or SQL) and a persistent schema object with its own migration lifecycle. See preconditions below. |

**Invariants — preserved at every rung, regardless of how low the query is lowered:**

1. **Read-only.** Execution runs on the `search_readonly` alias and mutates no persisted state
   (`req-grid-traversal-exec-scope.sec-1`).
2. **Parameterized values.** Caller and `$param` values are passed as bind parameters — never
   string-interpolated into SQL. A hand-written rung-4 CTE still parameterizes.
3. **Dimension scoping** is applied as it would be at rung 1.
4. **Canonical envelope.** Results still normalize to the canonical `{nodes, edges, rows}`
   envelope (`req-grid-traversal-exec-pipeline-4`).
5. **Capture-seam visibility.** The statement is still issued through `connection`, so
   `capture_sql()` records it (`req-grid-traversal-exec-sql-capture`). This is why the Gridkin
   expected-SQL snapshot discipline carries over unchanged to a raw-SQL backend — the snapshot
   simply grows; the validation harness does not care which rung produced the SQL.

The rung table is the memorable part; the invariant list is the load-bearing part. A rung is
only correctly used when all five invariants still hold.

**Rung 5 preconditions.** Rung 5 is the highest-cost rung and is gated, not forbidden:

- It is a stored **function**, never a stored **procedure**. A read-only language emits
  `SELECT`s, and a procedure cannot be `CALL`ed inside a `SELECT`; the read-only contract
  excludes procedures by construction, not by preference.
- The function body must be genuinely reused across multiple query shapes — a body used by one
  query belongs at rung 4.
- The function is managed as a first-class tracked artifact: created/altered by a Django
  migration, described by a spec requirement, and covered by a Gridkin (or equivalent)
  snapshot. A stored function that is tracked, specced, and tested is consistent with TAP's
  data-object-management posture; an untracked one is not.
- The residual cost — a second implementation language, and a persistent schema object whose
  migration lifecycle must order correctly against table migrations — is accepted explicitly in
  the requirement that introduces the function.

**Current state.** The executor uses **rung 1 exclusively**. Rungs 2–5 are the documented,
sanctioned escalation path; none is exercised yet. The first rung-4 use is anticipated when
variable-length paths or `WITH` pipelining land (Gryphon wishlist E1 / F1).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-traversal-exec-lowering-1 | Lowest-Rung Rule | Implemented | The compiler lowers a query to the lowest ladder rung that can express it; a higher rung is a deliberate, review-visible escalation. | |
| req-grid-traversal-exec-lowering-2 | Invariants Hold At Every Rung | Implemented | Read-only alias, bind-parameterized values, dimension scoping, canonical-envelope normalization, and capture-seam visibility are preserved at every rung. | The contract that keeps Gridkin valid across backends |
| req-grid-traversal-exec-lowering-3 | Rung 1 Is The Current Backend | Implemented | The current executor lowers exclusively to rung 1 (ORM querysets); rungs 2–5 are documented but unexercised. | |
| req-grid-traversal-exec-lowering-4 | Rung 5 Is A Stored Function, Gated | Implemented | If rung 5 is reached it is a PostgreSQL function (never a procedure) and satisfies the rung-5 preconditions: cross-query reuse, first-class tracked-artifact management, explicit cost acceptance. | |

#### Future

- Publish per-construct lowering rules (which gryphon shape lowers to which rung) once rung 4
  is first exercised — this dovetails with the `req-grid-traversal-exec-pipeline` Future note.
- When a logical plan IR is introduced (`req-grid-traversal-exec-compiler` Future), each plan
  node's lowering step selects a rung against this ladder; the ladder becomes that step's
  contract.
- Revisit whether a PostgreSQL graph extension (e.g. Apache AGE) belongs as a distinct backend
  rather than a sixth rung, if reachability queries outgrow hand-written recursive CTEs
  (Gryphon wishlist E3).


### gryphon Safety Scope
----
RID: `req-grid-traversal-exec-scope.sec`

Status: `Implemented`

gryphon execution is a security-sensitive read surface and must remain constrained to
TAP-approved graph data and read-only execution.

#### Implementation

gryphon execution must:

- remain read-only (all queries run on the `search_readonly` DB alias)
- stay scoped to TAP-managed graph data
- reject unsupported clauses or functions at parse time rather than runtime
- validate runtime inputs before backend execution
- preserve TAP control over result normalization and execution limits

gryphon text must not be treated as arbitrary SQL, arbitrary Python, or arbitrary
database-native graph syntax supplied by the caller.

**Read-only-alias enforcement is incomplete on the live path (finding, 2026-07-08).** The
2026-07-08 security sweep found that the production raw endpoint (`tap_api/routers/gryphon.py`)
calls `execute_gryphon_raw` with no `db_alias`, defaulting to the **writable `default`**
connection rather than `search_readonly`. It is harmless *today* only because the ORM emits
`SELECT`-only SQL — but it means the read-only backstop the security design assumes (a write
trips SQLSTATE 25006 and a Flaw; the resource GUCs and future DB grant ride the search role)
is **not engaged on the live raw path**. `scope.sec-5` below makes read-only-alias binding a
requirement of *every* entrypoint, not a default a caller can silently omit. **This is
classified as an immediate bug fix, not deferred hardening** — the one-line router change
(bind the read-only alias) lands in the first remediation commit, ahead of the larger guard
build, because it is the precondition that makes every other backstop actually bind on the
live path.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-traversal-exec-scope.sec-1 | Read Only | Implemented | gryphon execution does not mutate persisted TAP state. | ORM emits SELECT-only; alias binding hardened by `scope.sec-5` |
| req-grid-traversal-exec-scope.sec-2 | Tap Scope Only | Implemented | gryphon compilation and execution stay scoped to TAP-approved graph data. | |
| req-grid-traversal-exec-scope.sec-3 | Unsupported Syntax Rejected At Parse | Implemented | Unknown or disallowed gryphon constructs are rejected at parse time, not runtime. | |
| req-grid-traversal-exec-scope.sec-4 | Inputs Validated Before Execution | Implemented | Runtime inputs are validated before the backend plan runs. | |
| req-grid-traversal-exec-scope.sec-5 | Every Entrypoint Binds The Read-Only Alias | Implemented | Every Gryphon execution entrypoint — including the raw API router — routes through the read-only search connection; the read-only alias is not an omittable caller default. Closes the writable-`default`-connection finding, so the write-block guard, resource GUCs (`req-grid-traversal-exec-resource-bounds.sec`), and DB grant (`req-grid-search-readonly-role.sec`) actually bind on the live path. | The load-bearing surprise. |

#### Future
Document backend-specific guardrails once TAP chooses its first concrete traversal compiler
target beyond ORM.


### Opt-In Searchability Gate
----
RID: `req-grid-traversal-exec-searchable.sec`

Status: `Proposed`
Tags: `Security`

`req-grid-traversal-exec-scope.sec-2` requires Gryphon to "stay scoped to TAP-approved
graph data." This requirement makes "approved" **explicit and default-deny**: a
`BaseModel` type is resolvable as a Gryphon query type only if it opts in. Being a grid
model is necessary but not sufficient to be *searchable* — internal grid tables (batch
bookkeeping, the scheduler's own tables, any future plugin's private tables) exist on the
spine but should not be reachable through the query surface. The gate is the single source
of truth from which the field-path relation guard
(`req-grid-traversal-lang-relation-guard.sec`) and the least-privilege DB role
(`req-grid-search-readonly-role.sec` / `req-boot-search-role`) all derive their notion of
"searchable."

#### Background

Today the model is opt-*out*: every registered `BaseModel` type is silently searchable,
and a type is only kept out of Gryphon by *not existing* — there is no way to say "this
grid table is internal." That is fail-open: forgetting to exclude a table exposes it (the
`Batch.actor` finding behind `req-grid-traversal-lang-relation-guard.sec` is exactly this —
`batch` is searchable only because nobody said otherwise). Inverting to opt-in makes
forgetting *safe*: a new table is invisible to Gryphon until it deliberately asks to be
searchable. This is the reversibility doctrine (`req-sec-reversibility`) —
over-restriction relaxes cheaply (add the flag), omission retrofits expensively (a live
read primitive). It also matches the graph-native precedent (Neo4j label-level
`GRANT TRAVERSE`, default-deny) and the app-layer allowlist pattern (Hasura).

#### Implementation

- **Declaration (Layer 0).** A class-level `GRYPHON_SEARCHABLE: ClassVar[bool]` on
  `BaseModel`, defaulting to `False`. A concrete subclass opts in by setting it `True`. The
  flag is collected at `__init_subclass__` time — the same hook that already registers
  `ENTITY_TYPE` — into a searchable-type registry, so the searchable set is a computed
  property of the model layer, not a hand-maintained list. (v0 is a boolean; a richer
  per-field/per-lane policy is future work below.)
- **Enforcement (Layer 1).** The Validate stage of the pipeline
  (`req-grid-traversal-exec-pipeline`, step 3 — "check node labels and edge types against
  the registry") consults the searchable registry: a labelled `MATCH (n:type)` on a
  non-searchable type is rejected exactly as an unknown type is. A labelless
  `MATCH (n)` (`req-grid-traversal-lang-bare-match`) unions only the searchable node types.
- **Discovery.** The searchable flag is surfaced through the **existing** registry-backed
  type-discovery surface as one more capability bit — the surface an AI already queries to
  learn what types and schemas exist. No new grid table is introduced; AI reads "what can I
  search?" from the type catalog it already reads. On-grid materialization of the searchable
  set (a subgrid table) is deliberately deferred (see Future).
- **Default posture for existing types, recorded in a classification ledger.** Migrating to
  this gate is a deliberate, reviewed act: each existing `BaseModel` type is explicitly
  classified — **searchable**, **intentionally-not-searchable**, or **internal-only** — with a
  one-line rationale, in a small committed ledger (a doc table keyed by type). The ledger is
  what prevents a future "set `GRYPHON_SEARCHABLE = True` everywhere" sweep: a type becomes
  searchable only by a reviewed ledger row, not by a blanket edit. Internal bookkeeping types
  (e.g. `batch`) are classified intentionally-not-searchable, closing the finding at the type
  level before the field level even matters. The ledger is a review aid; the `ClassVar` on the
  model remains the machine-authoritative source (the two are reconciled by `sec-6`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-traversal-exec-searchable.sec-1 | Default Deny | Proposed | A `BaseModel` subclass is not Gryphon-searchable unless it sets `GRYPHON_SEARCHABLE = True`; the default is not-searchable. | Fail-closed. |
| req-grid-traversal-exec-searchable.sec-2 | Non-Searchable Type Rejected | Proposed | A labelled `MATCH` on a registered-but-non-searchable type is rejected at the Validate stage with a clear error, exactly as an unknown type is. | |
| req-grid-traversal-exec-searchable.sec-3 | Bare Match Unions Only Searchable Types | Proposed | Labelless `MATCH (n)` scans and unions only the searchable node types, never internal ones. | Consumes the searchable registry. |
| req-grid-traversal-exec-searchable.sec-4 | Searchable Set Is Discoverable | Proposed | The searchable flag is exposed through the existing registry-backed type-discovery surface, so an AI/consumer can enumerate searchable types without reading code or new tables. | Player-3 legibility. |
| req-grid-traversal-exec-searchable.sec-5 | New Types Fail Closed | Proposed | A newly added `BaseModel` type (core or plugin) is not searchable until it explicitly opts in; forgetting to classify a table leaves it invisible, not exposed. | The opt-out→opt-in inversion. |
| req-grid-traversal-exec-searchable.sec-6 | Classification Ledger Reconciles With The Flag | Proposed | Every core graph type appears in the classification ledger (searchable / intentionally-not / internal-only) with a rationale, and a check asserts the ledger agrees with each type's `GRYPHON_SEARCHABLE` value, so neither drifts and a blanket opt-in is not possible without a reviewed ledger row. | Avoids a future "set True everywhere" sweep. |

#### Future

- **On-grid materialization.** Projecting the searchable registry to a subgrid grid table
  (one read path with FLIP/history/authz) is the North-Star direction but is not worth the
  scope/spec cost today — AI already learns searchable types from the existing type catalog.
  Converge later, not upfront.
- **Per-field / per-lane granularity.** A richer policy than a boolean (expose these data
  keys, deny that column/relation declaratively — the PostGraphile/Neo4j column-level model)
  can extend `FIELD_CRUD_SCHEMA`. v0 is boolean + the relation guard.
- **Persisted / safelisted app-authored queries.** A separate trust surface from *type*
  searchability: privileged, app-authored Gryphon queries (dashboard panels, plugin-shipped
  views) registered and code-reviewed once, then invoked by ID — the "trusted documents"
  pattern (Apollo safelisting / GraphQL persisted queries). This is the trust tier that the
  deferred cost gate (`req-grid-traversal-exec-resource-bounds.sec`) exempts, but it is a
  first-class capability in its own right: it lets ad-hoc user-authored queries be gated
  harder (cost gate, tighter searchable set) while trusted app-authored views run unimpeded.
  Deferred until there is a real population of app-authored views to register.


### Read Scope

RID: `req-grid-traversal-exec-read-scope`

Status: `Partially Implemented`

Every Gryphon read is evaluated under exactly one **read scope**, and that scope is applied
at every relation the compiled query touches: the root relation, every joined edge, and both
endpoint entities of every edge. The default scope, `LiveNow`, excludes tombstoned nodes and
edges. Widening the scope is an explicit, caller-declared act; a query can never widen its
own scope.

#### Background

Tombstoning is intrinsic to the grid's data model (`Entity.deleted_at`,
`req-grid-entity-tombstone-managers`), so it must be intrinsic to search. Until this
requirement, Gryphon had no liveness mechanism of its own: `executor.py` contained no
`deleted_at` predicate and no `.live()` call. Liveness was a side effect of Django's default
manager (`LiveManager`), which filters only the **root** model of a queryset. Two classes of
read escaped it:

- queries rooted at the spine (`Entity.objects`, unfiltered by design): the labelless type
  scan (tap#802);
- any relation reached through a join: edge-chain hops ≥ 1 (`…__edges_out` / `__edges_in`),
  chain endpoints, the NOT EXISTS inner pattern, and OPTIONAL MATCH's
  `Count(filter=Q(entity__edges_*…))` (tap#811). A retired edge in hop 1 of a two-hop
  pattern was returned while the same edge in hop 0 was not.

Every correct site was correct by accident of which model it started from. Per `GRY-ARCH-4`
the fix is structural: one place defines what a read may see, every read builds from it, and
a check makes an unscoped read fail before it executes.

Endpoint liveness is today also upheld by a write-time rule (no live edge onto a
tombstone, tap#609). The read scope does not rely on it: a read filters endpoints itself, so
a grid that violates the write rule (a race, a direct import, a future bug) still reads
consistently.

#### Delivery

Ruled 2026-09-25 (register r156, Q92b): the requirement ships in two parts.

- **Part 1 — the engine** (this requirement's `Implemented` ACIDs): the scope module, every
  dispatch path built from it, the compiled-query check, the static guard, the registry
  check, and targeted repro tests for tap#811 in `tap_grid/tests/test_gryphon_read_scope.py`.
- **Part 2 — the property campaign** (follow-up, not started): a Gridkin property campaign
  that retires a random node or edge under every supported pattern shape
  (`req-grid-traversal-exec-read-scope-10`), and the SQL-snapshot re-audit that goes with it
  (`req-grid-traversal-exec-read-scope-11`).
- **Moved into Part 1** (ruled 2026-09-26, register r159-r166, Q99a/Q101a): the playground
  re-snapshot and its pin. The corpus pins exact SQL text and the Part 1 engine changes the
  emitted SQL of every edge-bearing shape, so Part 1 could not merge green without them.
  `gryphon_playground` v0.6.2 carries the regenerated `.sql.txt` snapshots (53 files, no
  `*.expected.json` change), and the `core_ci` and `soak` boot profiles pin it. Regenerating
  the text is not the one-by-one audit `-11` asks for, so `-11` stays Proposed.

#### Implementation

- **`ReadScope`** (`tap_grid/gryphon/read_scope.py`): a frozen value with one implemented
  variant, `LiveNow` (the default, `DEFAULT_SCOPE`). The temporal variants `AsOf` / `Between`
  are declared and refuse construction (`req-grid-traversal-exec-temporal-scope`), so nothing
  can fall back to `LiveNow` in their place. `require_scope` is the one place a caller's
  scope is accepted; today it accepts `LiveNow` only.
- **Base relations** — the only querysets Gryphon may start from:
  - `node_relation(scope, model=None, *, db_alias)` — typed model rows, or spine rows when
    `model` is `None`, with the scope predicate applied (`LiveNow`: `deleted_at IS NULL` on
    the spine, `entity__deleted_at IS NULL` on a typed model).
  - `edge_relation(scope, *, db_alias)` — `Edge` rows with the scope predicate on the edge's
    own entity **and** on both endpoints.
  - `refetch_nodes(scope, ids, *, db_alias)` / `refetch_edges(scope, ids, *, db_alias)` — the
    envelope re-fetches, so a re-hydration can never widen the answer.
- **Scoped joins** — `reverse_edge_path(entity_path, direction)` builds every multi-valued hop
  path, and `edge_scope_filters(scope, edge_path)` / `node_scope_filters(scope, entity_path)`
  return the predicate for a joined edge (`{p}__entity__deleted_at__isnull`) or endpoint
  (`{q}__deleted_at__isnull`). The edge-chain builder merges them into the **same**
  `filter()` call as the hop's other conditions (see *Design notes*). The NOT EXISTS inner
  pattern reuses the chain builder, with its correlation and WHERE folded into that call too;
  OPTIONAL MATCH puts both predicates into its `Count(filter=Q(...))`.
- **Explicit widening** — `execute_gryphon_raw(..., scope=...)` and `explain_gryphon_raw(...,
  scope=...)`. Callers pass nothing and get `LiveNow`; the stored-Search path always runs
  `LiveNow`.
- **Rung**: lowers to rung 1 (ORM `QuerySet` composition); the predicates are plain field
  lookups. No rung escalation.
- **Enforcement, primary — a compiled-query check.** Every base relation is a scope-checked
  queryset: immediately before it executes (iteration, `values()`, `count()`, `exists()`,
  `iterator()`, …) a clone is compiled — compiling issues no SQL, and it adds the joins that
  only appear at compile time (`select_related`, `order_by` across a relation) — and its
  `query.alias_map`, and every subquery's, is walked. Every spine (`tap_entity`) alias must
  carry the active scope's predicate (for `LiveNow`, `deleted_at IS NULL`) ANDed into the
  WHERE tree — a predicate under an OR or a NOT does not count. Every grid-table alias
  (`tap_edge` and every typed table) must be bound to a scoped spine alias for its own
  entity: joined from it on `entity_id`, or joined to it on `entity_id`. The one other place a
  predicate is accepted is an aggregate's `FILTER` clause, and only when every aggregate in
  the query carries it and no non-aggregate expression reads the alias (OPTIONAL MATCH's
  zero-preserving count). A missing predicate is a fail-closed `SearchExecutionError`, not a
  warning. This checks the property itself — "every relation read is scoped" — so it holds
  however the queryset was built. It is the liveness sibling of the Proposed table-scope guard
  (`req-grid-traversal-exec-table-guard.sec`) and shares its seam.
- **Enforcement, secondary — a static guard** (`gryphon-read-scope`,
  `tap_grid/guards/gryphon_read_scope.py`): an AST check over `tap_grid/gryphon/**` that flags
  manager access (`.objects`, `.all_objects`, `._base_manager`, `._default_manager`) and
  reverse-edge lookup strings (`edges_out` / `edges_in`, docstrings exempt) outside
  `read_scope.py`. It catches the common mistake at review time; the runtime check above is
  what makes the guarantee.
- **Registry check** (`tap_grid.E005`, `tap_grid/checks.py`): a Django system check that every
  registered grid model's default manager, and its `objects`, is exactly `LiveManager`. Gryphon
  no longer depends on it, but every other application read does, and an override would return
  tombstones with no error (ruled 2026-09-25, register r156, Q93).
- **Widening is capability-gated.** Accepting any scope other than `LiveNow` requires a
  dedicated capability (named when the first temporal scope is built, e.g. a history-read
  capability distinct from `grid.read`), checked in `require_scope` before execution. Until
  then no widening scope exists to accept.

#### Design notes

Three questions the design review raised, answered here so the code is checkable against them.

- **Same-join binding.** Django resolves every lookup inside ONE `filter()` call against one
  set of joins, but a later `filter()` over a multi-valued relation (`edges_out`, `edges_in`)
  adds a fresh JOIN. So the scope predicates for hop k ≥ 1 (the hop's edge entity and its new
  endpoint) go into the same `filter()` as that hop's edge type, labels, inline maps, WHERE
  predicate and — for a NOT EXISTS inner — the `OuterRef` correlation. Before this change the
  correlation and the inner WHERE were applied in separate `filter()` calls, which for a
  correlated node past the inner root edge bound them to a second JOIN of any edge onto that
  node — a wrong answer independent of liveness, fixed here as a consequence of this rule and
  pinned by `test_not_exists_correlates_on_the_structural_hop`. OPTIONAL MATCH's predicates
  live in one `Q` inside `Count(filter=...)`, which Django resolves against the join the count
  itself creates. The compiled-query check verifies the binding rather than trusting it: a
  predicate that landed on a second alias leaves the hop's own alias unscoped, and the read is
  refused.
- **Endpoint filtering does not change live answers.** `Edge.from_entity` / `to_entity` are
  non-null foreign keys with `on_delete=CASCADE`, so the INNER JOIN each endpoint predicate
  adds matches exactly one row for every edge; on a grid with no tombstones the predicate is
  true for every row, and the result is unchanged. The cost is two primary-key joins per root
  edge (a later hop adds one, for its new endpoint; the shared endpoint is already joined).
  Django emits the join to a later hop's own entity as `LEFT OUTER` (it promotes joins under
  an `isnull=True` lookup); with `deleted_at IS NULL` in the WHERE that is equivalent to an
  inner join, because `Edge.entity` is a non-null foreign key and the row always exists.
  Verified by the repro suite's non-vacuity tests and by the Gridkin corpus reporting no
  envelope change on live data (Part 2 owns the full audit).
- **Runtime check first, static guard second.** A syntactic check cannot promise the property:
  a lookup can be assembled at runtime, a helper can return a manager, and `select_related`
  adds joins only at compile time. The compiled query is where the property either holds or
  does not, so the runtime check is the enforcement and the guard is a cheap review-time net.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-traversal-exec-read-scope-1 | Default Scope Is LiveNow | Implemented | A Gryphon read with no declared scope runs under `LiveNow`. | |
| req-grid-traversal-exec-read-scope-2 | Root Relations Are Scoped | Implemented | Labelled scans, labelless (spine) scans, edge-chain roots and OPTIONAL MATCH roots exclude tombstoned nodes/edges. | Subsumes tap#802 |
| req-grid-traversal-exec-read-scope-3 | Joined Edges Are Scoped | Implemented | A tombstoned edge at any hop of a multi-hop pattern, in either direction, is never matched. | tap#811 |
| req-grid-traversal-exec-read-scope-4 | Endpoints Are Scoped | Implemented | A live edge whose endpoint is tombstoned is never matched, independent of the write-time rule. | Read does not rely on tap#609 |
| req-grid-traversal-exec-read-scope-5 | Subqueries And Counts Are Scoped | Implemented | NOT EXISTS inner patterns and OPTIONAL MATCH counts ignore tombstoned edges and endpoints. | |
| req-grid-traversal-exec-read-scope-6 | Re-Fetch Cannot Widen | Implemented | Envelope re-fetches apply the same scope as the query that produced the ids; rows and envelope never disagree about a retired element. | |
| req-grid-traversal-exec-read-scope-7 | Same-Join Binding | Implemented | Scope predicates on a multi-valued join are applied in the same `filter()` as the hop's other conditions, so they bind to the hop's own JOIN; the compiled-query check refuses a read where they did not. | Verified by `-9`, not by snapshot text |
| req-grid-traversal-exec-read-scope-8 | Widening Is Explicit | Implemented | Only a caller-supplied scope widens a read; no query text can, and a scope the build cannot execute is refused before the query is parsed. | Recording the applied scope in diagnostics waits for the compiled trace (see Future) |
| req-grid-traversal-exec-read-scope-9 | Unscoped Read Fails Closed At Execution | Implemented | A compiled Gryphon queryset in which any spine alias, or any grid-table alias's own entity, lacks the active scope's predicate raises `SearchExecutionError` before it executes, regardless of how the queryset was built. | Checks the property, not the syntax |
| req-grid-traversal-exec-read-scope-12 | Static Guard Flags Unscoped Relations | Implemented | The `gryphon-read-scope` guard flags manager access, `_base_manager` / `_default_manager`, and reverse-edge lookups in `tap_grid/gryphon/**` outside the scope module. | Secondary to -9 |
| req-grid-traversal-exec-read-scope-13 | Widening Requires A Capability | Proposed | A scope other than `LiveNow` is accepted only when the caller holds a dedicated capability, checked before execution; `grid.read` alone never widens. | Built with the first widening scope; today every non-`LiveNow` scope is refused |
| req-grid-traversal-exec-read-scope-14 | Grid Models Default To LiveManager | Implemented | A Django system check (`tap_grid.E005`) errors when any registered grid model's default manager, or its `objects`, is not exactly `LiveManager`. | Ruled r156 Q93 |
| req-grid-traversal-exec-read-scope-10 | Property Coverage By Shape | Proposed | A Gridkin property campaign retires a random node or edge under every supported pattern shape; engine and oracle agree and no tombstoned element appears. | Part 2 |
| req-grid-traversal-exec-read-scope-11 | Live Results Unchanged | Proposed | Every existing Gridkin expected envelope stays green; SQL-snapshot diffs are only the added scope predicates, audited one by one. | Part 1 re-snapshotted (playground v0.6.2); the one-by-one audit is Part 2 |

#### Future

- Part 2 (above): the Gridkin property campaign and the snapshot re-audit, with the playground
  release and pin bump that carry them.
- Temporal scopes (`AsOf`, `Between`): `req-grid-traversal-exec-temporal-scope` (Proposed).
- Record the applied scope in the compiled trace's `policies[]` once that artifact exists
  (`req-grid-traversal-exec-compiled-trace`, Backlog).
- Scope as a `Search` attribute for stored searches (after a history/audit consumer exists).

### Temporal Read Scope

RID: `req-grid-traversal-exec-temporal-scope`

Status: `Proposed` (backlog — design recorded, not scheduled)

History-based search — the grid as of an instant, or across a window — extends
`ReadScope` with `AsOf(t)` and `Between(t1, t2)`. It reuses the read-scope choke point: the
same base relations and scoped joins, with the base relation swapped to history rows and the
liveness predicate replaced by a validity-at-`t` predicate. It builds on
`spec-grid-history.md`'s `as_of` / `between` / `latest_before` primitives rather than a
separate history access path.

Known design constraints, recorded so the choke point is not built in a way that blocks them:

- **The entity spine has no history table** (`Entity`, `tap_grid/models.py:259`, is a plain
  model; typed models and `Edge` carry `HistoricalRecords`). A labelless scan as of `t`, and
  spine fields (`name`, `entity_type`) as of `t`, need either a spine history table or a
  validity window derived from typed history rows. This is the blocker to resolve first.
- **Edges need a validity interval** per hop, from their historical rows or their entity's
  created/deleted times, applied exactly where `LiveNow` applies its predicate.
- **Re-fetch sites must carry the scope**, or an as-of query re-hydrates current rows.
- **`Between` returns versions, not one state**, so row and envelope shapes need a version
  dimension. Deferred design question; the scope primitive does not block it.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-traversal-exec-temporal-scope-1 | Temporal Variants Rejected Until Built | Implemented | Constructing `AsOf` or `Between` raises a clear not-implemented error; no read silently falls back to `LiveNow`. | Fail closed |

### Compiled-Query Table-Scope Guard
----
RID: `req-grid-traversal-exec-table-guard.sec`

Status: `Proposed`
Tags: `Security`

The searchability gate (`req-grid-traversal-exec-searchable.sec`, at Validate) and the
field-path relation guard (`req-grid-traversal-lang-relation-guard.sec`, at Compile) both
enforce scope on query *intent* — the type label and the field path — *before* SQL exists.
Because they operate on intent, they are shape-specific: every MATCH shape, predicate
walker, and future capability is a place a gap could reappear. This requirement adds a
third, **shape-agnostic** check on the *emitted query itself*: at the Execute stage, before
any queryset is materialized, the set of tables it will read must be within the allowlist —
otherwise the query is blocked and a `security` Flaw is emitted. It is the belt-and-
suspenders that catches a scope escape no matter which dispatch shape produced it.

#### Background

The gate checks the type; the relation guard checks the path — both on query *intent*. This
guard inspects the **compiled query's table set** — Django's `query.alias_map`, the join
metadata the ORM resolved from the queryset. That is much closer to ground truth than intent
(it reflects what the compiler actually built, across every walker and dispatch shape), but
it is still a Django-internal *pre-execution* view, **not** literally the tables PostgreSQL
will touch: annotations, subqueries, and any lowering rung above the ORM can introduce table
references the top-level `alias_map` does not enumerate. So the guard is a strong
shape-agnostic compiler check, and it is *validated against the emitted SQL* (`sec-6`) so the
two cannot silently diverge. A resolver gap (an unaudited walker, a new MATCH shape, an
OPTIONAL MATCH edge case) that builds an out-of-scope join is caught here regardless of *how*
the query was built. It is the same "check the answer, not the intent" discipline TAP already
uses in the model-based reference oracle for correctness, applied to scope. The three checks
share one allowlist but fail independently — the whole point of defense in depth.

#### Implementation

- At the Execute stage (`req-grid-traversal-exec-pipeline`, step 5), before a queryset is
  evaluated, a guard enumerates its referenced tables from Django's `query.alias_map`
  (structured join metadata, **not** the SQL string — so it is precise about the compiler's
  join set and cannot be evaded by SQL formatting) and asserts each table is within the
  allowlist: the tables of every `GRYPHON_SEARCHABLE` model plus the spine tables
  (`tap_entity`, `tap_edge`, `tap_entity_type`, `tap_dimension`). This is the **same
  derived set** as `req-grid-traversal-exec-searchable.sec` and
  `req-grid-search-readonly-role.sec` — one source of truth, three enforcement points.
  The single source is the grid-table classification and its derivation module
  (`req-grid-table-classification.sec`, `spec-grid-security.md`); this guard MUST consume
  `tap_grid/grid_tables.py` rather than derive its own set.
- **Because `alias_map` is a pre-execution ORM view, it is cross-checked against the emitted
  SQL** (`sec-6`): the Gridkin SQL snapshots already capture the final SQL for every scenario,
  so a CI check parses the table references out of the captured SQL (including those inside
  annotations and subqueries) and asserts they are a subset of what the `alias_map` guard saw.
  A mismatch — a table in the SQL the guard did not enumerate — is a **fail-closed** error,
  not a warning: it means the guard has a blind spot and must be fixed before the shape ships.
  The DB grant (`req-grid-search-readonly-role.sec`) is the layer that ultimately backstops
  any such blind spot on the live path.
- The row-materialization unification (`req-grid-traversal-exec-row-materialization`) already
  funnels every row-projection queryset through one backend (`materialize_rows`), making this
  a near-single chokepoint; the remaining graph-envelope `list(qs)` sites carry the same
  guard call. A shared helper is invoked at each queryset-materialization point.
- A table outside the allowlist raises `SearchExecutionError` and emits a `security` Flaw
  (offending table, query, actor) **before** the query executes — apply-or-reject, loud
  (`GRY-ARCH-3`), never a silent trim of the offending join.
- The guard's decision (tables touched; within-scope true/false) is surfaced in the
  compiled-trace artifact (`req-grid-traversal-exec-compiled-trace`, ACID `-7`) as policy
  metadata, so the scope decision is auditable and reviewable alongside the SQL.

#### Defense in depth — three layers, one allowlist

1. `req-grid-traversal-lang-relation-guard.sec` — the illegal path **cannot be expressed**.
2. **This guard** — if it is somehow expressed, the compiled query is **blocked before
   execution**.
3. `req-grid-search-readonly-role.sec` — if it is somehow executed, PostgreSQL **denies** it.

This guard and the DB role enforce the identical allowlist by different means: this one in
application code (a loud, attributable, in-app Flaw at the exact callsite), the DB role at
the database (absolute, un-bypassable). Neither makes the other redundant — the app guard
names *what* and *who* precisely; the DB grant holds even against a raw-SQL path the app
guard cannot see.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-traversal-exec-table-guard.sec-1 | Tables Checked Before Execution | Proposed | The set of tables a queryset references is enumerated (from `query.alias_map`) and checked before the queryset is materialized. | Pre-execution, not post. |
| req-grid-traversal-exec-table-guard.sec-2 | Out-Of-Scope Table Blocked And Flagged | Proposed | A query referencing any table outside the searchable + spine allowlist raises `SearchExecutionError` and emits a `security` Flaw before execution. | Loud, not a silent trim. |
| req-grid-traversal-exec-table-guard.sec-3 | Shape-Agnostic Coverage | Proposed | The check runs on every row and graph-envelope dispatch path, independent of MATCH shape, so a resolver gap in any shape is still caught. | Belt-and-suspenders. |
| req-grid-traversal-exec-table-guard.sec-4 | Same Allowlist As Gate And Grant | Proposed | The allowed table set is the searchable-registry-derived model tables plus the spine, identical to `req-grid-traversal-exec-searchable.sec` and `req-grid-search-readonly-role.sec`. | One source of truth. |
| req-grid-traversal-exec-table-guard.sec-5 | Structured, Not String-Parsed | Proposed | The guard's table extraction reads Django's `alias_map`, not the rendered SQL text, so it is precise about the compiler's join set and not evadable by formatting. | |
| req-grid-traversal-exec-table-guard.sec-6 | Guard Cross-Checked Against Emitted SQL | Proposed | A CI check parses table references from the captured final SQL of every Gridkin snapshot (including annotations and subqueries) and asserts they are a subset of what the `alias_map` guard enumerated; any table the guard missed is a fail-closed error, not a warning. | Closes the `alias_map`-is-pre-execution blind spot; the DB grant backstops it live. |

#### Future

- **Connection-layer variant.** A `search_readonly` `connection.execute_wrapper` (sibling to
  the write-block guard) that extracts tables from raw SQL would catch lowering rungs above
  the ORM (rung ≥ 4, raw SQL / stored functions — `req-grid-traversal-exec-lowering`) that
  the `alias_map` check cannot see. Deferred until a rung above 1 exists.
- **Column-level scope.** Blocking a specific column even within an allowlisted table ties to
  the future per-field searchability policy (`req-grid-traversal-exec-searchable.sec` Future);
  v0 is table-level.


### Query Resource Bounds
----
RID: `req-grid-traversal-exec-resource-bounds.sec`

Status: `Proposed`
Tags: `Security`

The scope guards above stop a Gryphon read from touching data it should not. This
requirement stops a Gryphon read — legitimate in scope but pathological in cost (a
cartesian product, an unindexed scan, an accidental full-table sort) — from **consuming
unbounded resources**. It is a availability/DoS backstop, orthogonal to the confidentiality
guards, and it caps the *damage* rather than predicting it: a runaway is killed at a hard
time / disk / memory / row ceiling no matter what query shape produced it.

v0 is **hard native backstops only**. A pre-execution cost gate (estimate the plan cost and
refuse an over-budget query before it runs) is a real and well-precedented technique, but it
is deliberately **deferred** — see [Deferred: pre-execution cost gate](#deferred-pre-execution-cost-gate).

#### Background

PostgreSQL has no in-core per-query resource governor (unlike Oracle's Resource Manager or
Greenplum/Citus resource groups); the [PostgreSQL wiki](https://wiki.postgresql.org/wiki/Priorities)
states plainly that limiting per-query resource consumption "needs to be implemented at the
operating system level." What core *does* offer is a set of targeted caps that, pinned to
the least-privilege search role, bound each axis of resource consumption:

- **Time** — `statement_timeout` (per-statement wall-clock) and `lock_timeout` (time spent
  blocked on a lock). These are the universal managed-Postgres baseline.
- **Disk** — `temp_file_limit`: a hard per-session cap on temp files (sort/hash spill); a
  query that exceeds it is **canceled**. This is the one native "you may not consume
  unbounded resources → aborted" lever, and it catches exactly the runaway sorts / hash
  joins / cartesian products a cost attack produces.
- **Memory** — `work_mem` (+ `hash_mem_multiplier`): the per-operation memory ceiling before
  spilling to disk. A throttle, not a hard cap (a plan with several sort/hash nodes can use a
  multiple), but pinned low on the search role it bounds per-operation footprint.
- **Rows** — an application-level default cap on result-set size (a `LIMIT` injected when the
  query names none), so an unbounded projection cannot stream an entire table into the
  envelope. This one lives in the executor, not the DB role.

Pinning the DB-side caps on the role (`ALTER ROLE tap_gryphon_ro SET statement_timeout=… SET
lock_timeout=… SET temp_file_limit=… SET work_mem=…`) means the bounds **ride the
least-privilege role automatically** — every connection that authenticates as
`tap_gryphon_ro` inherits them with no per-query code. This ties the resource posture to the
same role that `req-grid-search-readonly-role.sec` provisions and `req-boot-search-role`
grants, so it is one role carrying both the least-privilege *scope* and the resource
*bounds*.

#### Implementation

- **Role-pinned GUCs.** The boot-time role provisioning (`req-boot-search-role`) that creates
  `tap_gryphon_ro` also pins `statement_timeout`, `lock_timeout`, `temp_file_limit`, and a
  conservative `work_mem` via `ALTER ROLE … SET`. Values are configuration, not hard-coded,
  with conservative defaults; the settings are idempotent (re-running boot converges the
  same values). The specific caps are recorded there as the role's resource contract.
- **Application row cap.** The executor injects a default result-row limit at the Package
  stage (`req-grid-traversal-exec-pipeline`, step 6) when the query specifies no `LIMIT` of
  its own, through the single row-materialization backend
  (`req-grid-traversal-exec-row-materialization`) so every shape inherits it. An explicit
  smaller `LIMIT` is honored; an explicit larger one is clamped to the cap. The cap is
  configuration with a conservative default.
- **Loud, not silent.** A query killed by `statement_timeout` / `temp_file_limit` surfaces as
  a clear `SearchExecutionError` (a resource-bound rejection), not a truncated or empty
  result masquerading as success (`GRY-ARCH-3`). A result trimmed by the row cap is reported
  as capped in the envelope metadata, never silently.
- **Read-only path is a precondition.** These caps only bind reliably when Gryphon actually
  connects as the bounded role. The writable-`default`-connection gap
  (`req-grid-traversal-exec-scope.sec`, read-only-path ACID) MUST be closed for the
  role-pinned GUCs to apply to the live raw endpoint; until then `statement_timeout` should
  also be set on the `default` connection used by the raw path as an interim floor.

#### Deferred: pre-execution cost gate

A pre-execution cost gate refuses a query *before* it runs if its estimated cost exceeds a
threshold — the "don't even start a crazy query" idea, distinct from the timeouts (which
wait for wall-clock truth). It is well-precedented: SQL Server's
[query governor cost limit](https://learn.microsoft.com/en-us/sql/database-engine/configure-windows/configure-the-query-governor-cost-limit-server-configuration-option?view=sql-server-ver17)
(per-connection settable via `SET QUERY_GOVERNOR_COST_LIMIT`), Oracle Resource Manager's
[`SWITCH_ESTIMATE` + `MAX_EST_EXEC_TIME`](https://docs.oracle.com/database/121/ADMIN/dbrm.htm)
(reject-before-run by optimizer estimate, per consumer group), and BigQuery's
[maximum bytes billed](https://docs.cloud.google.com/bigquery/docs/best-practices-costs)
(estimate-then-fail-without-charge). It is **deferred from v0**, deliberately, and the
deferral is loaded so the future pickup is a straight line:

- **Chosen path: `pg_plan_filter`, superseding an app-side EXPLAIN gate.** The extension
  gates on the plan cost the planner produces during normal compilation via the planner hook
  — **no extra round-trip** — exactly as SQL Server does. An application-side `EXPLAIN`
  pre-check needs no server extension but costs a planning round-trip on *every* gated query;
  that per-query tax is why it is rejected in favor of `pg_plan_filter`. (Considered and
  recorded, not chosen.)
- **Why not now.** (1) *No calibration data* — every precedent tunes the cost threshold
  against an observed cost distribution; TAP has none yet (the query shapes are still being
  built), so a threshold set today is either inert or false-rejects. (2) *The native
  backstops already cap the damage* — `statement_timeout` + `temp_file_limit` + `work_mem`
  kill a runaway at a hard ceiling regardless of shape; the cost gate is an *optimization*
  (fail faster/cheaper by prediction) that pays off only at query volume we do not yet have.
  (3) *Cost* — `pg_plan_filter` is a compiled C extension requiring a custom image layer,
  `shared_preload_libraries`, and rebuild-per-major-upgrade; installing it today buys an
  uncalibrated guard for a standing infra tax.
- **The trigger.** Adopt it when `pg_stat_statements` shows a cost/latency distribution worth
  gating (or a real blow-up incident forces the issue) — which is *also* the data that sets
  the threshold. When adopted, scope it to `tap_gryphon_ro` via a per-role GUC
  (`plan_filter.statement_cost_limit`), and exempt pre-vetted queries via the trust-tier
  pattern below.
- **Trust-tier scoping (the `how`, when adopted).** Plugin-shipped and system-built Gryphon
  queries are the "trusted documents" analog (GraphQL persisted queries / Apollo safelisting):
  authored and code-reviewed, their search space pre-assessed, so they are **exempt** from
  the gate. Ad-hoc runtime queries (the raw endpoint, arbitrary Cypher) are **untrusted and
  gated by default** — fail-closed: an unmarked-origin query is treated as ad-hoc and gated,
  consistent with the default-deny posture of the searchability gate. This mirrors Oracle's
  per-consumer-group directives (trusted vs untrusted workloads in different groups).
- **Honest caveat.** Every cost gate gates on an *estimate*, not actual cost (SQL Server's is
  explicitly "optimizer estimates, not actual run times"; BigQuery over-rejects on clustered
  tables). So a cost gate is a heuristic early-catch that must sit *in front of*, never
  *instead of*, the hard native backstops in this requirement.

#### Deferred: OS / infrastructure isolation

Named for the honest-risk register, not v0:

- **cgroups v2 / `pg_cgroups`** — real CPU / RAM / IO caps on the backend processes, at the OS
  layer. Cluster/process-scoped, not cleanly per-query.
- **Dedicated read-replica** — point `tap_gryphon_ro` at a hot-standby so a runaway read burns
  replica resources and *structurally cannot* starve the OLTP primary. The strongest long-term
  isolation, composes with everything above.
- **PgBouncer per-user pool cap** — bound how many `tap_gryphon_ro` queries run concurrently,
  limiting aggregate blast radius even when each query is individually cheap.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-traversal-exec-resource-bounds.sec-1 | Time Caps Pinned On The Role | Implemented | `statement_timeout` and `lock_timeout` are pinned on `tap_gryphon_ro` via `ALTER ROLE … SET` at boot, so every search connection inherits them without per-query code. | Time axis. |
| req-grid-traversal-exec-resource-bounds.sec-2 | Disk Cap Pinned On The Role | Implemented | `temp_file_limit` is pinned on the role; a query whose sort/hash spill exceeds it is canceled by PostgreSQL. | Disk axis — the hard native abort. |
| req-grid-traversal-exec-resource-bounds.sec-3 | Memory Cap Pinned On The Role | Implemented | A conservative `work_mem` is pinned on the role, bounding per-operation memory before spill. | Memory axis — a throttle, not a hard cap. |
| req-grid-traversal-exec-resource-bounds.sec-4 | Default Result-Row Cap | Proposed | The executor injects a default row limit for a query that names no `LIMIT`, applied once in the row-materialization backend so every shape inherits it; an explicit larger `LIMIT` is clamped, a smaller one honored. | Row axis — application-level. |
| req-grid-traversal-exec-resource-bounds.sec-5 | Resource Rejection Is Loud | Proposed | A query killed by a time/disk cap surfaces as a clear `SearchExecutionError`, and a row-capped result is marked capped in envelope metadata — never a silent empty/truncated success. | `GRY-ARCH-3`. |
| req-grid-traversal-exec-resource-bounds.sec-6 | Caps Are Configuration | Proposed | Every cap (the four GUCs and the row limit) is configuration with a conservative default, not a hard-coded constant; boot re-application is idempotent. | Tunable per deployment. |
| req-grid-traversal-exec-resource-bounds.sec-7 | Cost Gate And OS Isolation Are Deferred, Not Omitted | Implemented | The pre-execution cost gate (`pg_plan_filter`, chosen over an app EXPLAIN gate) and OS/infra isolation (cgroups, read-replica, PgBouncer) are recorded as named deferrals with an explicit trigger, not silently dropped. | Loaded escalation, honest-risk register. |


### SQL Capture Seam
----
RID: `req-grid-traversal-exec-sql-capture`

Status: `Implemented`

The executor exposes a read-only seam that records the SQL a gryphon run issues,
for snapshot testing and the `gryphon explain` developer surface.

#### Implementation

A gryphon query compiles to one or more Django ORM `QuerySet`s — a type scan
produces one; multi-stage patterns (hub-and-spoke, edge-type scan, the advanced
aggregation path) produce several, because a later stage is built from an earlier
stage's results. There is no single `QuerySet.query` that represents "the query",
so capture happens during execution rather than as a pure compile step.

The seam lives in `tap_grid/gryphon/capture.py`:

- `capture_sql(*db_aliases)` — a context manager that installs a
  `connection.execute_wrapper` for the block and yields a `SqlCapture`. Every
  `SELECT` / `WITH` statement executed inside the block is recorded, in execution
  order, with its bound parameters. Transaction-management statements (SAVEPOINT,
  RELEASE, ...) are filtered out.
- `uncaptured()` — a context manager whose reads the capture leaves out: grid metadata
  reads that are not the query's plan (the live dimension vocabulary's currency check).
- `gryphon_stage(label)` — a context manager the executor wraps each dispatch
  branch with, tagging that branch's statements (`type-scan`, `hub-and-spoke`,
  `edge-type-scan`, `advanced`). A no-op beyond a context-var set when no capture
  is active.
- `explain_gryphon_raw(query, inputs, ...)` — runs a query and returns
  `{"envelope": <canonical envelope>, "sql": <SqlCapture>}`.

The seam is read-only and changes no execution behavior; with no capture active
it costs only a context-var set per dispatch branch.

For the captured SQL to be stable across processes, the executor sorts the
entity-id collections it filters with `pk__in` / `entity_id__in` before building
those querysets — Python set iteration order is hash-randomized per process and
would otherwise vary the emitted `IN (...)` list without changing results.

This seam is the basis of the Gridkin expected-SQL snapshot (the explain-snapshot
requirement of `spec-gridkin-v0.md`, gryphon_playground plugin repo) and the future
`gryphon explain` developer surface
(Gryphon wishlist H3).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-traversal-exec-sql-capture-1 | Captures Executed Reads | Implemented | `capture_sql()` records every `SELECT` a gryphon run executes inside the block, in execution order. | |
| req-grid-traversal-exec-sql-capture-2 | Stage Labelled | Implemented | Each captured statement carries the executor dispatch stage that produced it. | |
| req-grid-traversal-exec-sql-capture-3 | Deterministic SQL | Implemented | The executor sorts `pk__in` / `entity_id__in` id collections so the captured SQL is byte-stable across processes. | |
| req-grid-traversal-exec-sql-capture-4 | Read-Only And Inert | Implemented | The seam changes no execution behavior and is inert when no capture is active. | |
| req-grid-traversal-exec-sql-capture-5 | Explain Entry Point | Implemented | `explain_gryphon_raw()` returns both the canonical envelope and the captured SQL. | |
| req-grid-traversal-exec-sql-capture-6 | Grid Metadata Reads Left Out | Implemented | Reads inside `uncaptured()` are not recorded: the live dimension vocabulary's currency check and reload (`req-grid-dimension-reference-9`), which ride along with a run but are not its plan and run or not by cache warmth, the same reason psycopg's catalog reads are left out. | `tap_grid/gryphon/capture.py::uncaptured`; `tap_grid/tests/test_gryphon_sql_capture.py::TestVocabularyReadsAreNotCaptured`. Added by unified-systems-com/tap#1188. |

#### Future
Extend the seam with PostgreSQL `EXPLAIN ANALYZE` for query-plan and timing
inspection (Gryphon wishlist P2), and surface it as a `gryphon explain` CLI /
management command (wishlist H3). Both reuse this capture, not a parallel one.


### Stored-Query Execution Surface
----
RID: `req-grid-traversal-exec-stored-query-surface.sec`

Status: `Backlog`

`/api/v1/gryphon/execute` takes the query as caller input — `GryphonQueryIn.query: str`
(`tap_api/routers/gryphon.py`). Its stated consumer is the viz **arrangement runtime**,
which stores its Gryphon on the `Arrangement` model, ships it to the browser, and POSTs
it back (`tap_viz/static/tap_viz/js/runtime/arrangement.js` — `arrangement.anchor.gryphon`,
`arrangement.members.gryphon`). The queries ORIGINATE server-side, but by the time the
endpoint sees them they are indistinguishable from any text a client chose to send.

**Consequence.** The endpoint is an arbitrary-query surface whatever the runtime intends,
and it is gated on `grid.read` — the same capability a read-only viewer holds. Holding
`grid.read` therefore confers arbitrary traversal, not merely the reads a page renders.

**Why this is deferred, not a defect to fix now.** On the demo instance this was found
for — single-tenant, throwaway, seeded with sample data, where reading the entire graph
is the POINT — there is nothing the surface exposes that the instance does not exist to
show. `demo_mode` does not need this closed. It becomes load-bearing the moment an
instance holds data a reader should not see in full: a real public read-only mode, or a
shared instance with a viewer who should see pages but not traverse freely.

**Prior art.** Grafana's externally-shared dashboards permit only "the queries stored on
the original dashboard" and explicitly forbid arbitrary ones, to stop schema discovery
and reads past what the dashboard shows.

**Two named remedies, in preference order.**

1. **Post an identifier, resolve server-side.** The runtime sends the arrangement id; the
   server looks up the stored Gryphon. This REMOVES the surface rather than gating it —
   the server once again knows which query it is running — and matches the prior art.
   Cost: a viz runtime change of unmeasured size.
2. **Split the capability.** Caller-supplied execution becomes its own capability, held by
   `tap_admin` and whoever needs arrangements, never by an anonymous principal. Cheaper —
   one endpoint gate — but the boundary must then hold forever, and the failure mode is a
   later maintainer granting it to the wrong role because it looks read-only. Apache
   Superset shipped exactly that mistake with `PUBLIC_ROLE_LIKE = "Gamma"`.

Panels and `batch_counts` are NOT in scope: they call `execute_gryphon_raw` with queries
declared in reviewed code, which is the stored-query case, not the caller-supplied one.

### Compiled Trace Artifact
----
RID: `req-grid-traversal-exec-compiled-trace`

Status: `Backlog`

Gryphon exposes a developer/test-only **CompiledTrace** artifact: a structured,
schema-validated account of how a query moved through the Gryphon pipeline. It is
not a new logical-plan IR and it does not expose live Django `QuerySet` objects.
It is a stable diagnostic boundary for validation tools — especially Gridkin AI
QC (the Gridkin AI-QC requirement, `spec-gridkin-v0.md` in the gryphon_playground
plugin repo) — that need to compare Gryphon's deterministic lowering
against an independent compiler without treating ORM internals as an API.

#### Background

The existing SQL capture seam records the SQL that was executed. That is enough
for Gridkin snapshots, but not enough for a semantic differential oracle. AI QC
needs to know more than "this SQL ran": it needs the normalized query, accepted
result shape, lowering rung/stage, statements and parameters, applied policy
constraints, and postprocessing steps that turn raw database rows into TAP's
canonical envelope or row projection. Without those fields, an independent SQL
compiler can agree on the final rows by accident or disagree for a harmless
shape reason that is impossible to diagnose.

The trace is therefore a **reporting artifact over the current pipeline**, not a
replacement for it. Gryphon still compiles through the existing executor (rung 1
today), and the SQL capture still observes actual execution. For multi-stage
queries there may be multiple statements; the trace preserves their order and
stage labels.

#### Artifact Shape

The implementation MUST author and validate a JSON Schema for the artifact in the
same change that introduces the loader/emitter. The schema is versioned. The
artifact SHOULD include, at minimum:

- `schema_version`
- `normalized_query`
- `inputs_summary` (names and stable type/shape metadata, not secret values when
  a future runtime surface exists)
- `ast_summary` (the parsed shape, clause inventory, variables, labels, edge
  types, return shape, ordering/limit/distinct flags)
- `result_shape` (`graph_envelope`, `rows`, or `rejection`)
- `lowering` (per stage: stage label, lowering rung, dispatch path, binding
  summary, and whether the stage is shape-specific or shared backend)
- `statements[]` (ordered SQL text, bound params, db alias/dialect, stage label,
  and any redactions such as registry enumeration sentinels)
- `policies[]` (read-only alias, live/tombstone policy, dimension scoping, type
  searchability once implemented, and any other named safety invariant applied)
- `postprocess[]` (canonical envelope serialization, row materialization,
  uuid-stringify, node/edge dedup, ordering normalization, or rejection shaping)
- `warnings[]` / `limitations[]` for known non-conformances or diagnostic caveats

The artifact MAY include additional diagnostic fields. Consumers MUST treat
unknown fields as additive metadata and MUST key behavior on the schema version,
not on prose.

#### Scope And Security

CompiledTrace v0 is a **developer/test surface only**. It is not a runtime API and
does not grant callers a new way to inspect SQL in a live instance. SQL text,
table names, column names, and policy metadata can reveal internal structure even
when a query is read-only; exposing this to users requires a separate runtime API
requirement with capability gates and disclosure analysis.

The trace MUST cover all currently implemented Gryphon query shapes. Unsupported
or rejected queries produce a rejection trace when parsing/validation reaches far
enough to do so; parse failures that cannot produce a normal AST MAY produce a
minimal rejection trace with parser diagnostics.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-traversal-exec-compiled-trace-1 | Structured Trace Artifact | Proposed | Gryphon can emit a versioned `CompiledTrace` JSON object for a query run, including normalized query, AST summary, result shape, lowering stages, SQL+params, policies, and postprocess metadata. | Diagnostic boundary; not a logical-plan IR |
| req-grid-traversal-exec-compiled-trace-2 | JSON Schema Validated | Proposed | The `CompiledTrace` format ships with a JSON Schema in the same implementation change, and emitted artifacts validate against it before being consumed by Gridkin AI QC or plan-review tools. | TAP structured-data rule |
| req-grid-traversal-exec-compiled-trace-3 | No Live ORM Objects | Proposed | The artifact contains stable serializable facts only; no `QuerySet`, model instance, connection, cursor, callable, or raw Python object escapes as the public trace contract. | SQL+params are the comparison artifact |
| req-grid-traversal-exec-compiled-trace-4 | Covers Every Implemented Shape | Proposed | Every currently implemented Gryphon dispatch path can emit a trace, including type-scan, bare type-scan, edge-chain, multi-hop, aggregation, OPTIONAL MATCH, graph-envelope returns, row projections, and rejections that reach validation/execution. | AI QC should not start by seeing only the easy paths |
| req-grid-traversal-exec-compiled-trace-5 | Developer/Test Only | Proposed | The trace emitter is available only to tests/developer tooling in v0; no user-facing runtime API exposes it. | Runtime API is Future |
| req-grid-traversal-exec-compiled-trace-6 | Deterministic Enough For Diagnostics | Proposed | Stable fields are deterministic across runs against the same code/schema/fixture; volatile or environment-derived fields are either redacted, normalized, or explicitly marked diagnostic-only. | Snapshot-friendly, but not a mandatory Gridkin assertion for every scenario |
| req-grid-traversal-exec-compiled-trace-7 | Postprocess And Policy Named | Proposed | The trace names canonical result packaging and safety policies applied after SQL execution, so SQL comparison cannot be mistaken for full Gryphon semantic equivalence. | Envelope/row materialization remains part of the contract |

#### Future

- Public/runtime `gryphon explain` or API access to traces, gated by capability and
  disclosure policy.
- SQLite trace support once the SQLite portability track becomes active; v0 names
  the DB dialect but targets PostgreSQL.
- PostgreSQL `EXPLAIN`/timing metadata as optional diagnostic fields, reusing the
  SQL capture seam rather than creating a parallel capture path.


## Status Vocabulary

| Status States |  |
| --- | --- |
| Proposed |  |
| Implemented | Requirement is accepted and ready to be implemented |
| In Development |  |
| Implemented |  |
| Verified |  |
| Refactoring |  |
| Deprecating |  |
| Deprecated | Not part of the current architecture and should not be implemented |
