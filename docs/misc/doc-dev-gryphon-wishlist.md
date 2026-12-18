---
spec: ../../plugins/gryphon_playground/specs/spec-gridkin-v0.md
audience: [llm, developer]
covers:
  - ../../tap_grid/specs/spec-grid-traversal-language.md
  - ../../tap_grid/specs/spec-grid-traversal-execution.md
  - ../../tap_grid/specs/spec-grid-gryphon-multihop-aggregation.md
  - ../../plugins/gryphon_playground/specs/spec-gryphon-playground-v0.md
  - ../../plugins/gryphon_playground/specs/spec-gridkin-v0.md
update-triggers:
  - A Gryphon feature in this wishlist moves from extract-ahead / wait-for-signal into the executor
  - The validation contract here diverges from what is actually being done in Gryphon work
  - A new demand signal surfaces that argues for promoting a future-seam item
  - openCypher publishes major TCK changes that materially affect the "TCK as inspiration" workflow
  - The three-lane envelope spec (spec-grift-envelope.md) moves Proposed → Implemented and changes envelope shape
  - A Gryphon failure or correctness gap is discovered (record it under Known Issues)
assumes:
  - Reader is an LLM (likely me, or another agent) loading context before extending Gryphon
  - Reader will have skimmed `tap_grid/specs/spec-grid-traversal-language.md` and `spec-grid-traversal-execution.md` before reading this doc, so deep ORM/Django mechanics are not re-explained here
  - Reader understands "Gryphon over ORM" is a canonical project rule (`feedback_gryphon_over_orm` in agent memory)
provides: |
  An expansive, front-loaded view of what Gryphon needs to grow into to remain
  feature-adequate for Rampart-era demand, organized by demand-shape rather than
  by Cypher's table of contents. Includes the validation discipline that should
  accompany every Gryphon extension (Gridkin scenarios, oracle expecteds, explain
  SQL snapshots, requirement traceability, openCypher TCK as inspiration). The
  doc is intentionally verbose because the reader is an LLM and saving keystrokes
  buys nothing, while front-loaded context buys real downstream leverage.
---

# Gryphon Wishlist & Validation Strategy

Spec: [spec-gryphon-playground-v0.md](../../plugins/gryphon_playground/specs/spec-gryphon-playground-v0.md) (plugin) and [spec-gridkin-v0.md](../../plugins/gryphon_playground/specs/spec-gridkin-v0.md) (validation contract / format)
Underlying language spec: [spec-grid-traversal-language.md](../../tap_grid/specs/spec-grid-traversal-language.md)
Underlying execution spec: [spec-grid-traversal-execution.md](../../tap_grid/specs/spec-grid-traversal-execution.md)
Multi-hop / aggregation extensions: [spec-grid-gryphon-multihop-aggregation.md](../../tap_grid/specs/spec-grid-gryphon-multihop-aggregation.md)

## Why This Doc Exists

Gryphon is the canonical read path for TAP-managed graph data. The "Gryphon over ORM" rule is embedded in the canonical spec and at the code-level break-glass: graph reads go through Gryphon; raw ORM querying and bespoke search modules are last-ditch only, and the urge to reach for them is itself a demand signal that Gryphon needs to grow. That status — *load-bearing system that everything graph-shaped routes through* — makes Gryphon's feature trajectory and its validation discipline disproportionately important to get right.

This doc serves two related purposes:

1. **A prioritized wishlist of Gryphon features**, organized by the *demand-shape* that pulls each one in (e.g. "dashboard panels need ORDER BY + LIMIT to be writable as a single query"), not by the structure of any one external language's feature list. The framing matters: Gryphon does not aim for Cypher compatibility. It aims for *coverage of TAP's demand surface*, with Cypher available as a reference for shapes that are likely useful and conventions that improve readability.

2. **A validation strategy for Gryphon work** — the discipline that every feature on the wishlist should ship under, captured here so that future-me (or another agent, or another contributor) has a single place to read the contract before extending the executor. The discipline crystallizes around a new test format called Gridkin (specced in [spec-gridkin-v0.md](../../plugins/gryphon_playground/specs/spec-gridkin-v0.md)) and a new dedicated plugin called `gryphon_playground` (specced in [spec-gryphon-playground-v0.md](../../plugins/gryphon_playground/specs/spec-gryphon-playground-v0.md)) that hosts the scenarios and their backing fixtures.

The doc is expansive on purpose. The primary reader is an LLM loading context before doing Gryphon work, and verbosity costs nothing while front-loaded rationale buys real downstream leverage (per `feedback_explicit_over_brevity_llm_era`). A human reader would do well to skim section headers; an LLM is expected to read end-to-end and use the rationale to make judgment calls on edge cases the doc doesn't enumerate.

## Implementation Status (2026-05-21)

The **validation-strategy** half of this doc is now built. As of 2026-05-21, on `session/gryphon-playground`:

- The Gridkin scenario format, its JSON Schema, and a pytest-discoverable runner are implemented in `plugins/gryphon_playground/` — specced by [spec-gryphon-playground-v0.md](../../plugins/gryphon_playground/specs/spec-gryphon-playground-v0.md) and [spec-gridkin-v0.md](../../plugins/gryphon_playground/specs/spec-gridkin-v0.md), whose requirements are now `Implemented` (bar the Tier-2 canonical fixture).
- The SQL-capture seam is implemented — `tap_grid/gryphon/capture.py`, `explain_gryphon_raw()`, and `req-grid-traversal-exec-sql-capture` in `spec-grid-traversal-execution.md`. The Gridkin expected-SQL snapshot and the future `gryphon explain` command (H3) now share this real infrastructure.
- A first scenario corpus exists and is green. Expanding it to validate the whole current executor surface is in progress.

## Implementation Status — Stage 4 (2026-05-22)

Four wishlist features have since landed on `session/gryphon-playground`, each as
one full-cycle commit (spec requirement + grammar/AST/parser/executor + Gridkin
scenarios with oracle expecteds + TCK-mined corner cases + `test_gryphon.py`
tests):

- **A1 `ORDER BY` + A2 `LIMIT`** — `req-grid-gryphon-order-by` / `req-grid-gryphon-limit`
  in `spec-grid-gryphon-multihop-aggregation.md`. Row-projection only; deterministic
  tiebreak; compiles to SQL `ORDER BY` / `LIMIT`.
- **B1 `IN`-lists** — `req-grid-traversal-lang-in` in `spec-grid-traversal-language.md`.
  `WHERE field IN [...]`; empty list matches nothing; NULL member never matches;
  element-level `$param`s.
- **D1 `OPTIONAL MATCH`** — `req-grid-gryphon-optional-match` in the
  multihop-aggregation spec. v0 = the single-hop, COUNT-only per-entity scoreboard
  shape (left-outer join; zero-match rows kept; the WHERE filter-placement gotcha
  pinned).

The end-to-end process is captured as a skill at
`tap_grid/skills/build-gryphon-capability/SKILL.md`. The bucket text below for
A1/A2/B1/D1 is now overtaken by events — those buckets describe delivered behavior;
the `Status flag`s on the remaining buckets (A3, A4, B2–B4, C, D2, E, F, G, H) are
unchanged. Trust `git log` and the spec requirement statuses over the prose below.

The **rest of the feature-wishlist** (the buckets not listed above) is unchanged:
still forward-looking, still demand-gated. Where a bucket's "how it touches the
executor today" note is overtaken by events, this status note is the correction of
record until the bucket text itself is revised.

## Implementation Status — Stage 5 / samsite requests (2026-05-22)

Further wishlist work has since landed on `session/gryphon-playground`, each a
full-cycle commit via the `build-gryphon-capability` skill:

- **OR / NOT combinators** — the executor compiles the full `AND` / `OR` / `NOT`
  predicate tree to a Django `Q` tree (`req-grid-traversal-lang-combinators`).
- **B2 `STARTS_WITH` / `ENDS_WITH` / `CONTAINS`** — case-sensitive substring
  predicates (`req-grid-traversal-lang-string-match`). Closed the samsite
  ORM-`startswith` demand signal.
- **Bare labelless `MATCH (n)`** — scans every registered node type and unions
  the results, with the field-absence-is-non-matching contract
  (`req-grid-traversal-lang-bare-match`). The samsite primary request.
- **Typeless edge scan** — `MATCH (a)-[e]-(b)` with no edge type
  (`req-grid-traversal-lang-patterns-7`). The samsite secondary request.
- **Multiple `WHERE` / `RETURN` silent drop closed** — the parser now rejects a
  duplicate single-clause loudly instead of keeping the first and discarding the
  rest (`req-grid-traversal-lang-shape-6`). See [Known Issues](#known-issues).
- **Regex match operator `=~`** — Postgres ARE/POSIX-family regex with search
  (substring) semantics; explicit `^...$` for full-string match; `(?i)` inline
  flag passes through verbatim; needle is regex text (no escaping)
  (`req-grid-traversal-lang-regex`). Closed the `github_core` `__iregex`
  demand signal and discharged the B2 "wildcard / regex-like matching"
  backlog bullet.

**B4 (label-union `(n:type1|type2)`) is withdrawn**, not deferred: the samsite
request explicitly killed it — `MATCH (n) WHERE n.entity_type STARTS_WITH "aws_"`
(bare-MATCH + B2) gives the "all `aws_*` types" capability label-union would have
provided, with no new label syntax. Treat the B4 bucket below as superseded.

Also: the "BaseModel field reach" gate noted on B3 / C1 appears effectively
cleared — data-lane access (`n.data.<field>`) works in the executor today.

**Next, when there's appetite:** F1 `WITH` — the top-ranked `extract-ahead` and
the pipeline keystone. It is the heavy one (a planner-shape change, the first
lowering-ladder rung-4 user); start a fresh session for it rather than tacking it
onto a small change.

## Known Issues

Gryphon is the load-bearing read path; a Gryphon failure — a wrong result, a
silent drop, a crash — is **not acceptable**, and is never to be normalized into
a "known limitation" the codebase quietly works around. When a Gryphon failure or
correctness gap is found:

1. **Notify the user.** Surface it explicitly; do not bury it.
2. **Log it here**, in this section, with enough detail to reproduce.
3. **Use the test system; do not build around it.** Gryphon has a robust
   validation surface — Gridkin scenarios plus `test_gryphon.py`. Reach for it to
   reproduce the failure and to lock the fix; do not route around a failing case
   by reshaping callers or adding a workaround elsewhere.

Resolved issues stay here as a record; open issues stay here until closed.

| Issue | Status | Detail |
| --- | :---: | --- |
| Data lane joined a chain node by its class name, not its declared Entity relation | Resolved 2026-12-18 | On core `ebbe04f4` (profile `core_ci`, no github_core), `MATCH (j:workflow_job)-[:X]->(b:batch) WHERE j.data.step_name = "s" RETURN b.name AS n` raised a raw Django `FieldError` ("Unsupported lookup 'workflowjob__step_name'") instead of returning 0 rows; `RETURN j.data.step_name` and the far-node form raised the same. It raised rather than answered. `_node_label_to_related` built the Entity reverse-relation name as the lowercased class name, which is only BaseModel's default `related_name="%(class)s"`; tap_cares' workflow job declares `cares_workflow_job` (tap#1944). On an install with a same-named model in another app keeping the default name, the built name is that model's relation (inferred, not run: a silent empty answer). Single-node scans did NOT reproduce it (they read the model directly). Repaired by reading `_meta.get_field("entity").related_query_name()`. Locked by `tap_grid/tests/test_gryphon_reverse_relation.py` (every registered label, a same-class-name pair, answer-level rows) and two construct-effect cases, all red with the fix reverted. The Gridkin oracle evaluates the data lane over in-memory records keyed by entity type, so it never derives a relation name. The app-qualified default related_name is tap#1892 / tap#1946, not this. |
| Labelless scan misses the flat dimension path refusal | Resolved locally 2026-10-27; unpublished | On core `1cc2e03e`, `MATCH (n) WHERE n.dimensions.tap.cloud IS NOT NULL RETURN n` and the two-bracket variant both returned **0 nodes, no error**, while `n.dimensions["tap.cloud"]` returned **39 nodes**. The labelled form already refused with the bracket remedy. A query with `LIMIT` did NOT reproduce it: the independent bare-envelope LIMIT guard fired first. Traced to `_bare_spine_orm_path`, which manually joined steps instead of using `_json_spine_inner_path`; the 2026-09-23 two-resolver fix missed this third resolver. Expected: the same refusal at every path, with one-step and absent-key behavior unchanged (`req-grid-dimension-query-form-2`). Repaired by routing the bare resolver through the shared helper. Core cases went red before the fix; service-backed positive and observed-empty cases remain green. See `docs/misc/gryphon-query-defect-repair-2026-10-27.md` for non-vacuity evidence and the bounded sibling sweep. |
| Duplicate inline property keys erase earlier constraints | Resolved locally 2026-10-27; unpublished | On core `1cc2e03e`, `MATCH (c:collector {name: $required_name, name: $later_name}) RETURN c` returned **1 later-name collector, no error**, although the conflicting explicit `WHERE c.data.name = $required_name AND c.data.name = $later_name` returned **0**. Omitting `$required_name` still returned **1**, because `parser.py::_ASTTransformer.inline_props` reduced `dict(pairs)` before AST parameter discovery. Fixture: the running Rampart playground's collector nodes. Node/edge/LOOKUP maps share the reduction. A single unique-key map is unaffected; explicit AND predicates are unaffected. Repair: `_ASTTransformer.inline_props` rejects duplicate map keys before reduction, naming explicit WHERE AND predicates as the remedy. Five dispatch effect cases and five parser cases went red first; after repair 11 focused core cases and 20 selected Gridkin/generated-refusal cases passed. Restoring the original parser made all 28 new regression items fail again; the repair was then restored. Ordinary query correctness defect; security impact not established. |
| OPTIONAL MATCH ignores an inline map on the repeated anchor — `Issue# 1123 - tap` | Resolved 2026-10-28 (unreleased) | `MATCH (t:batch) OPTIONAL MATCH (t {name: "required"})-[:X]->(w:batch) RETURN t.entity_id AS id, COUNT(w) AS c` issued byte-identical SQL to the query without the map; `_execute_optional_match` read `left_node` only for its name. Fixed by applying the map to the optional-join filter (rows that fail it stay, with COUNT 0) and rejecting a differing label. Found by the one-pass sweep of the duplicate-key repair. |
| OPTIONAL MATCH accepts one name as node and edge — `Issue# 1124 - tap` | Resolved 2026-10-28 (unreleased) | `OPTIONAL MATCH (t)-[w:X]->(w:batch)` and `(t)-[t:X]->(w:batch)` were accepted; the edge binding overwrote the node binding. Fixed by one shared refusal, `_node_edge_name_clash`, used by the chain and OPTIONAL builders. |
| Dimension key containing `__` is re-split by Django — `Issue# 1125 - tap` | Resolved (`req-grid-dimension-query-form-4`) | A bracketed dimension key is now one literal key: the resolvers return a `_LiteralKeyPath` and every consumer lowers it through `KeyTransform` (WHERE, IS NULL, IN, regex, string match, envelope ORDER BY, RETURN/aggregate annotations) instead of an `__`-joined string. Keys named `isnull`/`contains`/`regex`/`exact`/`gt` and `a__b` match only their own entity. **Not fixed:** the `data` lane still `__`-joins JSON sub-keys after a declared JSONField column (for example `b.data.tags["isnull"]`), so a lookup-named key there remains a `ROOT-1` sub-case (`req-grid-traversal-lang-relation-guard.sec-10`, `Proposed`). |
| A variable reused INSIDE one pattern is not unified (wrong rows) | Open — found 2026-09-22, in repair | `MATCH (p)-[:A]->(x)-[:B]->(o)<-[:B]-(p) … RETURN p.name` returned **4 rows (local, local, foreign, foreign) where 1 (local) was correct**. The closing `(p)` appears to bind as a FRESH variable, so the result is the cross product of the two positions — the counts fit that exactly (INFERRED from counts by the finder, not yet traced in code). Suggested minimal repro: `(a)-[:X]->(b)<-[:Y]-(a)` on a triangle-free fixture. **The asymmetry is the tell:** reuse ACROSS clauses is already refused loudly (`Variable 'p' is bound in MATCH clause 1 and again in MATCH clause 2`, tap#433, `req-grid-traversal-lang-shape-5/7`) and a comma join is refused (`Advanced executor requires exactly one pattern per MATCH clause`) — only reuse WITHIN a single pattern is silent. Hunch: the single-MATCH advanced executor's pattern→ORM lowering names each node position independently and never adds the equality join. Found by `highbar` while fixing a cross-org leak on okta-tap#3. **Workarounds in COMMITTED code to remove once fixed:** okta-tap main `4d8fe50` uses an org-to-org two-variable shape across 13 scene edge searches + 5 tables (okta `specs/spec-okta-v0.md:223`, `specs/okta-corpus.md:147`), and mid-path nodes use a denormalised `v.data.org_name` filter. |
| A dotted path into `dimensions` silently returns 0 (wrong answer) | Open — found 2026-09-23, in repair | For a dimension key that itself contains a dot — the house convention, e.g. `tap.cloud`, `deployment.environment.<env>`, `git.host` — `WHERE n.dimensions.tap.cloud IS NOT NULL` returns **0 rows** while `WHERE n.dimensions["tap.cloud"] IS NOT NULL` returns the row. No error either way. Backtick quoting is not supported by the grammar (`No terminal matches '`'`). Hunch: the path lowers to nested JSON keys (`dimensions`→`tap`→`cloud`) and a missing JSON key under 3VL yields NULL/false rather than an error — so the fault is in path lowering or missing-key semantics, not the parser. An earlier probe with a dot-free key (`dcom`) passed, which is why it went unnoticed. Found by `highbar` on the live `highbar__dev` stack. **Open design choice:** reject a dotted path into `dimensions` with an error naming the bracketed form, or try the whole dotted string as one key first. Workaround today is documentation only (deployment-environment-tap#2 teaches the bracketed form and a test asserts it). |
| An all-aggregate `RETURN` returned one row per matched row, not one row (wrong rows) | Resolved 2026-10-15 (unreleased) | `MATCH (c:grid_fixtures__constrained_source)-[:SCHEMA_LINK__grid_fixtures]->(a:grid_fixtures__dual_endpoint) RETURN COUNT(a) AS n` against 4 links returned **4 rows of `{n: 1}` where 1 row `{n: 4}` was correct** (`req-grid-gryphon-count-4`); it answered, it did not raise. `materialize_rows` called `.values()` with no names (Django: "every field") and annotated after it, so the aggregate grouped by primary key. Found building the Stat Cards panel (a fleet-wide `COUNT` card). Grouped COUNT (`RETURN x AS k, COUNT(y) AS n`) was never affected. Fixed by `.aggregate()` when there are aggregates and no group key (an empty match now yields `{n: 0}`, one row, per the single-row requirement). Locked by `test_all_aggregate_return_is_one_row`. Not reproduced: any RETURN with a group key. NOT checked: the Gridkin model oracle for the all-aggregate shape. |
| A comparison value the field refuses crashed with Django's `ValidationError` (crash) | Resolved locally 2026-12-03; unpublished | On core `48db0fe6`, `MATCH (h:grid_fixtures__hub) WHERE h.entity_id = $id RETURN h` with `{"id": "not-a-uuid"}` raised `django.core.exceptions.ValidationError` (`“not-a-uuid” is not a valid UUID.`) out of `execute_gryphon_raw` instead of `SearchExecutionError` (`req-grid-search-results-3`), so callers that catch only the documented error crashed. Reproduced on 8 shapes, every dispatch fork: labelled type-scan (envelope and projection), `IN [$id]`, a string literal instead of a `$param`, labelless scan, hub-and-spoke, a chain projection and OPTIONAL MATCH. Cause: Django's `UUIDField.get_prep_value` refuses the value while the lookup is built, deep in each path. Repair: `_execute_gryphon_raw_impl` converts the `ValidationError` to `SearchExecutionError` with a remedy, above the dispatch fork, where the parse error is already normalized. Locked by `test_value_the_field_refuses_is_a_caller_error_not_a_crash` (8 cases, red before the repair). **Not fixed, registered:** an integer `$id` (`{"id": 5}`) is not refused; Django coerces it to `UUID(int=5)` and the query answers with 0 rows. It is its own row below, `Issue# 1552 - tap`. |
| `rows` missing from the envelope on an empty projection and on every graph envelope | Resolved locally 2026-12-03; unpublished | `req-grid-gryphon-rows-2` says `rows` is always present, even as `[]`. On core `48db0fe6`, `MATCH (a:grid_fixtures__node) WHERE a.name = "zzz" RETURN a.name AS n` returned `{nodes: [], edges: []}` with no `rows`, and so did every graph envelope that went through `_execute_ast` (type-scan, labelless, single hop, multi-clause). The chain-projection and OPTIONAL MATCH paths already carried `rows: []`. Cause: `_execute_ast` added `rows` only when it had rows or an aggregate. Repair: `_execute_ast` always sets it, and `_execute_gryphon_raw_impl` sets it once above the dispatch fork. Workarounds removed from `tap_grid/tests/test_gryphon.py` (the `_rows` helper comment and the regex null-pattern docstring that described the omission as the contract). **Gridkin consequence:** 104 of the 400 committed `expected/*.expected.json` snapshots (gryphon_playground, as pinned in the aws-build checkout) have only `nodes`/`edges`, and `_check_envelope` compares exactly, so they need a `GRIDKIN_UPDATE_SNAPSHOTS=1` regen once this lands. |
| Duplicate RETURN alias keeps only the last column (silent drop) | Resolved locally 2026-12-03; unpublished; owner ruling Q8a | `MATCH (a:grid_fixtures__node) RETURN a.name AS n, a.data.kind AS n` returned rows `{n: <kind>}`, with no error. That was specified behaviour: `req-grid-traversal-exec-row-materialization-15` kept last-write-wins, and the execution spec's Future named rejection as a later change "once a demand or a footgun report warrants it". This entry was that footgun report (found 2026-12-03 writing agent-tool worked examples). **Ruled 2026-12-03 by the owner (Q8a): refuse.** Repair: `parser._validate_return_keys` refuses at parse a row projection whose items share an output key, naming the key and the `AS` remedy. Every execute entry point surfaces it as `SearchExecutionError`. The output key is the `AS` alias, else the unaliased path's last dot-step name, else its variable, so `RETURN a.name, a.name`, `RETURN f.name, a.name` and a group key against an aggregate alias are refused too. That default key is now one function, `ast_nodes.return_item_key`, used by the parser and every row shape. The edge-chain shape previously defaulted a bracket-terminated path to its first step name instead. A bare-variable graph-envelope RETURN (`RETURN a, a`) has no row keys and is not checked. Spec: req-grid-traversal-exec-row-materialization-15 rewritten, Future bullet removed. Locked by `TestGryphonDuplicateReturnKeys` in `tap_grid/tests/test_gryphon.py`. **Gridkin consequence:** gryphon_playground's `constraint_reduction.gridkin.json` scenario "duplicate output alias keeps the specified last value" pins the old behaviour and must become a rejection scenario. |
| An integer compared with `entity_id` is coerced to `UUID(int=n)` (silent zero rows) — `Issue# 1552 - tap` | Open — registered 2026-12-03 under owner ruling Q8b, with strict xfails; the fix is tracked by the issue | On core `48db0fe6`, `MATCH (a:grid_fixtures__node) WHERE a.entity_id = $id RETURN a.name AS n` with `{"id": 5}` returned `rows: []`, no error. The captured SQL binds `UUID('00000000-0000-0000-0000-000000000005')`. The literal `= 5` and `IN [$id]` behave the same way. Cause: `_comparison_to_q` runs type strictness only for fields with declared types, `_enforce_type_strictness` returns early for a spine field, and Django's `UUIDField.to_python` (Django 6.1.4, `fields/__init__.py:2854`) accepts an `int` as a valid input form. Expected: `SearchExecutionError` naming the parameter and the UUID type (apply-or-reject, GRY-ARCH-3), as a non-UUID string already is. Pinned by the strict xfail `TestGryphonIntegerEntityIdNotRefused` in `tap_grid/tests/test_gryphon.py`, which goes red once the refusal lands. Found building agent tools (tap#1452). |
| Bracket-key and `dimensions` RETURN paths accepted on edge-chain and OPTIONAL MATCH, refused on type-scan (boundary inconsistency) — `Issue# 1558 - tap` | Resolved locally 2026-12-03; unpublished; owner ruling Q11a | `req-grid-traversal-exec-row-materialization-16` keeps a v1 RETURN projection narrower than WHERE: dot-steps only in the `data` lane, no walk into a spine field. Type-scan enforced it. The edge-chain tail (`_compute_rows`) and the OPTIONAL MATCH tail (`_execute_optional_match`) resolved RETURN paths through the permissive WHERE resolvers with no guard, so `x.data.tags["k"]`, `x.dimensions["zone"]` and `x.dimensions.zone` on a mandatory variable were accepted there. The values were correct, so this was a boundary inconsistency (GRY-ARCH-3), not a wrong answer, and it predated the row-unification refactor. No consumer was found in the installed plugins, plugin checkouts, corpus scenarios or the dev DB. **Ruled 2026-12-03 by the owner (Q11a): refuse on every shape.** Repair: `_reject_non_projectable_return_path` is now the one RETURN-projection gate, called on every non-aggregate RETURN item by all four row tails before the path is resolved and before any SQL. It also owns the leading-dot-step check and the `display` lane refusal with the extended-layer hint, which OPTIONAL MATCH now gives too. MIN / MAX arguments are unchanged. Spec: req-grid-traversal-exec-row-materialization-16 amended, with a follow-on note on -15. Locked by `TestGryphonReturnProjectionBoundaryEveryShape` in `tap_grid/tests/test_gryphon.py` (every shape × three refused paths, with dotted `x.data.tags.k` as the positive control). |
| A RETURN mixing a bare variable with field paths drops the bare item (silent drop) — `Issue# 1562 - tap` | Resolved locally 2026-12-03; unpublished; owner ruling Q12a | `MATCH (a:grid_fixtures__node) RETURN a.name AS n, a LIMIT 2` returned two `{n}` rows and no nodes, with no error: the node-only type-scan projection skipped the bare item (a `continue` inherited from the retired `_project_node`). A multi-`MATCH` union of type scans (`MATCH (f:grid_fixtures__leaf) MATCH (a:grid_fixtures__node) RETURN f.name AS fn, a`) answered four `{fn}` rows plus six empty `{}` rows. Every other shape (type scan with ORDER BY or an aggregate, labelless scan, edge chain, multi-hop, OPTIONAL MATCH) already refused, but with internal messages naming no remedy. No spec defined the drop; `req-grid-gryphon-rows-4` specified rows plus nodes for the aggregate case and read Implemented while every shape refused it. No consumer was found in the installed plugins, the plugin checkouts, the Gridkin corpus (its one mixed query, `RETURN a, COUNT(a) AS n` in `nodeonly_agg.gridkin.json`, is an `expected_error` pin whose `message_contains` still matches) or the tap tree. **Ruled 2026-12-03 by the owner (Q12a): refuse.** Repair: `parser._validate_return_kind` refuses at parse a RETURN with at least one bare variable and at least one field path or aggregate, naming the variable and the remedy (`a.entity_id AS a_id`, or `RETURN a` as a separate query), so no SQL runs on any shape. A RETURN of bare variables only (`RETURN a, a` included) and one of field paths and aggregates only are unchanged; nodeonly-agg-7's executor message stays as a backstop. Spec: `req-grid-traversal-lang-returns-7` added, returns-2 and the section examples clarified, `req-grid-gryphon-rows-4` moved to Future with its prose. Locked by `TestGryphonMixedReturn` in `tap_grid/tests/test_gryphon.py`. **Gridkin consequence:** the oracle's `OracleUnmodeled("bare-variable RETURN projection")` and the fuzz generator's all-bare-or-all-projection RETURNs mean the differential lane cannot reach this; an `expected_error` scenario for the type-scan and union shapes belongs in gryphon_playground. |
| A row projection over several MATCH clauses answers ragged, per-clause rows (wrong rows) — `Issue# 1565 - tap` | Resolved locally 2026-12-03; unpublished; owner ruling Q13a | A multi-`MATCH` union is defined for nodes and edges only (`req-grid-traversal-lang-shape-5`). Over a node-only type-scan union, a field-path RETURN ran once per clause: `MATCH (f:grid_fixtures__leaf) MATCH (a:grid_fixtures__node) RETURN f.name AS fn, a.name AS an` answered four `{fn}` rows then six `{an}` rows; a clause projecting nothing emitted one empty `{}` row per entity; `LIMIT 1` was applied per clause (two rows for two clauses, against `req-grid-gryphon-limit-2`); and `ORDER BY fn` was refused with a false "not a RETURN output" message. Aggregates and every other path already refused, and the `ORDER BY` / `LIMIT` envelope refusal told union callers to "write a row projection", which led straight here. No consumer was found (stored Searches, installed plugins, plugin checkouts, the Gridkin corpus, git-serious's union, which is a RETURN-omitted envelope); only tap's own tests used the shape. **Ruled 2026-12-03 by the owner (Q13a): refuse.** Repair: `_reject_row_projection_over_union` refuses, above the dispatch fork and before any SQL, any non-envelope RETURN over more than one mandatory MATCH clause, keeping the "exactly one top-level MATCH" wording and naming the remedy (one query per clause, or a bare-variable RETURN for the graph). The `_execute_ast` aggregate guard (now any row projection) and the advanced executor's refusal stay as backstops. Spec: `req-grid-traversal-lang-shape-12` added; order-by-7, limit-6, order-by-envelope-9 and the executor's ORDER BY / LIMIT refusal text no longer advise a row projection for a union. Locked by `TestGryphonUnionRowProjection` in `tap_grid/tests/test_gryphon.py`. **Gridkin consequence:** the model oracle's comment (`model_oracle.py`) claims the executor already rejected this and skips it as `OracleUnmodeled`, and `_gen_union` never emits a RETURN item list; `expected_error` scenarios belong in gryphon_playground. (2026-12-03, owner ruling Q13a, tap#1565) |
| Multiple `WHERE` / `RETURN` clauses silently dropped | Resolved 2026-05-22 | The parser kept only the first `WHERE` / `RETURN` and silently discarded the rest — a query that lied about what it ran. Now rejected loudly at parse time as a `GryphonParseError` (`req-grid-traversal-lang-shape-6`). |
| Un-allowlisted `data`-lane field paths — `ROOT-1` (security) | Open — closing requirements drafted 2026-07-08 | All three `data`-lane field-path resolvers (`_typescan_orm_path`, `_orm_path_for_envelope_path` node+edge, `_bare_spine_orm_path`) strip the `data.` prefix and `__`-join the remaining tokens into a Django lookup with **no validation against declared fields** — one root cause, four confirmed manifestations: (1) *relation-crossing* — `MATCH (b:batch) WHERE b.data.actor.email = …` emits `INNER JOIN "tap_user"` (blind oracle), `RETURN b.data.actor.password` projects the hash; a `grid.read`-only actor reads user PII / hash / `is_superuser`; (2) *lookup/transform injection* (`n.data.version.regex`/`.isnull`/`.year`) bypassing type-strictness; (3) *undeclared field* → uncaught `FieldError` → `500` error-shape/field-name oracle; (4) *`__`/bracket smuggling* (`b.data.actor__password`, `b.data["actor__password"]`). Type labels are safe (registry allowlist); the field-path resolvers are the hole. Closing (all `Proposed`): `req-grid-traversal-lang-relation-guard.sec` (**data-lane field-path allowlist** — every post-`data` token resolves to a declared field, all three resolvers, `WHERE`+`RETURN`; the innermost fix closing all four), `req-grid-traversal-exec-table-guard.sec` (shape-agnostic table-scope guard), `req-grid-traversal-exec-searchable.sec` (opt-in gate), `req-grid-search-readonly-role.sec` + `req-boot-search-role` (least-privilege DB role), `req-grid-db-permission-flaw.sec` (broad 42501 Flaw). |
| Raw endpoint runs on the writable `default` connection (security) | Open — closing ACID drafted 2026-07-08 | The production raw endpoint (`tap_api/routers/gryphon.py`) calls `execute_gryphon_raw` with no `db_alias`, defaulting to the **writable `default`** connection, not `search_readonly`. Harmless today (ORM emits SELECT-only) but means the read-only backstop the security design assumes — write-block Flaw, resource GUCs, future DB grant — is **not engaged on the live raw path**. Closed by `req-grid-traversal-exec-scope.sec-5` (every entrypoint binds the read-only alias). |
| No Gryphon query resource bounds (availability) | Open — requirement drafted 2026-07-08 | A read that is legitimate in scope but pathological in cost has no time/disk/memory/row ceiling today. `req-grid-traversal-exec-resource-bounds.sec` adds role-pinned `statement_timeout`/`lock_timeout`/`temp_file_limit`/`work_mem` + an application default result-row cap (native backstops only; pre-execution cost gate via `pg_plan_filter` and OS isolation are named-deferred). |
| Dotted dimension key via dot-steps returned a silent zero rows (**B2**) — `Issue# 781 - tap` | Resolved 2026-09-23 (unreleased); design ruled by the owner | `MATCH (n:…) WHERE n.dimensions.tap.cloud IS NOT NULL RETURN n` returned **0 rows, no error**, against entities carrying `{"tap.cloud": "aws"}`; the bracketed spelling `n.dimensions["tap.cloud"]` returned the row. Cause (traced, not guessed): both JSON-spine resolvers (`_typescan_orm_path`, `_orm_path_for_envelope_path`) `__`-joined every step after `dimensions` individually, so `dimensions.tap.cloud` lowered to `entity__dimensions__tap__cloud` → `dimensions #> ARRAY['tap','cloud']` (a **nested** path), while the bracket form lowered to `dimensions -> 'tap.cloud'` (a **flat** key). `Entity.dimensions` is flat by construction with dotted key names (`req-grid-dimension-em`), so the nested reading can never match; under 3VL the missing path is NULL and `IS NOT NULL` / `=` were quietly false. This hit essentially **every real TAP dimension key** — the house convention is dotted (`tap.cloud`, `git.host`, `deployment.environment.<env>`) — and went unnoticed only because the first probe used a dot-free key (`dcom`). **Ruled 2026-09-23 by the owner (option a):** a path of more than one step after `dimensions` is REFUSED with an error naming the bracketed form, and is never reinterpreted as a whole key (`req-grid-dimension-query-form` in `spec-grid-dimension.md`, `Issue# 784 - tap`; the traversal-language half is `req-grid-traversal-lang-envelope-paths-9`). One step stays legal in either spelling. **The rival was built first and then reversed:** the initial fix treated a maximal run of dot-steps as ONE key, so `n.dimensions.tap.cloud` ≡ `n.dimensions["tap.cloud"]` and worked. That was declined — it makes one query text mean two things depending on the data, and a genuine typo would still answer with a silent zero. Counting STEPS rather than dots is what also refuses `["a"]["b"]`; admitting the bracketed nesting would only relocate the same bug. The original repair routed the two then-counted resolvers through `_json_spine_inner_path`; it missed the independent labelless spine resolver, repaired on 2026-10-27 in the separate entry above. All three now use the shared helper. Locked by `TestGryphonDimensionsMultiStep` in `tap_grid/tests/test_gryphon.py` (bracketed presence/equality/non-match/absent-key, the single-dot-step boundary, dotted refused naming the bracketed form, three-segment refused, bracket-nesting and mixed refused, never-reinterpreted, and BOTH dispatch sites refusing) — all eight refusal cases go red when the guard is reverted. Gridkin: `dimensions.gridkin.json` scenarios 1 and 4 are rejections. |
| Backtick-quoted identifiers unsupported by the grammar | Open — worth revisiting, and more interesting than it was | ``n.dimensions.`tap.cloud` `` is a parse error ("No terminal matches '`'"). Found alongside B2 on 2026-09-23. **Its weight changed with the 09-23 ruling:** the earlier note here said backticks were mere Cypher-parity ergonomics *because* the dotted and bracketed spellings both worked. They no longer both work — the dotted form is refused — so bracket is now the ONLY way to address a dotted house key, and backticks would be the second. Still not a correctness gap (the bracket form is complete and is what the error message names), so it stays a separate ergonomics decision. |
| A variable reused INSIDE one pattern was not unified (**B1**) — `Issue# 780 - tap` | Resolved 2026-09-23 (unreleased) | `MATCH (p)-[:A]->(x)-[:B]->(o)<-[:B]-(p) ... RETURN p.name` returned **4 rows where 1 was correct**, with no error — reported by session `highbar` 2026-09-22 against okta data, reproduced on `grid_fixtures` vocabulary. The neighbouring spellings were all already fenced: reuse across `MATCH` clauses raises (`req-grid-traversal-lang-shape-8`) and a comma join raises ("exactly one pattern per MATCH clause"); only reuse within one pattern was silent, because it is the only one the linear chain lowering can actually express. Cause (traced, not guessed — the reporter's cross-product reading was close but wrong in mechanism): `_build_var_bindings` keeps the FIRST occurrence of a name and skips the rest (`if ... not in bindings`), and `_build_chain_queryset` names each node position independently, so the repeat position was not a fresh binding — it was **no binding at all**, an unconstrained join position contributing only its own label filter. The captured SQL showed it: the second hop was joined and its endpoint Entity never was. Fix: `_repeated_variable_equality_filters` emits an identity equality from every repeat position back to the variable's first, folded into the same `.filter()` as the structural filters, so it compiles to `tap_edge.from_entity_id = T4.from_entity_id` — one SELECT, no extra join. Rejection was the rival fix and was declined: the join is expressible here, Gryphon has no var-to-var `WHERE` comparison to offer as a remedy, and apply beats refuse when apply is available. Two adjacent shapes ARE refused, because their executors cannot unify: one name used for both a node and an edge, and `OPTIONAL MATCH` reusing its mandatory variable. `req-grid-traversal-lang-shape-9`; locked by `TestGryphonInPatternVariableReuse` (`tap_grid/tests/test_gryphon.py`) and `TestInPatternVariableReuseIsAJoin` + four construct-effect cases (`tap_grid/tests/test_gryphon_construct_effect.py`). |
| A retired edge reached through a join was still matched (wrong rows) — `Issue# 811 - tap` | Resolved 2026-09-25 (unreleased; Part 1 of the read scope) | `MATCH (a)-[:L]->(b)-[:L]->(c) WHERE a.entity_id = $a RETURN c.name` returned **1 row where 0 was correct** after the `b->c` edge was retired, while retiring the `a->b` edge returned 0. Also measured on `grid_fixtures` before the fix: the same defect written right to left (1 row, expected 0); a live edge onto a tombstoned endpoint (rows `B, D`, expected `B`; envelope nodes `A, B, D`, expected `A, B`); an OPTIONAL MATCH out-degree counting a retired edge (2, expected 1); a NOT EXISTS guard chain broken at its second hop still guarding its target. Cause (traced): liveness was a side effect of `LiveManager`, which filters only a queryset's ROOT model; every relation reached through `edges_out` / `edges_in`, both endpoints, the NOT EXISTS inner pattern and the OPTIONAL MATCH `Count(filter=...)` were unscoped. Fix: `req-grid-traversal-exec-read-scope` — one scope module (`tap_grid/gryphon/read_scope.py`) every read is built from, and a compiled-query check that refuses to execute a read with any unscoped spine or grid-table alias. Locked by `tap_grid/tests/test_gryphon_read_scope.py`. The Gridkin property campaign across all shapes is the ruled follow-up (Part 2). |
| NOT EXISTS correlated a far inner node through a second, untyped join (wrong rows) | Resolved 2026-09-25 (unreleased) | Found while building the read scope, independent of liveness. `NOT EXISTS { MATCH (g)-[:GUARD]->(h)-[:GUARD]->(t) }` applied its `OuterRef` correlation on `t` in a separate `filter()`; `t` sits past the inner root edge, on a multi-valued relation, so Django added a second join of ANY edge from `h` onto `t`. An `h -[:OTHER]-> t` edge then satisfied the correlation while `h`'s `GUARD` edge to somewhere else satisfied the structure, and `t` was wrongly treated as guarded (measured: `['D']` where `['B', 'B', 'D']` was correct). The inner WHERE had the same shape. Fix: the correlation and the inner WHERE fold into the inner chain's one `filter()` (`req-grid-traversal-exec-read-scope-7`); locked by `test_not_exists_correlates_on_the_structural_hop`. |
| RETURN cannot project a JSON key that is not an identifier (`aws:…`, `app.kubernetes.io/…`, `cost-center`): WHERE reads the bracket key, RETURN refuses it, and the only route is whole nodes (capability gap, GRY-1) — tap 0.7.1 | Open — capability proposal to George via atc2; help remedy fix pending | Scenario (invented): `example__server` with tags `{"env":"test","aws:autoscaling:groupName":"web-asg","cost-center":"42"}`. `RETURN s.data.tags.env AS e` works. `WHERE s.data.tags["aws:autoscaling:groupName"] = "web-asg"` works. `RETURN s.data.tags["cost-center"] AS c` is refused with `Inside the data lane only dot-steps are supported in v1`, whose remedy wrongly says a dot-step works when the key has no dots (it fails for colon and hyphen keys). A dotted colon key is a parse error. Owning spec: `req-grid-traversal-exec-row-materialization-16` (Future: "Widen RETURN projection to match WHERE"). |
| COUNT counts matched paths, and there is no distinct count, so a fan-out edge over-counts without a signal (docs gap plus capability gap, GRY-2) — tap 0.7.1 | Open — docs fix in the GRY-3 PR; COUNT(DISTINCT) capability proposal to George via atc2 | Scenario (invented): asset `A` (tags.group `g1`) has probes `P1` and `P2` on it, and result `R` is reported by both. `COUNT(r)` gives 2 where the truth is 1. `COUNT(DISTINCT finding.entity_id)` is a parse error (`COUNT(DISTINCT ...) is not supported`). No WITH, UNWIND or sub-query exists, and several MATCH clauses UNION rather than join. Workaround: the projection gives one row per matched path. General rule for a distinct count per group: return the group key and the counted value (for an entity, its entity id; for a field, the field value) as RETURN columns. In the caller, drop rows where the counted value is null, dedupe on (group key, counted value), and count per key. An empty group counts 0; re-add it from the key list if zero rows are needed. Deduping on the value alone is wrong: a value that belongs to two groups would be dropped from one of them. |
| The Cypher-divergence ledger and help omit `<>` (write `!=`) and DISTINCT, and the parse error gives no hint about `!=` (docs gap, GRY-3) — tap 0.7.1 | Resolved locally 2026-12-13; unpublished (GRY-3 PR); parse-error hint still open | `WHERE x.data.status <> "closed"` is a parse error. `docs/misc/doc-dev-gryphon-vs-cypher.md` had no `<>` or DISTINCT row; the help named neither. The GRY-2 path-count note now sits beside them in both. The parse error itself still does not name `!=`; that is a code-side hint, not yet done. |
| RETURN of a dimension value is refused, the help says a dimension can be a RETURN column, and the refusal points at the data lane (defect in the help and refusal text, GRY-4) — tap 0.7.1 | Open — help and refusal-text fix pending; whether RETURN should walk into dimensions is a capability (proposal to George) | Scenario (invented): `grid_fixtures__node` with dimension `{"tap.cloud":"aws","zone":"a"}`. `WHERE n.dimensions.zone IS NOT NULL` works. `RETURN n.dimensions.zone AS z` is refused: `Spine field 'dimensions' cannot be walked into. For nested access use <var>.data.<field>...`, which points at the data lane, where dimensions do not live. The help's field-paths topic gave `n.dimensions["<dotted.key>"]` with no RETURN limit. Root: `tap_grid/gryphon/executor.py` `_reject_non_projectable_return_path` (~L1712–1754): RETURN is narrower than WHERE on purpose. |
| RETURN cannot step into a list in a JSON data field: an index step (`n.data.<list>[0]`) is refused and a dot-step into the list reads null, so a per-item field inside a list can be neither shown nor filtered on (capability gap, GRY-5), evidence from tenable-tap#87 — tap 0.7.1 | Open — capability proposal, George's call (wishlist entry only; no build) | Scenario (invented): a node whose data field `package_observations` is a list of objects `[{"name":"pkg-a","version":"1.0"}]`. `RETURN n.data.package_observations[0] AS p` is refused with `Inside the data lane only dot-steps are supported in v1`. `RETURN n.data.package_observations.name AS name` reads null, not an error. So the fixed version inside a list of observations cannot be shown or filtered on. Owning spec: `req-grid-traversal-lang-filters-jsonpath` (Proposed: JSONPath array access is not built). |

## What's Deliberately Not In This Doc (In-Flight Elsewhere)

Three Gryphon-adjacent workstreams are actively in flight on other sessions or recently landed. Each is excluded from this wishlist:

- **Three-lane envelope shape** (`spec-grift-envelope.md`). Unifies node and edge response shapes under a top-level spine surface + a `data` lane (per-model fields) + a `display` lane (consumer-namespaced rendering hints). It has since landed in the subgraph serializer — the three-lane shape is what Gridkin scenarios assert against today. `spec-grift-envelope.md` is `In Development`, with acceptance criteria still settling; if its remaining ACIDs change the envelope shape, affected Gridkin expected envelopes regenerate as a coordinated change under the snapshot discipline.

- **BaseModel field reach** — extending Gryphon's predicate and projection surface to reach into typed BaseModel fields (not just Entity envelope fields). Recent in-development requirement `req-grid-traversal-lang-envelope-paths` in the language spec.

- **JSON nested-object search** — predicate access into nested JSON structures on JSONField columns. Closely related to `req-grid-traversal-lang-filters-jsonpath` (Proposed); intended to put Gryphon one-up on Cypher's flat property model.

If a future reader finds that one of these has landed since this doc was last touched, the wishlist may need a corresponding compaction — items that depended on these in-flight pieces become available to plan against, and corresponding wishlist text may overlap with delivered behavior.

## Stance on Cypher

Gryphon takes Cypher seriously as a reference but rejects compatibility as a goal.

**What we borrow from Cypher**: notation that improves readability (the `MATCH ... WHERE ... RETURN` clause structure; the `(node)-[edge]->(node)` pattern syntax; the `(:label)` typing; the `$param` runtime input convention; the read-only-by-default posture). The familiarity tax for an engineer who has used Neo4j or Memgraph is low, which matters when those are the engineers we want to be productive.

**What we deliberately diverge from**: Cypher's null semantics, Cypher's property-bag node model, Cypher's ~150 built-in functions, Cypher's mutation surface (CREATE/MERGE/SET/DELETE — Gryphon is read-only), Cypher's variable-length path semantics in their full generality, and Cypher's quirky type coercions. These divergences are not accidents; they reflect TAP's strict service-layer + typed-BaseModel data model and our preference for a small, predictable surface over a large familiar one.

**What we don't pre-commit to**: any specific subset of Cypher we claim to implement. Compatibility claims invite a maintenance burden (conformance kits, version tracking, edge-case parity) that is below the bar until external demand signals it (e.g. the eventual satellite system might want plugin authors to write portable queries).

The TCK — openCypher's Technology Compatibility Kit — *is* useful to us, but as a **scenario mine**, not a test suite to port. The hard-won knowledge in the TCK is "these corner cases historically broke real graph engines"; the queries themselves are downstream of that knowledge. The TCK-as-inspiration workflow is captured in detail under [Validation Contract for Gryphon Work](#validation-contract-for-gryphon-work) below and formally in the TCK-inspiration requirement of `spec-gridkin-v0.md` (gryphon_playground plugin repo).

## Validation Posture: Why We're Investing Here Specifically

Gryphon is being authored largely by AI. The user (the one human in this loop) is reasonably uncomfortable with a load-bearing system being extended without him reading every line — and the audit done in conversation that produced this doc surfaced several quality-discipline gaps that justify the discomfort. The findings, in priority order:

1. **Almost every existing Gryphon test asserts on a derived fact, not against an independent oracle.** Tests look like: seed Frodo and the Ring, run the query, assert `count == 2`. Where did the `2` come from? From the same mental model that wrote the executor. A consistent JOIN-inflation bug — where the executor overcounts by exactly the same factor every time — would pass every current test. The tests prove internal consistency, not correctness.

2. **Roughly 38 of 65 spec requirements have no traceable test.** Most untraced requirements are language-surface (JSONPath syntax variants, parameter scoping, return variants) and the trace-gap is partly bookkeeping rather than coverage absence — but the bookkeeping absence means nobody can confidently audit which requirements are actually covered.

3. **The NOT EXISTS executor path has an explicit comment about "fix for multi-hop COUNT inflation" with no corresponding test that verifies inflation does not happen.** Of the existing tested-but-fragile execution paths, this is the most concerning — it's the one the executor author *noticed* could be wrong, but didn't pin down.

4. **Graph topology corners are absent from tests entirely**: cycles, self-loops, multi-edges between the same node pair, soft-deleted entities, NULL property values, dimension-scoped queries. Each one is a one-line graph change away from blowing up correctness silently.

5. **No HTTP-layer integration tests.** The `tap_api/routers/gryphon.py` endpoint has no end-to-end coverage. Bugs in envelope marshaling, layer parameter propagation, or error-to-HTTP-status mapping would not be caught by any current test.

6. **No way to see the SQL Gryphon emits without instrumenting the test.** This is a tooling gap — the executor compiles to Django ORM `QuerySet`s whose `.query` attribute holds the compiled SQL, but there's no developer-facing surface that exposes it. This particularly matters for the human-in-the-loop verifiability problem: a developer who wants to spot-check correctness without reading executor source has no leverage today.

The validation contract below addresses each of these gaps in proportion to its severity. Notably absent from the contract: building a Cypher-style differential-testing harness, generating random queries via sqlsmith-style tooling, or building a full performance benchmark suite. Those are powerful techniques used by mature query-engine teams (SQLite, PostgreSQL, DuckDB) but are premature for the solo dog-food window TAP is currently in (per `project_solo_dogfood_window`). They are named as [Future Seams](#future-seams-appendix) so we don't reinvent them by accident later.

## Wishlist: Features Organized by Demand-Shape

Each bucket below collects features that get pulled in by the same kind of demand — table-panel demand, predicate-power demand, dashboard-summary demand, etc. The buckets are deliberately not "Cypher clauses" because that framing produces a feature list whose priorities are set by Cypher's evolution, not TAP's.

Each item carries:

- **What** — what the feature looks like in Gryphon syntax (with one or two short examples)
- **Why we'd want it** — the demand-shape rationale; what makes it hurt to be without
- **What pulls it in** — the concrete demand signal that would promote it from "future" to "now": which Rampart roadmap step, which panel type, which kind of dashboard query
- **How it touches the executor today** — which existing dispatch branch or scaffolding it builds on; what's already half-built
- **Status flag** — `extract-ahead` (recommended to ship before specific demand because the shape is shared by many anticipated queries), `wait-for-signal` (the value is real but committing engineering now is premature), or `future-seam` (named for vocabulary consistency; building deferred until demand)
- **Validation contract size** — a rough sense of how many Gridkin scenarios and fixtures the feature would require, to help with sequencing

### Bucket A — Table & Panel Ergonomics

The pull here is from `tap_web` panel demand, not from Cypher envy. Pagination, sorting, and limiting are wrapped *outside* Gryphon today (in the Search service layer). That worked when every query produced a graph envelope to render in Cytoscape, but breaks down as table panels (`panel-table.js`) become the dominant view shape for compliance dashboards, KSI scoreboards, and finding lists. A table panel that shows the top 20 failing controls cannot construct that result without `ORDER BY` and `LIMIT` inside the query — outside-the-query pagination over an unsorted result is incoherent.

#### A1. `ORDER BY`

**What.** `RETURN entity, COUNT(finding) AS findings ORDER BY findings DESC`. Order rows in the result envelope (or graph envelope, with consistent node order) by one or more projected columns, ascending or descending.

**Why we'd want it.** Without it, the order of rows in any Gryphon response is implementation-defined (whatever the ORM produced). Table panels paging across results need stable, defined ordering. Aggregation results without ordering are useless ("top N" is the most common dashboard verb).

**What pulls it in.** The first table-panel-driven dashboard. KSI scoreboard, finding lists, compliance status tables — all wait on this.

**How it touches the executor today.** Maps to Django ORM `.order_by(...)`. Cleanly. The compiler's `_apply_aggregation` and `_apply_projection` stages would gain an order-by stage between projection and final materialization.

**Status flag.** `extract-ahead` — heavily anticipated, low cost, no half-built scaffolding to worry about. Worth shipping before the first table-panel dashboard demands it.

**Validation contract size.** ~3-5 Gridkin scenarios. One fixture (`sparse_dense.grift.json`). Corners: stable ordering with ties, ordering by aggregated column, ordering by projected expression, ordering across multiple columns, descending vs. ascending.

#### A2. `LIMIT`

**What.** `RETURN entity ORDER BY entity.name LIMIT 20`. Cap the number of rows returned.

**Why we'd want it.** Same demand source as `ORDER BY`. Today the Search service wraps Gryphon with an external limit, but that's a hack — the ORM ends up materializing all matching rows and then slicing in Python, which is the opposite of what `LIMIT` exists for. In-query `LIMIT` translates to SQL `LIMIT` and lets the database short-circuit.

**What pulls it in.** Same as `ORDER BY` — table panels, "top N" queries. Also useful for the `gryphon explain` demo surface where a developer wants to see a small representative sample of a large query result.

**How it touches the executor today.** Django ORM slicing — `qs[:N]` compiles to SQL `LIMIT`. Trivial wiring.

**Status flag.** `extract-ahead`. Pair with `ORDER BY`.

**Validation contract size.** ~2-3 Gridkin scenarios. Corners: LIMIT with and without ORDER BY (the latter explicitly documents the ordering is undefined), LIMIT 0, LIMIT larger than result set.

#### A3. `SKIP` / `OFFSET`

**What.** `RETURN entity ORDER BY entity.name SKIP 20 LIMIT 20`. Skip the first N rows.

**Why we'd want it.** Pagination at the query level for table panels. Today the Search service wraps with an outer offset; same Python-slicing issue as LIMIT.

**What pulls it in.** A multi-page table panel.

**How it touches the executor today.** Same path as LIMIT (Django ORM slicing).

**Status flag.** `extract-ahead`, but lower priority than ORDER BY + LIMIT — single-page table panels are useful well before multi-page ones become a need.

**Validation contract size.** ~2 Gridkin scenarios. Corners: SKIP beyond the result set, SKIP without ORDER BY (documented undefined behavior).

#### A4. `DISTINCT`

**What.** `RETURN DISTINCT entity_type`. Deduplicate rows.

**Why we'd want it.** Common verb in summary queries: "what distinct entity types do we have in this dimension?" Today expressible with COUNT and implicit GROUP BY, but `DISTINCT` is the readable form and is what people reach for.

**What pulls it in.** Summary tiles, filter dropdowns ("which dimensions exist?"), any "what kinds of X do we have" query.

**How it touches the executor today.** Django ORM `.distinct()`. Composes cleanly with aggregation.

**Status flag.** `extract-ahead`, paired with the rest of bucket A.

**Validation contract size.** ~2 Gridkin scenarios.

### Bucket B — Predicate Power

The pull here is from dashboard filter intent. A panel that lets a user say "show me only the aws_lambda *and* aws_ec2_instance entities tagged with environment=prod *or* environment=staging" produces a Gryphon query whose `WHERE` clause needs more than equality and AND/OR/NOT over single-step field paths.

Today's predicate surface supports `=`, `!=`, `<`, `>`, `<=`, `>=`, `AND`, `OR`, `NOT` over single-dot-step field paths plus single-level JSON bracket access (`node.tags["env"]`). That's a useful core. The gaps below are the predicate vocabulary that dashboard filters routinely demand.

#### B1. `IN` lists

**What.** `WHERE n.entity_type IN ['aws_lambda', 'aws_ec2_instance']`. Match against a list of values.

**Why we'd want it.** The single most common shape of dashboard filter ("type is X or Y or Z") is currently written as `n.entity_type = $a OR n.entity_type = $b OR n.entity_type = $c`, which scales poorly past two values and is awkward for parameterization (a filter that lets the user pick any subset of N options can't be expressed without query rewriting).

**What pulls it in.** Any multi-value filter on a categorical field. Samsite's landing-page panel already filters by `entity_type__startswith='aws_'` — once any panel filters by an explicit subset of types, this lands.

**How it touches the executor today.** Django ORM `__in=[...]`. Direct map.

**Status flag.** `extract-ahead`. Heavy demand, low cost.

**Validation contract size.** ~3-4 Gridkin scenarios. Corners: empty list, list with one element, list with NULL (does Gryphon match NULL membership? Per our null semantics, this should be a defined choice and Gridkin pins it).

#### B2. `STARTS_WITH` / `ENDS_WITH` / `CONTAINS`

**What.** `WHERE n.entity_type STARTS_WITH 'aws_'`. Substring matching on string fields.

**Why we'd want it.** Samsite's current ORM-based search uses `entity_type__startswith='aws_'` directly. The fact that we needed to reach for the ORM there is the Gryphon-over-ORM rule firing — a demand signal that Gryphon should grow this predicate. Useful broadly for type-prefix filters, name searches in finders, log-grep-style dashboard search boxes.

**What pulls it in.** Already pulled in by samsite's current pass-1 ORM query, but the demand signal hasn't been formalized into a feature pull yet — samsite is deliberately pass-1 and unfiltered. When a samsite-style dashboard wants user-typed search, this is the predicate.

**How it touches the executor today.** Django ORM `__startswith`, `__endswith`, `__contains`. Direct map. Case sensitivity is a design choice — Cypher has both `STARTS WITH` (case-sensitive) and `STARTS WITH ... CASE INSENSITIVE` (Memgraph extension); Gridkin scenarios should pin which we choose.

**Status flag.** `extract-ahead`. The demand signal is already detected.

**Validation contract size.** ~4-5 Gridkin scenarios. Corners: case sensitivity, empty needle, special characters in needle (regex-like characters in non-regex predicate).

**Backlog — wildcard / regex-like matching (discharged 2026-05-28).** B2 ships three fixed, explicit operators (`STARTS_WITH` / `ENDS_WITH` / `CONTAINS`); a general pattern operator was deliberately deferred until a real query needed a shape the three fixed operators cannot express. That promotion happened with `req-grid-traversal-lang-regex` (`=~`) — Postgres ARE/POSIX-family regex with search semantics, driven by the `github_core` `__iregex` demand signal. The needle-escaping / case-sensitivity surface that motivated keeping B2 narrow is now the explicit deal of `=~`: query authors writing `=~` opt into regex syntax, and `(?i)` is the case-insensitive shape.

#### B3. `IS NULL` / `IS NOT NULL`

**What.** `WHERE n.deleted_at IS NULL`, `WHERE n.description IS NOT NULL`.

**Why we'd want it.** Becomes important once the BaseModel reach work (in flight on another session) lands, because many BaseModel fields are nullable. Also useful for soft-delete-aware queries (`WHERE n.deleted_at IS NULL` is the standard "live entities only" filter).

**What pulls it in.** The BaseModel reach landing. After that, every dashboard that queries typed model fields will benefit.

**How it touches the executor today.** Django ORM `__isnull=True/False`. Direct map.

**Status flag.** `extract-ahead`, but probably ordered after the BaseModel reach lands so the demand signal is concrete.

**Validation contract size.** ~3 Gridkin scenarios. Tied to soft-delete corner cases in `fixtures/soft_deletes.grift.json`.

#### B4. Label-union node patterns: `(n:type1|type2)`

**What.** `MATCH (n:aws_lambda|aws_ec2_instance)`. A node pattern that matches if any of the listed labels apply.

**Why we'd want it.** Polymorphic queries — "anything that runs compute" includes Lambdas, EC2, ECS tasks. Today this is written as multiple MATCH clauses (which already UNION) or as `WHERE n.entity_type IN [...]`, both of which separate the label-typing from the pattern, hurting readability and indexing.

**What pulls it in.** Polymorphic dashboards. "Show all compute resources and their findings" needs this.

**How it touches the executor today.** Multi-MATCH-with-UNION semantics already exist; this is sugar for that pattern with the difference that the union is at the pattern level (single QuerySet with `__in` on entity_type) rather than the result level (multiple QuerySets unioned).

**Status flag.** `extract-ahead`. Polymorphism is real and recurring.

**Validation contract size.** ~3 Gridkin scenarios. Corners: union of two types, union of three types, union with a label that has zero entities in the fixture.

#### B5. Predicate on an input alone: `$p IS NULL` — SHIPPED 2026-09-23

**What.** `WHERE $org IS NULL OR o.data.login = $org` — a predicate about a PARAMETER rather than
about graph data, so an optional filter can widen instead of constrain when its input is not
supplied.

**Why we wanted it.** The commonest filter shape in the product: "an optional `?x=` filter; when
absent, return everything." There was no way to express it, and the absence produced three
*different* workarounds across four plugins (tap#360, reported by session `highbar` 2026-09-22) —
okta-tap's type-slug sentinel, duo-tap's + gitlab-tap's over-matching `STARTS_WITH $x AND
ENDS_WITH $x` pair (both pinned with STRICT XFAIL tripwires that start failing now, by design),
and teleport-tap simply not parameterizing its scene searches at all. Three workarounds for one
missing construct is the language's problem, not the callers'.

**This entry was NOT here when the work started.** The gap was reported as "logged as L1"; it was
not logged anywhere in this doc, which is a miss against the "log it here" rule the Known Issues
section states. Recorded now, in the bucket its demand-shape belongs to.

**Semantics, because this is the part that ships subtly broken.** ABSENT (no key in `inputs`)
stays a hard error — a param named in a query is still required, and the alternative would silently
widen a query to everything whenever a caller forgot to wire the filter. NULL (supplied `None`)
means "do not constrain". `""` is an ordinary value that matches only a literally-empty field, so a
caller wiring a blank `?org=` maps it to `None` itself.

**How it touched the executor.** Not a lowering at all: a fold at the single parse-and-execute
chokepoint resolves the input predicates against the supplied inputs and rewrites the WHERE tree
with the constants folded out, so no predicate walker ever meets the new leaf and the widened query
emits the genuinely unfiltered SQL. A WHERE that folds to constant FALSE is refused with a named
remedy rather than guessing an empty-result shape.

**Status flag.** Implemented — `req-grid-traversal-lang-param-null` in
`spec-grid-traversal-language.md`; locked by `TestGryphonParamNullParser` /
`TestGryphonParamNullExecutor` in `tap_grid/tests/test_gryphon.py`. **Gridkin scenarios and the
model oracle are the open half**: `gridkin/model_oracle.py` raises `OracleUnmodeled` on an
unknown predicate leaf (an honest skip, never a fake green) and `gridkin/fuzz.py` generates no
`$param` at all, so the differential lane does not cover this construct until the plugin repo adds
a `ParamNullTest` branch.

### Bucket C — Aggregation Beyond `COUNT`

Today Gryphon supports `COUNT(...)`, `MIN(...)` and `MAX(...)` with implicit GROUP BY. `COUNT` is the entry-level aggregate. The pull for additional aggregates comes from compliance and KSI scoreboards: "average remediation time per resource type," "max severity per resource," "total cost-impact per finding category," "the list of finding IDs per resource so the panel can drill in without a second query."

#### C1. `SUM` / `MIN` / `MAX` / `AVG`

**What.** `RETURN resource, SUM(finding.cost_impact) AS impact ORDER BY impact DESC LIMIT 10`. Standard numeric aggregates.

**Why we'd want it.** The "top N by some quantitative score" query shape is core to dashboards. Without these, every quantitative summary becomes a multi-pass: Gryphon returns the rows, Python sums them. That defeats most of Gryphon-over-ORM's value.

**What pulls it in.** The KSI scoreboard (sum of weighted findings per resource); any cost or risk roll-up panel; first paid assessment's "tell me what to fix first" view.

**How it touches the executor today.** Maps to Django ORM `Sum/Min/Max/Avg` annotation. The existing aggregation path in `_compute_rows` already handles `Count`; extending to the other aggregates is parallel work, not a new dispatch path.

**Status flag.** `MIN` and `MAX` landed (2026-10-15) as `req-grid-gryphon-minmax` in `spec-grid-gryphon-multihop-aggregation.md`: typed data-lane fields (integer, number, date-time, date), implicit GROUP BY shared with `COUNT`, NULLs ignored. They also work over a node-only scan (`MATCH (a:T) RETURN MAX(a.data.f) AS m`, `req-grid-gryphon-nodeonly-agg`). `SUM` and `AVG` remain `wait-for-signal` (no concrete query yet).

**Validation contract size.** ~5-6 Gridkin scenarios (one per aggregate, plus interaction with GROUP BY, plus NULL handling). `MIN`/`MAX` shipped with `scenarios/minmax.gridkin.json` (8 result scenarios, 13 rejections).

#### C2. `COLLECT`

**What.** `RETURN resource, COLLECT(finding.entity_id) AS findings`. Collect the values of the aggregated column into a list, one list per group.

**Why we'd want it.** Massive N+1 defeater. A panel that shows "each resource with its findings" today either runs N queries (one per resource) or runs one query and reassembles in Python. `COLLECT` lets the SQL do the grouping and the Python code receives `{resource: [finding_ids]}` directly.

**What pulls it in.** Any drilldown panel where the parent row needs to know its children's IDs to construct expand-handlers. Common in tap_web table panels.

**How it touches the executor today.** Django ORM `ArrayAgg` (PostgreSQL-specific, which we are). Maps cleanly; preserves order via `ordering=...` argument.

**Status flag.** `extract-ahead`. Distinct from the numeric aggregates because it has different downstream consumers and unlocks UI shapes that don't yet exist.

**Validation contract size.** ~4 Gridkin scenarios. Corners: empty collect (group with zero rows), ordering inside the collected list, distinct vs. non-distinct collection.

#### C3. Post-aggregate filtering (`HAVING`-equivalent)

**What.** `RETURN resource, COUNT(finding) AS f WHERE f > 5 ORDER BY f DESC`. Filter on aggregated columns.

**Why we'd want it.** "Show resources with at least N findings" is a common scoreboard shape. Today expressible by post-Python-filtering, which leaks aggregation results into the application layer.

**What pulls it in.** Threshold-driven dashboards ("which resources have more than X findings?"). Comes naturally with bucket A's table-panel demand.

**How it touches the executor today.** Two implementation choices: (a) a literal `HAVING` keyword, which parallels SQL semantics, or (b) the `WITH` clause from bucket F, where post-aggregate filtering is expressed as a pipelined `WHERE` after the aggregate. Cypher chose (b) — `WITH` subsumes `HAVING`. We probably should too, because the broader pipelining value of `WITH` exceeds the narrower value of `HAVING`. **See bucket F1.**

**Status flag.** Folded into `WITH` (F1). Don't ship as a separate feature.

**Validation contract size.** Subsumed by F1.

### Bucket D — Outer-Join Shapes

This is the bucket where the headline missing feature lives. The single most under-served query shape in current Gryphon is "show me every X, and *if* it has a related Y show me that too" — the left-outer-join shape. Without it, every dashboard that wants to surface entities-with-and-without-related-things becomes a UNION of two queries (one with the relationship, one with `NOT EXISTS` for the absence), which is unwieldy and impossible to aggregate cleanly.

#### D1. `OPTIONAL MATCH` 🌟

**What.**

```
MATCH (l:aws_lambda)
OPTIONAL MATCH (l)-[:HAS_FINDING]->(f:finding)
RETURN l, COUNT(f) AS findings
```

A second MATCH pattern that, if it doesn't bind, leaves its variables as NULL rather than dropping the row.

**Why we'd want it.** This is the load-bearing missing primitive for compliance dashboards. The worked example from conversation: "show me every aws_lambda and how many findings each has." Written with regular MATCH:

```
MATCH (l:aws_lambda)-[:HAS_FINDING]->(f:finding)
RETURN l, COUNT(f) AS findings
```

This silently drops every Lambda with zero findings. The clean Lambdas vanish from the scoreboard — exactly the opposite of what a scoreboard should do.

With OPTIONAL MATCH, every Lambda appears; `f` is NULL where there's no finding; `COUNT(f)` correctly returns 0 (because COUNT ignores NULLs — the one place Cypher's null semantics actually help).

Generalize: every "per-entity score" panel — KSI scoreboard, "resources with their compliance status," "Lambdas and their attached role (where the role might not be attached)" — has this shape. Without OPTIONAL MATCH, every such query becomes a UNION ("entities with finding" UNION "entities without finding"), which is awkward to write and impossible to aggregate over cleanly.

**What pulls it in.** Already pulled in by the first compliance dashboard, the KSI scoreboard, and effectively every Rampart-step demand. The single biggest extract-ahead win in this entire wishlist.

**How it touches the executor today.** Maps to a `LEFT OUTER JOIN` in the ORM-compiled SQL. The multi-hop join composer in `tap_grid/gryphon/executor.py` already builds joins; OPTIONAL MATCH is a per-hop flag (left-outer instead of inner) plus a NULL-aware result projection. It's not a new execution path; it's an annotation on the existing one.

**Status flag.** `extract-ahead` 🌟 — the highest-priority extract-ahead item in the entire wishlist.

**Validation contract size.** ~6-8 Gridkin scenarios. Corners explicitly mined from the openCypher TCK's `tck/features/clauses/optional-match/` folder. Likely intents to cover (subject to the TCK pass): basic optional pattern doesn't drop rows, OPTIONAL MATCH after MATCH inherits prior bindings, OPTIONAL MATCH inside a chain, OPTIONAL MATCH with WHERE inside vs. outside (a notorious Cypher gotcha — `OPTIONAL MATCH (a)-[r]->(b) WHERE b.x = 1` and `OPTIONAL MATCH (a)-[r]->(b) WHERE r.x = 1` behave differently depending on filter placement), COUNT over optional matches returning 0 not NULL, chained OPTIONAL MATCH where the second optional depends on the first.

#### D2. Positive `EXISTS { ... }`

**What.** `WHERE EXISTS { MATCH (n)-[:HAS_FINDING]->(f) WHERE f.severity = 'critical' }`. Mirror of the existing `NOT EXISTS` clause, for positive presence tests.

**Why we'd want it.** Symmetric to NOT EXISTS, which Gryphon already supports. The asymmetry today is uncomfortable — you can express "X has no Y" but the natural opposite "X has at least one Y" requires either an existing MATCH that may inflate row counts or a NOT NOT EXISTS workaround.

**What pulls it in.** Any "show only entities with at least one of X" filter. Common in compliance contexts — "show me only the resources that have an active finding."

**How it touches the executor today.** Mirror of the existing NOT EXISTS path. The correlated-subquery infrastructure is already in place; positive EXISTS is the same machinery with a sign flip.

**Status flag.** `extract-ahead`. Cheap to add given NOT EXISTS exists, valuable for vocabulary symmetry.

**Validation contract size.** ~3-4 Gridkin scenarios. Most TCK scenarios for positive EXISTS will translate intent cleanly.

### Bucket E — Reachability & Topology

The pull here is from Sam-demo-style zoom and from "blast radius" dashboards: "show me everything reachable from this account," "what depends on this role," "which resources can route traffic to this S3 bucket via any path of length up to 3." These are graph queries in the most graph-flavored sense — they're not really expressible in row-relational terms without ugly recursion.

#### E1. Variable-length paths `-[:EDGE*1..3]->`

**What.** `MATCH (a:aws_account)-[:CONTAINS*1..3]->(r) RETURN r`. Match a path of between 1 and 3 hops along the given edge type.

**Why we'd want it.** "Blast radius from this entity" is a classic graph query. Without variable-length paths, expressing "anything reachable in 1-3 hops" requires manually unrolling: `MATCH (a)-[:CONTAINS]->(r) RETURN r UNION MATCH (a)-[:CONTAINS]->(x)-[:CONTAINS]->(r) ...`. The unrolling gets worse the deeper you go and is impossible without an explicit upper bound. Hosted graph engines support this natively because it's the dominant graph-flavored use case.

**What pulls it in.** The Sam-demo "click to see reachability" interaction. Any dashboard that asks "what's affected if X breaks?". The "blast radius" mind-blower in the Rampart roadmap explicitly cites this shape.

**How it touches the executor today.** The grammar *already parses* `-[*1..3]->` syntax — this work is half-done at the grammar level. The executor explicitly rejects it. The implementation would compile to a recursive Common Table Expression (CTE) in PostgreSQL (`WITH RECURSIVE`). This is the heaviest engineering item in the wishlist by a meaningful margin; CTE composition with the existing JOIN-based executor is a real planner-level change, not a hop-level annotation.

**Status flag.** `wait-for-signal`. The user has explicitly stated they're waiting for a demand signal here — the parser scaffolding is half-done by design (it parses to indicate the language anticipates the feature; it rejects to surface the absence). When the first dashboard demand for reachability lands, the half-done grammar is the foothold; until then, holding.

**Validation contract size.** ~10-12 Gridkin scenarios (when promoted). Cycles, bounded vs. unbounded depth, zero-length matches, multi-edge interactions, performance behavior on deep graphs. The TCK has substantial coverage here under `tck/features/expressions/path/` and `tck/features/patterns/variable-length-paths/`.

#### E2. Path variables + path functions

**What.** `MATCH p = (a:aws_account)-[:CONTAINS*]->(r) RETURN length(p), nodes(p), relationships(p)`. Bind a path to a variable; functions to decompose paths.

**Why we'd want it.** Goes hand-in-hand with E1 — once you can express variable-length paths, you usually want to ask things *about* the path (how long? what nodes are on it? what edge types?). The grammar already supports binding `p =` at the pattern level; the executor rejects it.

**What pulls it in.** Same as E1 — usually demanded together. Drill-down UIs that want to render the path between two entities want `nodes(p)` and `relationships(p)`.

**How it touches the executor today.** Tied to E1's implementation. Path functions are additions to the projection surface that read the executor's internal path representation.

**Status flag.** `wait-for-signal`, paired with E1.

**Validation contract size.** ~4-5 Gridkin scenarios on top of E1's fixtures.

#### E3. `shortestPath((a)-[*]-(b))` and related

**What.** Cypher's syntax for shortest-path queries.

**Why we'd want it.** Less common than variable-length paths but specific shapes demand it (least-cost route between two services; closest compliance ancestor).

**What pulls it in.** Probably not until well after E1 lands and we have demand experience with reachability queries.

**How it touches the executor today.** Substantial — Postgres recursive CTE doesn't natively express shortest-path; would likely require a different execution strategy (multi-pass with cost tracking, or a dedicated graph extension if/when we add one).

**Status flag.** `future-seam`. Named so we don't reinvent the syntax. Hold until well after E1 has been in production for a while.

**Validation contract size.** Substantial when promoted; not estimated here.

### Bucket F — Pipeline / Composition

This bucket is where the second headline missing feature lives. Once we have aggregation beyond COUNT (bucket C) and outer joins (bucket D), the lack of pipelining becomes the binding constraint. Cypher's `WITH` is the keystone — it's the operator that lets you express "do this query, then filter on the result, then do another query."

#### F1. `WITH` 🌟

**What.**

```
MATCH (l:aws_lambda)
OPTIONAL MATCH (l)-[:HAS_FINDING]->(f:finding)
WITH l, COUNT(f) AS findings
WHERE findings > 0
RETURN l, findings
ORDER BY findings DESC
```

A pipeline operator. The output rows of one stage become the input scope of the next. The variables listed after `WITH` are the only ones visible downstream — earlier bindings get dropped.

**Why we'd want it.** Two jobs `WITH` does and nothing else does:

1. **Filter or transform after aggregation.** Today you can compute `COUNT(f) AS findings` but not say "and only keep groups where findings > 5" — you've already exited the query. `WITH` lets the count happen, then `WHERE` filters the post-count rows. (Subsumes the `HAVING`-equivalent from bucket C3.)

2. **Narrow scope between stages.** The variables you list after `WITH` are the *only* ones visible downstream. Useful for "find the top-N hubs, then traverse from just those":

   ```
   MATCH (a:aws_account)-[:CONTAINS]->(r)
   WITH a, COUNT(r) AS resource_count
   ORDER BY resource_count DESC
   LIMIT 5
   MATCH (a)-[:CONTAINS]->(top_r)
   RETURN a, top_r
   ```

   Two passes, but the second pass only runs for the top 5 accounts. Without `WITH`, this requires running the full traversal then post-filtering in Python, which loses the cost benefit entirely.

Once OPTIONAL MATCH and the additional aggregates are in, the lack of WITH is the next pain point. Any query that wants to "compute, filter, then traverse again" or "compute, then sort+limit, then continue" runs into the wall.

**What pulls it in.** Effectively pulled in by bucket C and bucket D landing — every advanced dashboard query becomes WITH-shaped.

**How it touches the executor today.** This is the heaviest planner-level change in the wishlist after E1/variable-length. The executor today compiles to a single Django QuerySet. `WITH` is a query-stage boundary: each `WITH` is a checkpoint where intermediate results need to exist as rows (in memory, in a CTE, or in a temp table). The executor moves from "compile one ORM query" to "compile a pipeline of stages with intermediate materialization." This is why naming it early matters — the seam needs to be visible in the planner before too much downstream code assumes single-query compilation.

**Status flag.** `extract-ahead` 🌟 — second-highest-priority extract-ahead item, after OPTIONAL MATCH. Worth designing the planner with WITH in mind even if we ship single-stage queries only at first; the planner shape change is what hurts to retrofit.

**Validation contract size.** ~8-10 Gridkin scenarios. Corners explicitly mined from `tck/features/clauses/with/`. Variable scope across stages, scoping by alias rename, multi-WITH chains, WITH followed by OPTIONAL MATCH, aggregation followed by WITH followed by aggregation.

**Bundle in: per-`MATCH` `WHERE` attachment (revisit when building F1).** Gryphon today has a single global `WHERE`, scoped per variable by the executor (`_filter_predicate_for_bindings`); a duplicate top-level `WHERE` is rejected loudly (`req-grid-traversal-lang-shape-6`, 2026-05-22 — see [Known Issues](#known-issues)). The end-state is **per-clause `WHERE` attachment** — `WHERE` as a sub-clause of `MATCH` (and of `WITH`), Cypher's actual model — which removes the "use distinct variable names" workaround and handles variable reuse across clauses cleanly. That is the **same mechanism** `WITH` needs: *a clause node carries its own optional `where_clause`, applied to that clause's output*. Build it **as part of F1**, not separately — one coherent "every stage (`MATCH` / `WITH`) carries a `WHERE`" design, decided once with all of it in the same context. Touchpoints: grammar moves `where_clause` under `match_clause`; `MatchClause` gains a `where_clause` field; the executor applies each clause's `WHERE` directly. (Decided 2026-05-22 with George — when F1 lands, per-`MATCH` `WHERE` lands in the same change.)

**Implementation shape: one staged-bounding mechanism, widened in place — not simple-then-rebuild (2026-07-06, with George).** The "heaviest planner-level change" note above prices in the fully general case; in practice `WITH` decomposes along a *single axis of the same mechanism*, and the first rung is the load-bearing primitive you need regardless, not throwaway scaffolding. The irreducible spine is: **stage 1 produces a bounded relation; Postgres down-scopes the subsequent stage against it, in-DB.** Everything else rides that.

- **Rung 1 — node-scoping `WITH`** (carry only bound node/edge variables; nothing computed referenced downstream). Reduces to what the grid model already does: collapse stage 1 to the carried entities' `entity_id`s and scope stage 2 with `entity_id IN (…)`. Lowers to a Django `Subquery` / `__in=queryset`, so it **stays one SQL statement** — no Python round-trip, no materialization. Covers a large slice of real "narrow-then-traverse" queries. This is the mechanism the later rungs extend, not discard.
- **Rung 2 — aggregate-then-filter, no downstream traversal** (`WITH p, count(m) AS rc WHERE rc > 10 RETURN …`). This is SQL `HAVING`, and Django gives it *for free* as `.annotate(rc=Count(...)).filter(rc__gt=10)` → **one queryset**, native `GROUP BY … HAVING`. It doesn't even ride the stage-boundary machinery; it can ship independently. (Subsumes bucket C3.)
- **Rung 3 — carry a computed value *through* into a further traversal** (compute `rc`, then `MATCH` onward, and `rc` must survive to the final projection). The genuinely-hard residue: the intermediate must be a materialized **multi-column relation** — a CTE / `JOIN` against the stage-1 rowset — because non-key columns are read back, correlated per row. Here `IN (subquery)` upgrades to `JOIN a CTE`. Deferred until a query demands it.

The shape upgrades along one axis — `IN (subquery)` → `annotate/filter` → `JOIN`/CTE — but it is the **same relational substrate the whole way**, and the stage-1 bounded relation built at rung 1 is what all three read from. Critically, this is the substrate the commandments *mandate*: a Python-side pipeline engine that materializes rows and processes them stage-by-stage is forbidden (`GRY-ARCH-1` compile over the trusted substrate, `GRY-ARCH-5` minimize Python glue, `GRY-F-3` no out-of-plan traversal). So rung 1 is not the disposable easy case — it is the doctrinally-correct seam the harder rungs must stay inside. **Sequencing:** ship rung 1 (+ per-clause `WHERE`, above) first; rung 2 is a cheap parallel add via `annotate/filter`; rung 3 lands when value-carry-through demand appears. `COLLECT` (bucket C2) is rung-2/3 territory and, per `doc-gryphon-feature-demand.md` §3.1, outranks the numeric aggregates in real corpora — sequence it accordingly.

**Recombine, don't invent — the pieces already exist in the executor (source-checked 2026-07-07, GRY-PROC-2).** `WITH` is substantially a *recombination* of two structures the executor already has, not net-new machinery. Verified against `tap_grid/gryphon/executor.py`:

- **The variable-binding map** — `_build_var_bindings(pattern)` returns `bindings`, mapping each pattern variable (`(a)`, `[e]`) to its bound entity set; predicates are scoped through it via `_filter_predicate_for_bindings`. **This is rung 1's down-select substrate**: to carry a node variable forward, take its bound entity_ids and scope the next stage (`entity_id IN (…)` / `Subquery`). Carrying a *node* across a `WITH` reuses this, not `AS`.
- **Aggregate-`AS` → a Django annotation** — `AS` is supported today in **row-projection `RETURN` only** (grammar `return_item`: `aggregate_call AS NAME`, alias mandatory; `field_path AS NAME`, optional), lowered in `_compute_rows` / `_execute_advanced`. Aggregate-`AS` lowers to `.annotate(<alias>=Count/Sum/…)` — a named computed value carried on the queryset. **This is rungs 2–3's value-carry mechanism.** (Field-`AS` like `a.data.x AS x` is only an output-column *rename* — cosmetic, not storage; don't mistake it for a carried binding.)

**The one load-bearing constraint `WITH` must break:** both mechanisms today run only in the **terminal, single-clause** position — the executor explicitly enforces *"Row projection with field paths or aggregates requires exactly one clause"* (`executor.py:2256`). `WITH` is exactly the clause that relocates the aggregation/aliasing engine to a **mid-query stage boundary** and threads *both* structures forward: the down-selected bindings (→ next stage's node scope) and the aggregate annotations (→ next stage's carried columns). Rungs 1–2 are that relocation over existing pieces; **the only genuinely-new machinery is rung 3** — making an `AS`-annotated computed value *survive across the boundary into a subsequent traversal* (a CTE / `JOIN` against the stage-1 relation), since a terminal annotation does not auto-carry through a new join. Net: don't budget `WITH` as new storage machinery — budget it as (a) lifting the single-clause-terminal constraint, (b) threading `bindings` + annotations across one stage seam, and (c) rung-3 materialization when a carried value must outlive a further `MATCH`.

#### F2. Explicit `UNION` / `UNION ALL`

**What.** `MATCH (a) WHERE ... RETURN a UNION MATCH (b) WHERE ... RETURN b`. Combine results of two queries.

**Why we'd want it.** Today, multiple `MATCH` clauses in the same query produce an implicit UNION at the result-envelope level (with entity_id deduplication). That's useful as far as it goes, but it conflates two patterns: "match these things and also those things" (truly union) and "match this complex pattern that has alternative shapes" (the implicit-union surface). Explicit UNION lets the latter be expressed unambiguously and lets UNION ALL (no dedup) be expressed at all.

**What pulls it in.** Compound dashboard queries with structurally different sub-queries.

**How it touches the executor today.** Compose two existing-shape queries; union the results. The dedup vs. ALL choice is a known SQL pattern.

**Status flag.** `wait-for-signal`. The implicit-union via multiple MATCH clauses is sufficient for current demand. Promote when an actual case requires explicit UNION semantics.

**Validation contract size.** ~3-4 Gridkin scenarios.

#### F3. `UNWIND`

**What.** `UNWIND $entity_ids AS id MATCH (n) WHERE n.entity_id = id RETURN n`. Iterate over a parameter list.

**Why we'd want it.** Lets parameters carry lists in a structured way. Today a parameter is a scalar; passing a list requires writing the query as `WHERE n.entity_id IN $ids`. UNWIND is more general — it can drive subsequent MATCH bindings as if the loop were unrolled.

**What pulls it in.** Batch query patterns where the application has a list of entities and wants to run a structured per-entity query in one call. Possibly tap_ai or batch tooling.

**How it touches the executor today.** Compiles to UNION over the unrolled list or to a join against a literal-rows VALUES expression.

**Status flag.** `wait-for-signal`. The current `IN`-list shape (once B1 lands) covers most demand; UNWIND is for when IN-list is insufficient.

**Validation contract size.** ~3 Gridkin scenarios when promoted.

### Bucket G — Edge-Side Parity

Today's Gryphon supports inline edge property filters (`-[e {cost: 5}]->`) but edge properties cannot appear in `WHERE` clauses or `RETURN` projections. This is an asymmetry between node and edge handling — for nodes, properties are first-class everywhere; for edges, they're first-class only in the inline pattern. The pull comes from edges that carry meaningful state (cost, type, weight, timestamp) that dashboards want to filter and project on.

#### G1. Edge properties in `WHERE`

**What.** `MATCH (a)-[e:DEPENDS_ON]->(b) WHERE e.criticality = 'high' RETURN a, b`. Reference an edge variable's properties in WHERE predicates the same way as node properties.

**Why we'd want it.** Inline filtering on edges works (`(a)-[e:DEPENDS_ON {criticality: 'high'}]->(b)`) but is awkward for more complex predicates (ranges, NULL checks, combinators). WHERE is where complex predicates live for nodes — edges should be symmetric.

**What pulls it in.** The first edge type that carries meaningful property state beyond the few used today. AWS edges (`DEPENDS_ON`, `PROTECTS`, `ROUTES_TRAFFIC`) plausibly grow properties; finding-to-evidence edges might carry confidence or timestamps.

**How it touches the executor today.** Existing predicate-resolution path for nodes — the field-path resolver needs to dispatch to edge variables, which means tracking edge-variable bindings (today the executor binds edges but doesn't resolve edge fields in WHERE).

**Status flag.** `extract-ahead`, low priority within the bucket. The mechanism is small but it's symmetry, not headline value.

**Validation contract size.** ~3 Gridkin scenarios. Pair with G2.

#### G2. Edge properties in `RETURN`

**What.** `MATCH (a)-[e:DEPENDS_ON]->(b) RETURN a, e.criticality, b`. Project edge properties as scalar output columns.

**Why we'd want it.** Symmetric to G1. Today edges are returned as full envelope objects only; you cannot project a single property of an edge into a row column. A table panel that wants "from, edge-type, criticality, to" as columns can't get there from here.

**What pulls it in.** Edge-centric table panels — "show me the dependencies and their criticality."

**How it touches the executor today.** Same field-path-resolution work as G1, plus extending the projection surface to handle edge field paths.

**Status flag.** `extract-ahead`, paired with G1.

**Validation contract size.** Subsumed under G1's scenarios — same fixtures, similar corners.

### Bucket H — Future Seams

Items in this bucket are named to keep the language's vocabulary internally consistent and to prevent us from reinventing them by accident later. None are built in v0; each is held until a demand signal arrives.

#### H1. `CASE WHEN ... THEN ... END` / `COALESCE(a, b)`

Conditional expressions for derived columns. Useful for synthesizing classification fields in RETURN projections ("CASE WHEN findings > 10 THEN 'critical' WHEN findings > 5 THEN 'high' ELSE 'normal' END"). Status: `future-seam`. Promotable once a dashboard demand wants in-query classification.

#### H2. String / numeric / list functions

Cypher has ~150 built-in functions. We don't and don't aim to. When demand surfaces for a specific function (`UPPER`, `SUBSTRING`, `SIZE`, `ROUND`), it lands as a one-off extension. Building a function library ahead of demand is a textbook over-engineering trap. Status: `future-seam`, with the explicit posture of "one function at a time, by demand signal."

#### H3. `gryphon explain` developer surface

**What.** A CLI / Django management command (and possibly an API endpoint) that takes a Gryphon query and returns the ORM-compiled SQL the executor would emit. No execution.

**Why we'd want it.** Already named in the validation contract below as the eyeball-friendly correctness check. Lifted here separately because it's a *feature* of Gryphon's developer ergonomics, not just a test artifact. A developer building a panel can paste a Gryphon query, see the SQL it would emit against the canonical playground graph, and judge whether the plan looks reasonable before writing a test.

Status: `extract-ahead`, partially landed. The shared capture infrastructure now exists — `tap_grid/gryphon/capture.py` (`capture_sql`, `explain_gryphon_raw`, `req-grid-traversal-exec-sql-capture`), which already backs the Gridkin SQL-snapshot. What remains for H3 is the developer-facing CLI / management command. One correction to *What* above: the "No execution" goal is not literally reachable — a multi-stage query builds each stage from the prior stage's results, so the capture runs *during* execution; against the small playground graph this is immaterial.

#### H4. Default values for `$params`

**What.** Parameters with a fallback default if not supplied at execute time.

**Why.** Quality-of-life. Common parameters (`$dimension`, `$layer`) often have a sensible default. Today every required parameter must be supplied or the query fails to load.

Status: `future-seam`. Low priority; current behavior is acceptable.

#### H5. Result-layer hint in the query

**What.** Express "give me the lite envelope" / "extended envelope" inside the Gryphon query, rather than as a parameter to the API surface.

**Why.** Cleaner caller surface; the query expresses its own envelope intent. Today the layer is a parameter to `execute_gryphon(..., layer="full")`.

Status: `future-seam`. Holds until envelope spec moves to Implemented and the layer mechanic stabilizes.

#### H6. Explicit cross-dimension queries

**What.** Syntax for "search across dimensions" rather than today's implicit dimension scoping.

**Why.** Today, dimension is implicit (queries operate within the caller's dimension context). Explicit cross-dimension queries would let dashboards aggregate across dimension partitions — useful for multi-tenant-aware admin views.

Status: `future-seam`. Big design question wrapped in a small syntax — defer until the dimension model itself stabilizes.

#### H7. `NOT EXISTS` correctness audit

**What.** Targeted audit of the existing NOT EXISTS executor path. The path carries an explicit comment about "fix for multi-hop COUNT inflation" with no corresponding test that verifies inflation does not happen. The audit would author Gridkin scenarios that explicitly exercise inflation-prone shapes (multi-hop outer, multi-hop inner, shared variable correlations across hop counts) and pin down behavior.

**Why.** This is the one place in Gryphon's current implementation where the executor author explicitly noticed a potential bug and patched it without a test. That's higher risk than untested-but-not-flagged behavior.

Status: `wait-for-signal`, with the signal being any movement that touches NOT EXISTS executor code. When that happens, the audit goes first.

## Validation Contract for Gryphon Work

Every Gryphon feature that lands ships under the following contract. The contract exists because the audit findings above documented gaps that, left unaddressed, will compound as the executor surface grows. The contract is calibrated to TAP's solo dog-food window (per `project_solo_dogfood_window`) — it is not the validation surface a mature query-engine team would invest in (no SQLancer, no sqlsmith, no differential testing against another engine), but it is the bar below which a Gryphon feature should not be considered shippable.

### 1. Gridkin scenarios are authored alongside the feature

Every new Gryphon feature ships with Gridkin scenarios in `plugins/gryphon_playground/scenarios/`. The scenarios are not a follow-up commit; they are part of the same change that lands the executor work. The format and runner are specified in [spec-gridkin-v0.md](../../plugins/gryphon_playground/specs/spec-gridkin-v0.md).

The scenarios use TAP's playground vocabulary (`pg_*` node types, `PG_*` edge types) — never real domain models. This keeps the test surface decoupled from real-world graph evolution.

### 2. Two-tier fixtures

Scenarios load from Tier 1 fixtures — small, shape-targeted GRIFT files that each seed one topology corner (cycles, self-loops, multi-edges, sparse/dense, soft-deletes, polymorphic typing, nested compounds, optional relations, dimension partitions, JSON-rich payloads). The list is opinionated and growable: when a new feature reveals a topology corner that no Tier 1 fixture covers, the same change adds the fixture.

Tier 2 — a single canonical playground fixture combining representative samples from every shape — is the demo / tutorial / `gryphon explain` graph. It is *not* used by scenario assertions; that separation lets the playground evolve for clarity without breaking tests.

### 3. Oracle assertion discipline

Expected envelopes and expected SQL snapshots are *oracles*, not derivations. The author writes (or independently computes via raw ORM, or hand-enumerates) the expected result *before* observing the implementation's output for new scenarios. When implementation and expected disagree, the implementation is not assumed correct; both are reviewed.

The canonical anti-pattern (do not do this): run the implementation, capture its output, commit the output as the expected. That technique catches regressions but cannot catch systematic bugs the implementation already has — a consistent COUNT inflation by a factor of 2 produces consistent expecteds that all pass on rerun.

The discipline is enforced workflow-side (we do it because we know why) more than runtime-side (no automated lint catches violations).

### 4. Explain SQL snapshot per scenario

Each Gridkin scenario commits the exact ORM-compiled SQL the Gryphon executor produces for its query, whitespace-normalized, in a side file alongside the expected envelope. The runner asserts the SQL match as a *distinct failure mode* from envelope mismatch.

The value of this is twofold:

- **Eyeball-friendly correctness.** A developer (or the user) can read the committed SQL and judge whether it makes sense for the query, without reading executor source. This directly addresses the "I'm not reading the executor code, but I need to validate it" tension that motivates this whole contract.
- **Query-plan regression detection.** Refactors that change the executor's compilation strategy (different JOIN order, reverse-FK vs. explicit ID list, etc.) show up as SQL diffs even when the response envelope is byte-identical. Sometimes that's intended (performance work); sometimes it's a latent bug (different JOIN shape that will cause future inflation under different graph shapes).

### 5. Requirement traceability via `covers`

Every Gridkin scenario carries a `covers` array listing the spec RIDs and ACIDs it exercises. The Gridkin runner emits a derived coverage matrix on demand, mapping RID → covering scenarios. This produces the requirement-traceability matrix the audit identified as missing today.

`covers` is **binding for new scenarios** — scenario files that omit it fail to load. It is **not retroactively required** for existing Gryphon tests (in `tap_grid/tests/test_gryphon.py`); the traceability investment starts at the Gridkin boundary going forward.

### 6. Snapshot regeneration is opt-in and reviewed

When implementation changes legitimately invalidate expecteds, the runner supports a `--update-snapshots` flag (or equivalent) that regenerates expected files. The flag is **never invoked automatically**: no CI step regenerates snapshots; no pre-commit hook regenerates snapshots. A human runs it intentionally, reviews the `git diff` line-by-line, and commits expected changes in the same change as the implementation change.

The runner prints an oracle-discipline reminder when regenerating, because automated regeneration without review is the exact anti-pattern the discipline exists to prevent.

### 7. TCK as scenario inspiration (never as scenario source)

When authoring Gridkin scenarios for a new feature, the workflow includes a pass over the openCypher TCK's corresponding feature folder for *corner-case intent extraction*. The TCK is a 10-year accumulation of "things that historically broke real graph engines" — that knowledge is what we want, not the queries themselves.

The workflow:

1. Identify the TCK feature folder for the feature being implemented (e.g. `tck/features/clauses/match/` — which is where OPTIONAL MATCH lives too, in `Match7`). **Verify the folder against a real TCK checkout** — folder names are easy to mis-remember: there is no `clauses/optional-match`, no `clauses/orderBy`/`clauses/limit` (they are `clauses/return-orderby`/`clauses/return-skip-limit`), and no `expressions/regex` (the `=~` operator is untested — its `expressions/string` stubs are empty).
2. Read each scenario for its *intent* — what corner case does it pin down? What historical confusion does it guard against?
3. Notes-list the corner-case intents that apply to Gryphon's semantics. Skip Cypher-specific quirks (three-valued null logic, type coercion edge cases) — those are not Gryphon's contract.
4. Author Gridkin scenarios in TAP vocabulary covering each retained intent. Queries are written in Gryphon syntax against `pg_*` playground types; fixtures are hand-authored; expecteds are hand-authored per the oracle discipline.
5. Set the scenario's `inspired_by` field (now schema-**required**) to the TCK feature folder path — an attribution breadcrumb — or, where no TCK folder applies, the explicit empty-pass marker. Record per-folder *coverage* (covered/gaps/excluded) in the coverage ledger `scenarios/gryphon_playground.tck-coverage.json` (the Gridkin TCK-coverage requirement), so which corner-case taxonomies have been mined — and what is still owed — is auditable, not just asserted.

Hard constraints (per `feedback_borrow_from_oss_prior_art`: inspire, never copy):

- **No TCK query text appears in any Gridkin scenario.** Even verbatim-equivalent Cypher is rewritten in TAP vocabulary. Apache 2.0 licensing permits port; project rule forbids it; the breadcrumb is honesty, not legal cover.
- **No TCK graph data is reused.** TCK graphs are property-bag Cypher data; playground fixtures use playground BaseModel-backed entity types.
- **No TCK expected results are reused.** TCK expecteds reflect Cypher semantics; Gridkin asserts against Gryphon semantics.

### 8. What's explicitly *not* in the validation contract

The contract is calibrated to solo dog-food. Things deliberately omitted (named so we don't reinvent them):

- **Performance / scale testing.** Deferred until a real perf issue or a customer-hosted inflection.
- **Property-based / fuzz testing** (SQLancer-style TLP/NoREC, sqlsmith-style query generation). Powerful but premature.
- **Full HTTP-layer E2E suite.** Deferred to minimal smoke testing per `project_solo_dogfood_window`.
- **CI integration of the Gridkin runner.** Wiring into the multi-session promote-gate happens after the runner exists and CI is set up — not part of v0.
- **Retroactive migration of `tap_grid/tests/test_gryphon.py`.** Existing tests stay where they are; Gridkin complements rather than replaces them.

## Future Seams Appendix

Items named here are deliberate non-goals for v0 but tagged for vocabulary consistency, so we don't reinvent them by accident when demand finally arrives. Each item includes the demand signal that would promote it.

### Public conformance kit (Gridkin as satellite contract)

When the satellite system arrives (per `project_satellite_system_vision` — sandboxed plugins/agents/collectors as "satellites" calling back via a versioned wire protocol), satellite query authors will need a way to verify their queries against the grid. Gridkin's structure (committed graph + query + expected envelope + expected SQL, in a stable file format) is exactly that contract. Promotion path: when the first satellite needs to author Gryphon queries against a remote grid, the existing Gridkin format becomes the public conformance surface with minimal change. The scenario format being JSON (not Cucumber/Gherkin) is deliberate: it survives the eventual transition to a public contract more cleanly than a BDD-DSL would.

### Full TCK adoption

If Gryphon's surface ever grows to where ~70%+ of the openCypher TCK translates to Gryphon, *and* there's external demand for a Cypher-subset compatibility claim, mechanical TCK porting becomes worth considering. Promotion path: a customer (post first paid assessment) asks "does your query language implement Cypher?" and the answer needs to be precise. Until then: TCK-as-inspiration only.

### Property-based / fuzz testing

SQLancer-style invariants (Q1 UNION Q2 ≡ Q2 UNION Q1; aggregation invariants under permutation) and sqlsmith-style query generation are powerful in mature query-engine teams. Promotion path: Gryphon's surface stabilizes enough that defending it against adversarial inputs becomes valuable, or a real bug shipped to a customer is traceable to a class of input that property-based testing would have surfaced.

### HTTP-layer E2E suite

Per the audit, the `tap_api/routers/gryphon.py` endpoint has no end-to-end coverage today. Promotion path: a bug surfaces in envelope marshaling, layer parameter propagation, or error-to-HTTP-status mapping that the Gridkin scenarios (which assert at the executor level) don't catch. Until then, minimal smoke per solo dog-food window.

### NOT EXISTS inflation audit

Carried over from the validation findings: the executor's NOT EXISTS path carries an explicit "fix for multi-hop COUNT inflation" comment with no corresponding test. This is the single most concerning legacy correctness concern. Promotion path: any change that touches NOT EXISTS executor code triggers the audit first — author Gridkin scenarios explicitly designed to exercise inflation-prone NOT EXISTS shapes, then pin down behavior, then proceed with the original change.

### Variable-length paths (E1) and path variables (E2)

The grammar parses; the executor rejects. The half-done grammar is the foothold. Promotion path: the first dashboard demand for blast-radius / reachability queries — most likely the Sam-demo zoom interaction or the "what depends on this?" panel in a paid assessment.

### Performance & observability

Performance is not a current concern — nothing in the architecture is structurally slow, and the choices that matter (single PostgreSQL, read-only, ORM-compiled rather than custom executor, batched envelope serialization) are all on the right side of the speed/simplicity trade. The cliffs are the predictable ones any graph-on-relational system hits: edge-table hotspot, deep-traversal plan quality, recursive CTE behavior under variable-length paths, result-set hydration at scale.

When speed becomes a real concern, the following five investments are listed in the order they should land. They are grouped here as a single future-seam unit because they are interdependent and should not be pursued piecemeal.

#### P1. Executor-level timing instrumentation (cheap-now, valuable-later)

Add timing logs at the executor entry point capturing query string, params, compile-time, execute-time, and serialize-time. Five lines of code. This is the only one of the five with a "cheap-now" character — worth doing well before speed becomes a question, because the day "is this slow?" gets asked, the answer arrives the next day instead of after a week of instrumentation work. Promotion path: the next executor-touching change is a natural place to add it; no demand signal required.

#### P2. `gryphon explain` integrated with `EXPLAIN ANALYZE`

The `gryphon explain` developer surface (named in bucket H3) emits the ORM-compiled SQL. Extending it to optionally run that SQL through PostgreSQL's `EXPLAIN ANALYZE` against a test grid surfaces PG's actual query plan and timing — the single highest-leverage debugging tool for query-engine work. Shares infrastructure with the Gridkin SQL-snapshot capture, so the marginal cost when explain itself lands is small.

#### P3. Gridkin "perf scenario" subset

A handful of Gridkin scenarios that run against a larger fixture (~10k entities) with timing assertions. Not for CI gating — for monitoring trends over time. When refactors regress performance, the perf subset surfaces it before users notice. Shares the Gridkin runner; the only new piece is a larger fixture and a timing assertion mode.

#### P4. Advanced executor profiling

The advanced executor path (`tap_grid/gryphon/executor.py:1224-1413` at time of writing — multi-hop chains, NOT EXISTS, COUNT aggregation) is the heaviest code, the least-tested, and the most likely to have quadratic-ish behavior hiding. When perf work begins, this is where it starts. The NOT EXISTS inflation audit (above) is the correctness-flavored sibling of this profiling work — they share fixtures and likely share fixes.

#### P5. Index work driven by observed data

Composite indexes on the edge table (`(edge_type, from_entity_id)`, `(edge_type, to_entity_id)`); GIN indexes on dimensions and JSONB fields where predicate access concentrates; partial indexes on hot entity types. Index work is the hardest to predict in advance and the easiest to apply in response to `EXPLAIN ANALYZE` output. Hence its position at the end of this list — driven by data from P1-P4, not by speculation.

**The honest summary the list serves**: don't optimize Gryphon on speculation. The Gridkin scenarios will tell you which shapes are slow as they accumulate, and PG's `EXPLAIN ANALYZE` will tell you why. P1 buys the visibility cheaply; everything else follows from what P1 surfaces.

## Cross-Reference Index

Every spec, doc, and plan this wishlist references, with a one-line description of what's in each — so a future agent loading this doc can navigate without re-discovering the geography.

### Specs

- [`tap_grid/specs/spec-grid-traversal-language.md`](../../tap_grid/specs/spec-grid-traversal-language.md) — The Gryphon language: MATCH/WHERE/RETURN clause shape, predicate combinators, parameters, return semantics. The v1 surface is Implemented; JSONPath and envelope-aware field paths are Proposed / In Development.
- [`tap_grid/specs/spec-grid-traversal-execution.md`](../../tap_grid/specs/spec-grid-traversal-execution.md) — The Gryphon executor: pattern dispatch (type scan, hub-and-spoke, edge-type scan), ORM composition, supported and unsupported patterns. Implemented.
- [`tap_grid/specs/spec-grid-gryphon-multihop-aggregation.md`](../../tap_grid/specs/spec-grid-gryphon-multihop-aggregation.md) — Multi-hop chains, NOT EXISTS anti-joins, COUNT with implicit GROUP BY. Implemented. The "fix for multi-hop COUNT inflation" comment in executor code is the audit-flagged concern.
- [`tap_grid/specs/spec-grift-envelope.md`](../../tap_grid/specs/spec-grift-envelope.md) — The three-lane envelope shape (spine surface + data lane + display lane). Proposed; being implemented on a parallel session. Gridkin scenario expecteds will regenerate when this lands.
- [`tap_grid/specs/spec-grift-subgraph.md`](../../tap_grid/specs/spec-grift-subgraph.md) — Canonical subgraph response shape (`{nodes, edges}` with lite / full / extended layers). Implemented; partially superseded by spec-grift-envelope when that moves to Implemented.
- [`plugins/gryphon_playground/specs/spec-gryphon-playground-v0.md`](../../plugins/gryphon_playground/specs/spec-gryphon-playground-v0.md) — The Gryphon Playground plugin: scope, the `pg_*` / `PG_*` playground vocabulary, and the two-tier fixture structure. Top-level plugin spec; delegates the file format to the Gridkin spec below. Proposed.
- [`plugins/gryphon_playground/specs/spec-gridkin-v0.md`](../../plugins/gryphon_playground/specs/spec-gridkin-v0.md) — The Gridkin scenario format, runner contract, oracle discipline, snapshot regeneration discipline, explain-SQL snapshot, requirement traceability, TCK-as-inspiration workflow, and JSON Schema requirement. Proposed; this doc is its operational companion.

### Plans / Roadmap

- [`plan/road-products.md`](../../plan/road-products.md) — The products roadmap: the demand/intent layer, carrying each step's Objective, Done-Test and Non-Goals. Active step is `step-products-git-serious-self`. No dates live here (`req-roadmap-dates-in-tracker`) — a step carries a `Tracking:` pointer and the milestone behind it owns the date. The Doctrine section is the standing strategic filter against which wishlist promotions get evaluated.
- [`specs/spec-roadmap.md`](../../specs/spec-roadmap.md) — Roadmap conventions (step IDs, status vocabulary, and the tracker pointer that replaced the in-doc timeline table).

### Memory entries that govern this work

(Auto-memory under `/Users/george/.claude/projects/-Users-george-tap-sessions-main/memory/`.)

- `feedback_gryphon_over_orm` — Graph reads go through Gryphon; raw ORM is break-glass. The urge to reach for ORM is itself a demand signal that Gryphon needs to grow.
- `feedback_borrow_from_oss_prior_art` — Inspire from OSS; never copy. The TCK-as-inspiration workflow above is the operationalization of this rule for the query-engine domain.
- `feedback_future_seam_discipline` — Clever-but-premature ideas: name as future seam + "wait for demand signal." The status flags throughout this doc operationalize this discipline.
- `feedback_explicit_over_brevity_llm_era` — LLMs author the code; the writer doesn't care about brevity; the reader (an LLM) benefits from explicit rationale. This doc's verbosity is policy, not accident.
- `feedback_json_formats_need_schema` — Every new structured-data format needs a JSON Schema authored same-change and validated on load. Drives the Gridkin JSON-schema requirement in the Gridkin spec (gryphon_playground plugin repo).
- `project_solo_dogfood_window` — Through ~2026-07-17 solo, dog-fooding on laptop; testing = minimal smoke + pre-push gate only. Calibrates the validation contract's scope.
- `project_satellite_system_vision` — Long-term: sandboxed plugins/agents/collectors as "satellites." Drives the Gridkin-as-future-public-contract framing.
- `feedback_spec_before_mirroring_rules` — Design architectural principles in the canonical spec first; mirror to memory only once settled. Why this doc references existing specs as authoritative rather than restating their rules.
- `project_spec_before_plugin_init_workflow_gap` — Open question (2026-05-20): the create-plugin skill assumes init → spec; the Gridkin work hit a case for spec → init. User thinking overnight.

### Existing Gryphon test code

- `tap_grid/tests/test_gryphon.py` — ~1,350 lines, ~60 tests across nine test classes. Comprehensive at the parser level; integration-shaped at the executor level; oracle-light. Audit findings about derived-fact-vs-oracle assertions, missing topology corners, missing HTTP-layer coverage, and the NOT EXISTS-inflation-comment-without-test all originate from inspection of this file.
- `tap_grid/grift/subgraph.py` — Envelope serializers (lite / full / extended). Recently modified for the three-lane envelope work.
- `tap_grid/gryphon/executor.py` — ~1,440 lines, five major dispatch branches. The advanced executor path (lines 1224-1413) is the heaviest unit of code and the most fragile under refactor; Gridkin scenarios will give it explicit oracle coverage when wishlist items in buckets C, D, F land.

### Related dev docs (style reference)

- [`docs/misc/doc-dev-multisession-onboarding.md`](doc-dev-multisession-onboarding.md) — Onboarding a new multi-session dev environment. Style/frontmatter reference.