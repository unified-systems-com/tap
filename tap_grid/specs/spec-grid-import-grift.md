# GRIFT Import Specification

## Philosophy

GRIFT defines the interchange document. The GRIFT importer specification defines how TAP consumes that document safely, consistently, and idempotently.

This separation is deliberate. The file format should stay stable and portable, while importer behavior can evolve around preflight checks, execution modes, provenance recording, and plugin-loading workflows without muddying the document contract itself.

## Goals

|    |              |                                                                 |
| :---: | ---       | ---                                                             |
| 1. | Safe          | Validate the full file before mutation begins                   |
| 2. | Idempotent    | Skip already-imported batches by batch identity                 |
| 3. | Deterministic | Use one reference time and one preflight result per file        |
| 4. | Configurable  | Support strict and permissive dangling-edge handling            |
| 5. | Local         | Preserve GRIFT identity while recording import-side provenance  |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-grid-import-grift-scope | [Importer Scope](#importer-scope) | Implemented | GRIFT importer responsibilities |
| req-grid-import-grift-preflight | [File Preflight](#file-preflight) | Implemented | Parse, schema validation, duplicate detection, reference analysis |
| req-grid-import-grift-time | [Reference Time](#reference-time) | Implemented | Single datetime comparison point per file |
| req-grid-import-grift-identity | [Identity And Matching](#identity-and-matching) | Implemented | Entity and batch identity rules |
| req-grid-import-grift-batch | [Batch Execution](#batch-execution) | Implemented | Per-batch transactional import behavior |
| req-grid-import-grift-removals | [Imperative Removal Execution](#imperative-removal-execution) | Implemented | Batch-level `deletes` and `purges` sections execute explicit removals after upserts and before hotlink consistency checks |
| req-grid-import-grift-retired | [Retired Entity Import](#retired-entity-import) | Implemented | A node or edge object carrying a `retirement` block is written, then retired in the same batch; the carried block is kept as data beside the import's own record |
| req-grid-import-grift-removal-preflight | [Removal Preflight](#removal-preflight) | Verified | Validate removal shape, duplicate targets, type sanity, and DEBUG gate; existence and tombstone-state checks happen inside the batch transaction |
| req-grid-import-grift-occ | [Optimistic Concurrency Enforcement](#optimistic-concurrency-enforcement) | Approved for Development | Enforce `entity_expected_version` declarations atomically inside the batch transaction; conflict aborts the batch loudly |
| req-grid-import-grift-skipped-batch-removals | [Skipped Batch Removal Warning](#skipped-batch-removal-warning) | Approved for Development | A re-imported document whose batch is skipped by `req-grid-import-grift-identity` AND contains removal sections emits a loud warning |
| req-grid-import-grift-force-reimport | [Force Re-Import](#force-re-import) | Implemented | Explicit bypass of the skip-if-exists batch guard, DEBUG-gated |
| req-grid-import-grift-batch-scoped-sweep | [Batch-Scoped Sweep](#batch-scoped-sweep) | Implemented | Tombstone orphaned entities created by a force-reimported batch; optional strict mode aborts on any guardrail miss |
| req-grid-import-grift-sweep-purge | [Sweep Purge](#sweep-purge) | Implemented | Hard-delete escalation of batch-scoped sweep, DEBUG-gated |
| req-grid-import-grift-dangling | [Dangling Edge Modes](#dangling-edge-modes) | Implemented | Strict and permissive handling |
| req-grid-import-grift-provenance | [Import-Side Provenance](#import-side-provenance) | Implemented | Local actor/history behavior |
| req-grid-import-grift-edge-endpoints | [Edge Endpoints By Natural Key](#edge-endpoints-by-natural-key) | Implemented | An edge endpoint may name a node by type and natural key, resolved against the batch then the live grid; an unresolved endpoint is skipped and recorded as a `skip` event |
| req-grid-import-grift-edge-removal | [Edge Removal By Identity](#edge-removal-by-identity) | Implemented | A `deletes` target may name an edge by identity and ends whichever live relationship matches at execution time; purges stay id-addressed |
| req-grid-import-grift-setresolve | [Set-Based Resolution](#set-based-resolution) | Implemented | A batch's ref nodes, ref edges, key endpoints and existing targets are resolved with one query per entity type, under one authorization per capability, with the same ids, failures and records as the per-object lookups |
| req-grid-import-grift-run-stamp | [The Run's Dimension Stamp](#the-runs-dimension-stamp) | In Development | Inside a run's write scope the importer merges the run's dimension stamp into every envelope a document writes, and reports a replaced value or a dropped key that stayed as a warning; no document member sets it |
| req-grid-import-grift-results | [Import Results](#import-results) | Implemented | Structured reporting expectations |
| req-grid-import-grift-ordering | [Deterministic Ordering And Last-Write-Wins](#deterministic-ordering-and-last-write-wins) | Implemented | Three-level ordering contract; last-write-wins per entity; lint surface |
| req-grid-import-grift-required-capabilities | [Capabilities A Document Requires](#capabilities-a-document-requires) | Implemented | One read-only function names the capabilities importing a given document will ask for, and agrees with what the importer authorizes |
| req-grid-import-grift-preflight-only | [Preflight Without Import](#preflight-without-import) | Implemented | A public entry runs the full-file preflight and returns its issues, and writes nothing |
| req-grid-import-grift-permission-denied | [A Refused Permission Has Its Own Code](#a-refused-permission-has-its-own-code) | Implemented | A capability refused inside a batch is reported as `permission_denied` naming the capability; the batch still rolls back |
| req-grid-import-grift-agent-tools | [Agent Tools](#agent-tools) | Implemented | `grid.grift.submit` and `grid.grift.validate`, declared by `tap_grid` and registered with `tap_ai`, wrap the importer as the caller |
| req-grid-import-grift-ordering-strict | [Strict-No-Overwrite Mode](#strict-no-overwrite-mode) | Backlog | Optional fail-on-pre-existing-entity mode for production/federation use |

## Importer Scope
----
RID: `req-grid-import-grift-scope`

Status: `Implemented`

The GRIFT importer is responsible for:

- reading a GRIFT document
- validating the document against the GRIFT format contract
- validating typed payloads against the local TAP model registry and field contract
- performing file-level preflight checks before mutation
- deciding batch execution behavior
- recording local import-side provenance

The GRIFT importer is not responsible for redefining the GRIFT document structure. That remains in `spec-grift-v0.md`.

## File Preflight
----
RID: `req-grid-import-grift-preflight`

Status: `Implemented`

Before any mutation begins, the importer must complete a full-file preflight pass.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-preflight-1 | No mutation before the full pass | Implemented | The full-file preflight completes before any mutation begins. | |
| req-grid-import-grift-preflight-2 | Preflight failure imports nothing | Implemented | A file failing preflight produces no graph mutation at all. | |
| req-grid-import-grift-preflight-3 | Every decoder failure is a structured refusal | Implemented | The `str \| bytes` arm decodes through one decoder configuration (`_parse_document`) and never raises: a syntax error, undecodable bytes, an integer literal past the interpreter's digit limit and nesting past its recursion limit are one `invalid_json` issue at phase `parse`, path `$`; a repeated object key is `duplicate_json_key` (the later value would otherwise silently replace the earlier one); `NaN`, `Infinity`, `-Infinity` and a literal that overflows to infinity are `non_finite_number` (outside the JSON grammar; PostgreSQL cannot store them). Bytes decode as `json.loads` auto-detects them — UTF-8, UTF-16 or UTF-32 by the first bytes, a BOM tolerated on bytes and refused on text; no restriction to UTF-8. Nothing is written. A parsed dict never passes through the decoder, so it cannot carry these. | Issue# 630 - tap, George's rulings 1, 2 and 4 (2026-09-18). `tap_grid/tests/test_grift_boundary.py::TestParseBoundary`, `::TestRootShape`. Before: `UnicodeDecodeError`, the digit-limit `ValueError` and `RecursionError` raised out of `grift_import` (observed at 100 000 nesting levels). |
| req-grid-import-grift-preflight-4 | Document version pinned | Implemented | `metadata.grift_version` must be a format this importer reads: `"0"`, the form that states no versions, or `"1"`, which states them (`req-grift-header-versions` in `spec-grift-v0.md`). Any other string is `unsupported_grift_version` at `$.metadata.grift_version`, phase `preflight`, naming the version given and the versions read, and the file imports nothing. The result still reports the version the file declared. A future importer that speaks another version finds its refusal already in place. | Issue# 630 - tap, ruling 3. `::TestGriftVersionPinned`. Before: any non-empty string imported. |

### Preflight Steps

1. Parse the file as raw JSON — the `str | bytes` arm, one decoder, every failure a structured refusal (`req-grid-import-grift-preflight-3`).
2. Validate the top-level document and container structure against the GRIFT schemas, and pin `metadata.grift_version` to a format this importer reads (`req-grid-import-grift-preflight-4`). Before this step a document at format `"1"` is upgraded from the versions its header states to the installed ones, or refused (`req-grid-entity-model-version` rules 19 to 26 in `spec-grid-entity.md`).
3. Validate every batch, node, and edge wrapper shape. The name the writer stores is measured here, as written and not stripped. For a node whose target exists, that is the model's `get_name()` on the stored row with the record laid over it, the way the writer builds the row it writes (read-only here; nothing is saved). For a create it is `get_name()` on an unsaved instance of the payload's concrete fields. Either way the writer stores `get_name()` and not any one field, so a model that keeps a vendor name unbounded and cuts it in `get_name()` is measured at its cut value. Where the model cannot build or compute that name from the payload, the node is refused at this step, naming the model and the exception, because the length the writer would store is then unmeasured. The envelope's `name`, when one is declared, is measured raw, because a replace stores it as given. A stored name longer than its column's limit (the grid's entity name column, 255 characters) is a schema refusal at this step, naming the entity and its path, so nothing is written. One refusal is reported per node, the envelope's name first. The limit is read from the field, not hardcoded (Q466). This check covers node (entity) names only. Edge names are not refused at this step and are written as today; a refusal for an over-limit edge name is deferred to tap#743 and the housekeeping epic (tap#1681).
4. Validate typed payloads against the local TAP model registry and field contract:
   - field shapes from `FIELD_CRUD_SCHEMA`
   - required fields from `REPLACE_REQUIRED` if declared, otherwise `CREATE_REQUIRED`
   - patch-only fields excluded
5. Detect duplicate `entity_id` values across the entire file — by UUID equality, not string equality: every id is canonicalised once where it is validated (`req-grid-import-grift-identity-4`).
6. Detect duplicate batch `entity_id` values.
7. Resolve all edge endpoint references against:
   - entities present in the same file
   - entities already present **and live** in the local grid — a tombstoned endpoint is dangling (`req-grid-service-delete-tombstone-7`)
8. Validate optional batch-level removal sections (`deletes`, `purges`):
   - section policy values
   - required `edges` and `nodes` arrays
   - required `entity_id`, `entity_type`, and `reason` on every target
   - duplicate removal targets across all removal sections in the file
   - DEBUG-only permission for purge sections
   - (target existence, tombstone-state, and `entity_type` row sanity are NOT done at file-preflight — they are done inside each batch's transaction with row-level guarantees; see `req-grid-import-grift-removal-preflight` and `req-grid-import-grift-occ`)
9. Determine which batches already exist locally.
10. Produce one preflight result that drives the execution phase.

### The Caller's Step After The Upgrade

`grift_import` takes one optional argument for a caller that must act on the document between the upgrade and validation: `after_upgrade(document)`. The importer calls it once, with the whole document, after the upgrade of step 2 has brought every record and key to the installed version and before anything is validated, resolved or written. The step may fill fields on the document it is given, so the caller passes a document it owns. It returns a list of issues. An empty list lets the import continue. Any issue refuses the whole document the way a refused upgrade does: the result is not a success, its errors are the returned issues, and no batch runs. The importer adds no rule of its own here and reads no field for it.

Core's one use is the run stamp (`req-tap-cares-run-id-12` in `tap_cares/specs/spec-tap-cares-run.md`): a run's import paths fill and check `tap_run_id` there, and report a refusal as `run_stamp_refused`. `grift_preflight` and `grift_required_capabilities` take no such step.

### Preflight Rule

No batch transaction may begin until the full file has passed preflight, except for dangling-edge handling in permissive mode, where the importer may proceed with a precomputed skip list.

### Identity Sanity

- the importer must sanity-check that the resolved local model type matches the envelope `entity_type`
- if an object payload format ever redundantly carries its own entity identity fields, those values must match the enclosing entity envelope exactly

#### Envelope/Payload Name Match

This is the first concrete application of the redundant-identity rule. The GRIFT envelope's `name` is a projection of the typed model's name field (per `spec-grid-node.md` `req-grid-node-display`: `BaseModel.get_name()` is canonical, `Entity.name` is a subordinate materialized projection). When a bundle declares both `entity.name` and the typed model payload's `name`, the two must agree exactly.

Rules:

- if `entity.name` is missing or empty in the envelope, no comparison is performed; the projection is materialized from the typed model's name on import
- if both `entity.name` and the model payload's `name` are present and non-empty, they must be string-equal after surrounding whitespace is trimmed
- mismatches emit a hard-error issue with code `envelope_payload_name_mismatch` and JSON path `$.batches[i].nodes[j].entity.name`
- mismatches accrue across the whole file: every offending node produces its own issue in the preflight report; the importer does not stop at the first hit, so a bundle author can fix all of them together
- there is no auto-align fallback. The bundle author must commit to the intended value rather than have the importer guess

This rule does not apply to edges. Edge `entity.name` is structural (the importer treats it as an authoring label) and bundles do not carry a separate edge-side name to compare against.

Future fields that are doubly declared by a model payload and the spine envelope (no current examples) should follow the same pattern with sibling codes like `envelope_payload_<field>_mismatch`.

## Reference Time
----
RID: `req-grid-import-grift-time`

Status: `Implemented`

The importer must capture one reference time at file-import start.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-time-1 | One reference time per file | Implemented | A single reference time is captured at file-import start and shared by every batch operation in the run. | |

### Rules

- all GRIFT datetime comparisons use that single reference time
- the reference time applies to entity envelope timestamps and batch timestamps
- imported datetimes must be less than or equal to the reference time
- no explicit clock-skew allowance is defined in v0

This keeps file validation deterministic and avoids per-record timing drift during large imports.

## Identity And Matching
----
RID: `req-grid-import-grift-identity`

Status: `Implemented`

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-identity-1 | Batch id is the import identity | Implemented | `batch_entity.entity_id` identifies a batch; re-importing a locally-present id skips by default. | Idempotency's anchor. |
| req-grid-import-grift-identity-2 | Entity identity sanity enforced | Implemented | Cross-batch entity identity collisions are detected and rejected. | |
| req-grid-import-grift-identity-4 | One UUID has one spelling | Implemented | Id equality is UUID equality, not string equality. Every id the file carries — envelope `entity_id`, edge `from_entity_id` / `to_entity_id`, removal-target `entity_id` — is canonicalised once at its validation site (`_check_uuid`: the lowercase hyphenated form) and written back onto the preflight copy, so two spellings of one id (`ABC…`, `{abc…}`, `urn:uuid:abc…`) collide at the file-wide duplicate check (`duplicate_entity_id`) and the upsert-versus-removal check (`entity_id_in_upsert_and_removal`), resolve as the same edge endpoint, hit the same skip-if-exists row, and every record and result carries the canonical spelling. | Issue# 630 - tap. `tap_grid/tests/test_grift_boundary.py::TestOneSpellingPerId`. Before: the raw strings were compared and a two-spelling file reached execution and died on the primary key (observed). |
| req-grid-import-grift-identity-3 | Batch-local refs resolve before preflight | Implemented | A node or edge envelope carries exactly one of `entity_id` and `ref`, and an edge endpoint exactly one of `from_entity_id`/`from_ref` (likewise `to_`); the document schema holds the exclusive-or. Refs are resolved to ids in one pass, on a copy of the document, before any other preflight read, so every later stage and every record sees ids only; a ref that is blank, reused within its batch, named by an endpoint but declared by no node of that batch, or placed on a batch entity or removal target fails the file with nothing written. The `ref → id` map is reported per imported batch. Preflight assigns a provisional UUIDv7 per ref (`mint_only`); inside the batch transaction each ref node then goes through `resolve_identity` (`req-grid-entity-natural-key-9`, `-13`) and a found row's id replaces the provisional one everywhere the batch names it, so a re-sent source object is a replace of its row, never a duplicate. A ref on a type that declares no `NATURAL_KEY` fails the batch (`identity_undeclared`); two refs resolving to one row, or describing one source object on an empty grid (one identity key), fail it (`duplicate_entity_id`, Issue# 602 - tap); so does a ref resolving to a row the same batch addresses by explicit id (`duplicate_entity_id`) or names as a removal target (`entity_id_in_upsert_and_removal`, Issue# 606 - tap) — preflight's duplicate and upsert-versus-removal checks are re-applied to the resolved id. | `tap_grid/grift/refs.py`, `tap_grid/grift/importer.py::_resolve_ref_identities`; `tap_grid/tests/test_grift_refs.py`, `tap_grid/tests/test_grift_identity.py`. Issue# 593 - tap and Issue# 594 - tap, slices 1 and 2 of the gate (Issue# 571 - tap, shape A). |
| req-grid-import-grift-identity-5 | Resolution Is A Read | Implemented | Before resolving any ref node against the live grid (`resolve_identity`) the importer authorises `grid.read` in the import's scope, once per batch that has a ref node; an actor without it is refused with nothing written and no id disclosed. Resolution reports what the grid holds: a found row's id in the batch's `ref → id` map, or every candidate id on ambiguity. Importing (`grid.import_grift`) and writing (`grid.write`) are not reading, the same rule as key endpoints (`req-grid-import-grift-edge-endpoints-9`), identity-addressed removals (`req-grid-import-grift-edge-removal-8`) and edge lookups (`req-grid-edge-identity-13`). `resolve_identity` is itself gated on `grid.read` as well as `grid.write`, so no caller can skip it. | Issue# 924 - tap. `tap_grid/tests/test_grift_identity.py::TestResolutionIsARead`; a batch whose only refs are edges is not asked: `tap_grid/tests/test_grift_edge_identity.py::TestALookupIsARead`. |

### Entity Identity

- `entity_id` is universal identity and is preserved across grids
- import matching is by `entity_id` only, and `entity_id` equality is UUID equality: after preflight one id has one spelling (`req-grid-import-grift-identity-4`)
- v0 performs no semantic dedupe beyond `entity_id`
- a node or edge the sender has no id for carries a batch-local `ref` instead (exactly one of the two); refs resolve to ids before preflight and never reach a record (`req-grid-import-grift-identity-3`). Inside the batch transaction the ref is resolved through the type's declared search (`resolve_identity`): the existing live row is replaced, a tombstoned one is never matched, and an ambiguous match fails the batch. Resolving a ref is a read of the grid, so the importer authorises `grid.read` first (`req-grid-import-grift-identity-5`).

### Batch Identity

- batch identity is the `entity_id` carried in `batch_entity`
- if a local object with that ID exists but is not a batch, import must fail
- if a local batch with that ID already exists, the importer assumes that batch has already been imported and skips it
- the skip behavior may be bypassed explicitly via `req-grid-import-grift-force-reimport`; default behavior remains skip-if-exists

Future versions may add content-hash or semantic batch comparison, but v0 does not.

## Batch Execution
----
RID: `req-grid-import-grift-batch`

Status: `Implemented`

Each GRIFT batch executes as its own import unit after successful file preflight.

### Execution Rules

- batches may be executed in file order or reordered internally if behavior is equivalent
- each batch should execute in its own transaction
- within a batch, nodes must be processed before edges
- skipped batches do not run any mutation logic
- node and edge mutations must route through the TAP service layer rather than direct ORM writes
- the imported GRIFT batch `batch_entity.entity_id` becomes the `batch_id` placed into `CallerContext` for the service-layer write execution
- the GRIFT batch is therefore the live service-layer batch context for the imported node and edge writes
- a string value the database cannot store — a NUL or an unpaired surrogate, in a text column or a jsonb value — is not scanned for at preflight (ruled, Issue# 630 - tap, 2026-09-18): it fails at execution as `execution_failed` at the path of the node or edge that carried it — or `$.batches[i].batch_node` for the batch row the importer writes itself — with the operation named ahead of the driver's text; the batch rolls back, nothing is written and the batch row does not survive (`tap_grid/tests/test_grift_boundary.py::TestUnstorableStringsFailAtExecution`)
- a batch-level write failure — `write_batch` rolled its own transaction back on an exception or a deadlock and returned `BatchWriteResult.errors`, with every per-op result that preceded it still marked success — fails the batch: nothing those results describe persisted, so spine sync and the batch close do not run, the batch row does not survive, and the batch-level error is surfaced as `execution_failed` at the batch path (Issue# 605 - tap, found by Codex; `tap_grid/tests/test_grift_batch_failure.py`, both the empty-results and successful-prefix shapes)

### Spine Sync For Replaced Entities

The GRIFT envelope is authoritative for a node's `Entity.name` on every import. An edge's name is not taken from its envelope: a re-imported edge keeps its derived label, `Edge.get_name()`, and the edge name sync is backed out (tap#743, deferred to the housekeeping epic; Q463). For `Entity.dimensions` it is authoritative on every import today; Proposed, not built (Issue# 2066 - tap), its authority is set per section by `req-grid-flip-nested` rule 12, as the last paragraph below states. The importer reads format "1" only. The service-layer `replace_node` verb intentionally leaves spine fields alone so callers cannot accidentally renumber entities through the model-write path; for GRIFT imports that is the wrong default, because the bundle's envelope is the bundle's declaration of truth.

After a successful node-replace operation, the importer must compare the bundle's envelope-side `name` for that entity against the persisted Entity row and apply any difference. Today the post-pass applies the envelope's `dimensions` the same way. Proposed, not built (Issue# 2066 - tap): the post-pass applies `name` only, and the dimensions are settled in the record's own locked write, as the last paragraph below states. The implementation uses a direct `Entity.objects.filter(pk=...).update(...)` (not `save()`), so the post-pass itself never versions the entity and is cheap. The one version increment and the one history row for a spine difference belong to the node's replace in the same batch: the importer computes the difference when it builds the replace and passes it in, so a replace whose only difference is the envelope's `name` or `dimensions` is classified changed (`req-grid-history-reobservation` rule 4), and a replace with no typed and no spine difference is a re-observation that versions nothing. `updated_at` is bumped explicitly when anything changes so observers can see the spine moved.

This rule applies on any import path that performs a replace, including force re-import (`req-grid-import-grift-force-reimport`). Proposed, not built (Issue# 2066 - tap): for a format "1" document the map is not settled by this post-pass. It is settled inside the record's own locked write, where the per-key entries live: they sit on the typed row's `flip_map["spine_dimensions"]` (`req-grid-flip-nested` rule 12), which an update of the `Entity` row does not reach, so the map, the version and history row it moves, and its entries are written together in that one locked write, under the record's row lock and before the batch commits. The post-pass writes no dimension for a format "1" record: by the time it runs the spine already holds the settled map, and it updates only `name`. There is no separate update of the entity row for the map (`req-grid-flip-nested` rule 12, "Every writer stamps"). In every section the keys no writer owns (`src: default` and `tap.time`) are re-merged and never removed. Beyond that the envelope's authority follows the section the record came from:
- In `nodes` or `edges`, the envelope is authoritative only for the dimension keys its own source owns: it sets the keys it carries and removes the absent keys its source owns. Another source's keys stay.
- In `replaces`, it is authoritative for the whole map, whoever owns each key (`req-grift-full-replace` rule 6).
- In `updates`, it sets the keys it carries (`req-grift-partial-update` rule 5) and removes the keys the record names in `remove` (`req-grift-partial-update` rule 9). Under `on_other_source: yield` a carried or named key another source owns is skipped and reported, not written (`req-grift-yield` rule 9). An `updates` record is not a node-replace, so this paragraph's post-pass never runs for it: its map is written in its own locked write as above.
- A record whose batch has no source is refused before anything is written if it would set or remove an ownable key: one it carries, one it names in `remove`, or one a `replaces` map lacks that a writer owns (`req-grid-flip-nested` rule 13, ACID -20).

Proposed, not built; Issue# 2066 - tap. The post-pass does not apply to creates (the service-layer `create_node` verb already accepts the envelope's `name` and `dimensions` and writes them on the spine); in a format "1" document a create stamps an entry for each `declared` or `derived` key it sets, in the same write (`req-grid-flip-nested` rule 12, "Every writer stamps").

### Import Modes

GRIFT itself is neutral about create, replace, patch, or upsert semantics. The importer may expose one or more execution modes, but whichever mode it chooses must operate on the canonical GRIFT identities and validated full-object payloads produced by preflight.

## Imperative Removal Execution
----
RID: `req-grid-import-grift-removals`

Status: `Implemented`

A GRIFT batch may include explicit `deletes` and `purges` sections as defined by `req-grift-import-deletes` in `spec-grift-v0.md`. The importer must treat those sections as imperative batch operations, not as desired-state reconciliation.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-removals-1 | Removals execute imperatively | Implemented | `deletes`/`purges` sections execute as batch operations after successful preflight. | Imperative, not desired-state. |
| req-grid-import-grift-removals-2 | Skipped batch with removals warns | Implemented | A batch skipped for identity whose content carries removals emits a warning. | The operator sees the un-run removal. |

### Execution Order

For each batch that executes, mutation order is:

1. create or replace declared nodes
2. create or replace declared edges
2a. retire the declared edges and then the declared nodes that carry a `retirement` block (`req-grid-import-grift-retired`)
3. transaction-scoped removal-target checks (existence, type sanity, tombstone-state policy) per `req-grid-import-grift-removal-preflight`
4. tombstone `deletes.edges` (each verb call carries `entity_expected_version` when declared)
5. tombstone `deletes.nodes` (each verb call carries `entity_expected_version` when declared)
6. hard-delete `purges.edges` (each verb call carries `entity_expected_version` when declared)
7. hard-delete `purges.nodes` (each verb call carries `entity_expected_version` when declared)
8. batch-scoped sweep, when force re-importing (`req-grid-import-grift-batch-scoped-sweep`)
9. pre-commit consistency checks, including hotlink validation

Edge removals run before node removals inside each section. This makes relationship removal explicit and lets node deletes operate on the intended post-edge-removal graph.

Steps 4–7 are performed by the service-layer delete and purge verbs. Each verb performs its own atomic check-and-mutate so that optimistic-concurrency `entity_expected_version` declarations (`req-grid-import-grift-occ`) have a zero-width race window. A version-conflict or other verb-level failure on any removal aborts the batch transaction; every upsert, delete, and purge in this batch rolls back.

Delete operations must be appended to the same service-layer `write_batch()` execution as node and edge upserts, so the pre-commit consistency phase sees the final post-delete graph. Delete operations use the normal service-layer delete verbs:

- `deletes.edges[]` routes to `delete_edge_by_entity` / `delete_edge`
- `deletes.nodes[]` routes to `delete_node`

Purge operations route through DEBUG-only service-layer purge primitives:

- `purges.edges[]` routes to `purge_edge`
- `purges.nodes[]` routes to `purge_node`

If purge operations cannot share the same `write_batch()` machinery as tombstone deletes, the importer must still execute them inside the same per-batch database transaction and before the batch-scoped sweep and pre-commit consistency phase. A failure in any purge operation rolls back the full batch, including earlier upserts and tombstone deletes.

### Provenance And Reason Capture

Every removal target's `reason` must be preserved in batch-scoped trace data.

For tombstone deletes, the target-level `BatchEvent` metadata should include at least:

```json
{
  "grift_operation": "delete",
  "reason": "No longer part of this seed set."
}
```

For purges, target-level rows may be removed as part of the purge contract, so the importer must also emit a surviving batch-level summary event against the batch entity. That summary should include:

- operation kind: `delete` or `purge`
- target `entity_id`
- target `entity_type`
- target kind: `edge` or `node`
- `reason`
- outcome: `applied`, `missing`, `already_tombstoned`, `warned`, or `ignored`

The summary event may reuse a dedicated `BatchEventType` value if one exists, or use an equivalently structured event record. The trace must survive purges.

### Non-Goals

- The importer does not infer deletion from objects absent from `nodes` or `edges`.
- The importer does not delete by query, type, dimension, or batch ownership under this requirement.
- The importer does not perform authoritative upstream reconciliation. AWS/account-style trimming is future desired-state machinery, not this feature.

## Retired Entity Import
----
RID: `req-grid-import-grift-retired`

Status: `Implemented`

A node or edge object may carry a `retirement` block (`req-grift-retirement` in `spec-grift-v0.md`): the entity was retired in the grid the file came from. The importer lands the entity and retires it, so the importing grid holds the tombstone, and it keeps the source grid's retirement as data. It does not reconstruct history or FLIP state; the importing grid's record of the row starts at the import.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-retired-1 | Written, then retired, in one transaction | Implemented | Each object carrying `retirement` is created or replaced like any other, then retired by the service-layer delete verbs inside the same `write_batch` call: edges first, then nodes, each with reason `grift_import` and `cascade="none"`. A failure retiring any of them rolls the whole batch back. Retiring requires `grid.delete` in the import's scope, as `deletes` does. | Edges first, so each edge records its own retirement rather than being ended silently by its endpoint. |
| req-grid-import-grift-retired-2 | The import's provenance is the import's | Implemented | The retirement is recorded as the importing batch's act: the importing batch is the one FLIP records as `flip_map["deleted_at"]` and the one the retirement `BatchEvent` belongs to. The carried block is stored, unchanged, under that event's `metadata.original_retirement`, with `metadata.grift_operation = "retire"`. | The two are never merged. |
| req-grid-import-grift-retired-3 | An existing tombstone stands | Implemented | An object carrying `retirement` whose local entity is already tombstoned is neither replaced nor retired again. It is counted in `retirements_skipped` and reported as the warning `retired_target_already_tombstoned`. | |
| req-grid-import-grift-retired-4 | Retirements are counted | Implemented | The result reports `nodes_retired` and `edges_retired` per batch and in the file totals. | |

## Removal Preflight
----
RID: `req-grid-import-grift-removal-preflight`

Status: `Verified`

Removal preflight is split into two phases by **what it can check without reading mutable database state**.

File-level preflight checks shape, policy enum values, duplicate targets across the document, and the DEBUG gate. These checks are pure functions of the document plus immutable settings; they do not require database reads against rows that might change before execution.

Target-existence, entity-type row sanity, tombstone-state policy application, and version-conflict detection happen **inside the batch's `transaction.atomic()` block**, immediately before that batch's removal verbs run. This guarantees the policy decision is made against the same database snapshot the mutation will operate on, closing the race window that any read-then-act file-preflight design would leave open. See `req-grid-import-grift-occ` for the version-conflict half of that contract.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-removal-preflight-1 | File-level phase is state-free | Implemented | Removal-section shape is validated without reading mutable database state. | |

### File-Level Preflight Checks

The importer must enforce the GRIFT schema requirements for removal sections at file-preflight time:

- section-level policy fields are required
- `deletes.on_missing` is one of `error`, `warn`, `ignore`
- `deletes.on_tombstoned` is one of `error`, `warn`, `ignore`
- `purges.on_missing` is one of `error`, `warn`, `ignore`
- `edges` and `nodes` arrays are required inside each present section
- every target requires `entity_id`, `entity_type`, and non-empty `reason`
- `entity_expected_version`, when present, is a positive integer (minimum 1; `Entity.version` starts at 1, so 0 is not a valid expected value)
- item-level policy overrides are invalid in v0

### Duplicate Targets

The same `entity_id` may not appear more than once across all removal sections in the same GRIFT document. This includes:

- duplicate entries inside one `deletes.edges` / `deletes.nodes` / `purges.edges` / `purges.nodes` array
- the same target appearing in both delete and purge sections
- the same target appearing as both a node and an edge removal target

Duplicate removal targets are hard file-preflight errors with a stable code such as `duplicate_removal_target`.

### Upsert / Removal Cross-Section Duplicates

An `entity_id` that appears as an upsert envelope (in any batch's `nodes` or `edges` array) AND as a removal target (in any batch's `deletes.*` or `purges.*` array) in the same GRIFT document is a hard file-preflight error with the code `entity_id_in_upsert_and_removal`. The combination is technically order-deterministic — upserts run before removals within each batch — but reads as an authoring mistake (you wrote the entity twice; the second write erases the first) and almost always indicates that one of the two declarations was a copy-paste error or a wrong file. Forcing it loud at preflight matches the rest of GRIFT's strict-by-default posture; an author who genuinely wants to upsert-then-remove can do so by splitting the work into two separate GRIFT documents.

### Purge Gate

Any present `purges` section with at least one declared target is permitted if and only if Django `DEBUG` is `True`. When `DEBUG` is `False`, file-preflight emits a hard error such as `grift_purge_refused_production`. There is no command-line override, settings override, or environment-variable override.

The gate fires on declaration, not on execution-outcome. A `purges` section with a single target on a `DEBUG=False` host is refused at file-preflight even if that target turns out to be `on_missing`'d at execution. This makes the DEBUG gate a property of *what the document asks for*, not *what ends up running*, which is what an operator reviewing a bundle wants to see.

### Transaction-Scoped Target Checks

Inside each batch's `transaction.atomic()` block, **after** node and edge upserts complete and **before** removal verbs run, the importer performs per-target state checks. The checks must run against a **row-locked** view of each target's Entity row — Postgres's default isolation level (READ COMMITTED) does not by itself prevent another transaction from mutating the target between the check and the verb call, so the importer takes a `SELECT … FOR UPDATE` on each target's Entity row (or equivalent row-level lock) at the start of this phase and holds it until the batch commits or rolls back. This guarantees the policy decision and the subsequent verb call see the same row state.

With the lock held, for each removal target the importer resolves the local Entity row by `entity_id`.

If the target is missing:

- `on_missing == "error"` aborts the batch with a `removal_target_missing` issue
- `on_missing == "warn"` records a warning and skips this target
- `on_missing == "ignore"` records no issue and skips this target

If the target exists but its local `entity_type` does not match the declared `entity_type`, the batch aborts with a `removal_entity_type_mismatch` issue. Policy knobs do not soften type mismatch.

If a target is listed under `edges`, its local and declared `entity_type` must be `"edge"`. If a target is listed under `nodes`, its local and declared `entity_type` must not be `"edge"`.

For tombstone deletes, if the target already has `Entity.deleted_at` set:

- `on_tombstoned == "error"` aborts the batch with a `removal_target_tombstoned` issue
- `on_tombstoned == "warn"` records a warning and skips this target
- `on_tombstoned == "ignore"` records no issue and skips this target

For purge, tombstoned-but-present targets are valid purge targets. There is no `purges.on_tombstoned` setting.

Targets that pass these checks proceed to their removal verb, which carries `entity_expected_version` (when declared) through to the service-layer Entity-row guard that performs the delete or purge. The version check happens inside that verb; see `req-grid-import-grift-occ` and `req-grid-service-batch-occ`.

### Reporting

The import result should expose removal counts and issues separately enough that callers can distinguish removal outcomes from upsert outcomes. A batch's counts describe what it committed: they are cleared when its transaction rolls back, and only then. A permissive batch that skips a dangling edge commits, so its removals are counted, and the skip is a warning, not an error (Issue# 962 - tap; `tap_grid/tests/test_grift_lock_order.py::TestAPermissiveBatchCountsWhatItCommitted`).

Recommended count fields:

- `entities_deleted`
- `edges_deleted`
- `nodes_deleted`
- `entities_purged`
- `edges_purged`
- `nodes_purged`
- `removals_skipped`

Recommended issue codes:

- `duplicate_removal_target`
- `entity_id_in_upsert_and_removal`
- `removal_target_missing`
- `removal_entity_type_mismatch`
- `removal_target_tombstoned`
- `grift_purge_refused_production`
- `removal_execution_failed`
- `entity_version_conflict` — see `req-grid-import-grift-occ`
- `ref_not_allowed`, `invalid_ref`, `duplicate_ref`, `unknown_ref` — batch-local refs (`req-grid-import-grift-identity-3`); the `entity_id` XOR `ref` rule itself reports as `schema_validation_failed`
- `identity_ambiguous`, `identity_undeclared` — resolving a ref inside the batch transaction (`req-grid-entity-natural-key-9`, `-13`): more than one live row matched, or the type declares no search

## Optimistic Concurrency Enforcement
----
RID: `req-grid-import-grift-occ`

Status: `Approved for Development`

The importer enforces the GRIFT optimistic-concurrency contract (`req-grift-concurrency-version` in `spec-grift-v0.md`) at the database-mutation boundary. A target that declares `entity_expected_version` must observe that version at the moment the mutation runs; otherwise the entire batch aborts and rolls back atomically.

### What Gets Checked

OCC enforcement covers exactly the targets described in `req-grift-concurrency-version`:

- node / edge envelopes whose `entity_id` already exists locally and therefore drive a replace
- every target in `deletes.edges` / `deletes.nodes`
- every target in `purges.edges` / `purges.nodes`

Targets that omit `entity_expected_version` are processed without a version check. Targets that include `entity_expected_version` are processed with the check. Mixed bundles are supported on a per-target basis.

### Where The Check Runs

The check is delegated to the service layer. Each affected verb accepts `entity_expected_version` as a keyword argument; the verb enforces the check via a single atomic guard on the `Entity` row (a conditional `UPDATE` carrying the version predicate, or a `SELECT … FOR UPDATE` followed by a compare-and-act, both inside the verb's transaction). Exactly one `Entity.version` increment is recorded per successful operation that changes the object, and none for one that re-observes it unchanged (`req-grid-history-reobservation`); the version check runs first in both cases. Downstream typed-model save, history, FLIP, and spine sync run inside the same guarded transaction. See `req-grid-service-batch-occ` in `spec-grid-service-batch.md` and the per-verb specifications in `spec-grid-service-write.md` and `spec-grid-service-delete.md`.

The importer does not perform a separate read-then-check; it passes `entity_expected_version` straight through to the verb. If the verb reports a version conflict, the importer translates it into a GRIFT issue and bails.

### Conflict Semantics

A version conflict is fatal to the batch. There is no `on_entity_version_conflict` policy:

- the batch's atomic transaction rolls back
- every upsert, delete, and purge in this batch is undone
- a `entity_version_conflict` issue is emitted with the conflict details
- the batch's outcome is reported as failed

The conflict issue must include enough information for the sender to recover:

- `entity_id`
- `entity_type`
- `entity_expected_version` (from the document)
- `actual_entity_version` (from the local Entity row at the moment the mutation was attempted)
- `path` (JSONPath to the offending target within the document)
- `operation` (the verb the importer was about to run: `replace_node`, `delete_node`, etc.)

Multiple in-flight verbs may all carry `entity_expected_version`, but the importer fails on the first conflict it encounters and surfaces only that one in v0. The implementation may surface every detected conflict in a future revision; the spec does not require it.

### Interaction With Removal Policy Knobs

`entity_expected_version` is independent of `on_missing` and `on_tombstoned`:

- if a target is `on_missing="ignore"` skipped at the transaction-scoped check, the version check is also skipped (the verb never runs)
- if a target is `on_tombstoned="warn"` skipped, the version check is also skipped
- if a target passes the existence and tombstone-state checks, the version check runs as described above

This ordering means a target declared with `on_missing="ignore"` and a stale `entity_expected_version` does not produce a spurious conflict for a target that wasn't going to be modified anyway.

### Client Guidance

Senders that engage OCC are responsible for retry-on-conflict. The recommended pattern is:

1. capture local `Entity.version` for every target before authoring the bundle
2. submit the bundle
3. on `entity_version_conflict`:
   - re-read the affected entities
   - re-evaluate the sender's intent in light of the new state
   - re-author and resubmit, or surface the conflict to the operator if the new state changes the answer

A future TAP client library is expected to wrap this loop with exponential-backoff retries on conflicts, mirroring `client-go`'s `RetryOnConflict`, asyncpg / SQLAlchemy retry-on-`40001`, and CockroachDB's documented retry loop. The library is not part of this requirement; the contract is documented here so future libraries converge on the same shape.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-occ-1 | Atomic Check-And-Mutate | Approved for Development | The version check is performed atomically with the mutation by the service-layer verb, not as a separate read-then-act step in the importer. | Race window is zero. |
| req-grid-import-grift-occ-2 | Conflict Aborts The Batch | Approved for Development | Any `entity_version_conflict` from any in-scope target rolls the batch back atomically. | All-or-nothing with the surrounding `transaction.atomic()`. |
| req-grid-import-grift-occ-3 | Diagnostic Detail Included | Approved for Development | The `entity_version_conflict` issue includes `entity_id`, `entity_type`, `entity_expected_version`, `actual_entity_version`, `path`, and `operation`. | |
| req-grid-import-grift-occ-4 | No Policy Knob | Approved for Development | The file format and importer do not expose a way to soften a version conflict; it always fails loud. | |
| req-grid-import-grift-occ-5 | Mixed Bundles Allowed | Approved for Development | A batch may freely combine targets with and without `entity_expected_version`; each is enforced independently. | |
| req-grid-import-grift-occ-6 | Policy-Skipped Targets Bypass Version Check | Approved for Development | A target that the transaction-scoped check skips (e.g. `on_missing="ignore"`) does not produce a version-conflict issue even if its `entity_expected_version` would have mismatched. | |
| req-grid-import-grift-occ-7 | Conflict-Resolution Is Client Responsibility | Approved for Development | The importer does not retry on conflict. Senders own the retry-or-surface decision. | A future client library is expected to wrap retry-with-backoff. |


## Skipped Batch Removal Warning
----
RID: `req-grid-import-grift-skipped-batch-removals`

Status: `Approved for Development`

A batch whose `batch_entity_id` already exists locally is skipped by `req-grid-import-grift-identity`. The existing visibility contract (`req-grid-import-grift-ordering-6`) requires a `[skip]` log line and a `result.skipped_batches[]` entry with the explicit `--force-batches` recipe. That is sufficient when the skipped batch contained only upserts: the author can re-run with `--force-batches` if they meant to re-apply.

Skipped batches that contain removal sections are a higher-blast-radius case. A missed upsert can be recovered by re-authoring or re-running; a missed removal leaves stale state in the grid with no visible signal that anything was supposed to be different. The author of the bundle has to remember the document contained `deletes` or `purges` to even think to check `skipped_batches[]`.

### Required Behavior

When a batch is skipped by the skip-if-exists rule AND that batch's container in the incoming document includes either a non-empty `deletes` section or a non-empty `purges` section, the importer must:

- emit a warning-level log line distinct from the standard `[skip]` line, identifying the batch and naming the removal counts
- include a `skipped_batch_had_removals` warning in `result.warnings[]`, with the offending batch's `batch_entity_id`, the counts of declared removal targets by section, and the same `--force-batches=<id>` recipe so the operator can re-run loudly

The warning fires on declaration of removal targets, not on whether those targets would have removed anything. An author who writes `deletes` with five targets meant for those five removals to fire; if the batch is skipped, all five missed.

A skipped batch whose removal sections are entirely empty (`deletes` and `purges` both present-but-empty, or both absent) does not require this extra warning — the conventional skip line covers it.

### Issue Shape

Recommended issue code: `skipped_batch_had_removals`.

Recommended payload fields:

- `batch_entity_id`
- `deletes_edges_count`
- `deletes_nodes_count`
- `purges_edges_count`
- `purges_nodes_count`
- `force_recipe` — the literal `--force-batches=<id>` string that would re-run the batch

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-skipped-batch-removals-1 | Warning On Skipped Batch With Removals | Approved for Development | A skipped batch whose document container includes one or more non-empty removal sections produces a `skipped_batch_had_removals` warning. | |
| req-grid-import-grift-skipped-batch-removals-2 | Empty Sections Do Not Trigger | Approved for Development | A skipped batch with no declared removal targets does not produce this warning. | The standard skip log line is sufficient. |
| req-grid-import-grift-skipped-batch-removals-3 | Recipe Included | Approved for Development | The warning payload includes the literal `--force-batches=<id>` invocation that would re-run the batch. | |
| req-grid-import-grift-skipped-batch-removals-4 | Separate From Standard Skip Line | Approved for Development | The warning is emitted in addition to, not instead of, the existing `[skip]` log line and `skipped_batches[]` entry from `req-grid-import-grift-ordering-6`. | |


## Deterministic Ordering And Last-Write-Wins
----
RID: `req-grid-import-grift-ordering`

Status: `Implemented`

GRIFT execution is deterministic by declaration. The same set of grift bundles imported on the same plugin set produces the same final graph, regardless of when the import runs or which session it runs in.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-ordering-1 | Declaration-deterministic | Implemented | The same grift bundles on the same plugin set produce the same final graph regardless of when or where the import runs. | |

### The Three Ordering Levels

GRIFT execution traverses three nested ordering scopes. The contract at each level is *declaration order*:

1. **Plugin order** — the order plugins appear in `INSTALLED_APPS` is the contract. Each TAP plugin's grift bundles are imported in the loop iteration where its `AppConfig` is processed, so the plugin order in `INSTALLED_APPS` determines the relative execution order of every grift bundle owned by different plugins. (Future work: `req-dev-multisession-spawn-script` may grow declared `dependencies = [...]` in `tap-plugin.toml` so the order can be derived from a topological sort rather than a developer-maintained list. For now, `INSTALLED_APPS` order *is* the dependency order, and changes to it are real semantic changes — review accordingly.)
2. **Manifest bundle order** — within a plugin, the order of entries in the `[grift]` table of `tap-plugin.toml` is the contract. Python's `tomllib` preserves declaration order; the importer iterates that order without re-sorting.
3. **In-file batch order** — within a single grift document, the `batches` array order is the contract. Within a single batch, `nodes` are processed before `edges`, and within each list the array order is preserved.

These three levels nest: plugin A's bundle Z executes after plugin A's bundle Y, which executes after plugin (A-1)'s last bundle. The same logic applies recursively to batches inside a bundle.

### Per-Entity Last-Write-Wins

Within the deterministic order above, the importer is **upsert-by-default at the per-entity level**:

- When a `nodes[]` or `edges[]` element declares an `entity_id` that already exists in the local grid, the importer routes the operation through the service-layer `replace_node` (or `replace_edge`) verb in keep-absent mode (`absent="keep"`, `req-grid-service-write-keepabsent`). The latest declaration wins for every field it carries; a field it omits keeps its stored value.
- When a batch declares an `entity_id` that does not yet exist, the importer routes through `create_node` (or `create_edge`).

This is distinct from the *batch-level* skip-if-exists guard documented in [Identity And Matching](#identity-and-matching). The batch guard is the file-level idempotency contract: if a `batch_entity.entity_id` has been seen before, the entire batch is skipped (an explicit `--force-batches` opt-in is the bypass). Only batches that *do* execute apply per-entity last-write-wins.

The combined semantics:

| Scenario | Behavior |
| --- | --- |
| Same `batch_entity_id` re-imported with different content | **Skipped** — explicit `--force-batches` required to re-execute |
| Different `batch_entity_id`s declaring the same `entity_id` | **Last-batch-wins** — the second batch's `replace_node` overrides the first batch's `create_node` |
| Same plugin, two bundles, same `entity_id` | **Last-bundle-wins by manifest order** |
| Two plugins, same `entity_id` | **Last-plugin-wins by `INSTALLED_APPS` order** |

### Absent Fields On Upsert

A node's `node` payload names the fields the sender is asserting (an edge document must carry `properties`, which replaces whole). A field the sender omits is the sender saying nothing about it, and the importer leaves the stored value alone (ruled 2026-10-28, maintainer; `unified-systems-com/tap#1128`). This is how a collector that could not read a field, such as a denied or failed call, avoids erasing the value an earlier run stored: it omits the field.

- A present field replaces its stored value whole; an object is not merged, so a key the sender dropped is dropped.
- An explicit `null` clears a field that permits null and resets one that does not to its model default (`req-grid-service-write-keepabsent-4`).
- The omission means "no comment", not "empty". A sender that looked and found nothing sends the empty value (`""`, `[]`, `{}`) or `null`, never the omission, which follows `req-grid-node-observation`.
- Required fields stay required. Spine fields keep their own rule, [Spine Sync For Replaced Entities](#spine-sync-for-replaced-entities): for a node, the envelope's `name` is authoritative on every import (an edge's is not, tap#743), and its `dimensions` per section (`req-grid-flip-nested` rule 12).
- A create is unaffected: an omitted field takes the model default and earns no FLIP entry.

### Visibility Requirements

Last-write-wins is a useful tool, but a silent one is a footgun. The importer must surface every override so a developer can confirm intent:

- **Per-entity upsert log line** — for every node or edge whose `entity_id` already existed in the grid and was replaced, the import command emits a structured `[upsert]` line with kind, entity_type, entity_id, and envelope name. The `GriftImportedBatch` result carries an `upserted_entities` list of `GriftUpsertedEntity` records to support programmatic consumers.
- **Skipped-batch log line** — when a batch is skipped because its `batch_entity_id` already exists, the import command emits a `[skip]` line that includes the `--force-batches=<id>` invocation that would re-run it. The `GriftImportResult.skipped_batches` list carries the same information.
- **Lint mode** (`--lint`) — a non-mutating, non-DB scan that reads every selected plugin's bundles in declared order, groups by `entity_id`, and reports any id that appears in more than one location. Used as a CI guard and as a "do I really mean to override this?" check during development. Exits non-zero when duplicates are found.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-ordering-1 | Plugin order is `INSTALLED_APPS` order | Implemented | Bundles owned by plugin A always execute before bundles owned by plugin B when A appears before B in `INSTALLED_APPS`. | |
| req-grid-import-grift-ordering-2 | Manifest order preserved | Implemented | Bundles within a plugin execute in `tap-plugin.toml` `[grift]` declaration order. | |
| req-grid-import-grift-ordering-3 | In-file batch order preserved | Implemented | Batches execute in `batches[]` array order; nodes-before-edges within each batch. | |
| req-grid-import-grift-ordering-4 | Per-entity last-write-wins | Implemented | When two batches declare the same `entity_id`, the later one's content is the persisted state via `replace_node`/`replace_edge`. | |
| req-grid-import-grift-ordering-5 | Per-entity upsert visibility | Implemented | Each entity replacement emits an `[upsert]` log line and is recorded on `GriftImportedBatch.upserted_entities`. | |
| req-grid-import-grift-ordering-6 | Skipped-batch visibility | Implemented | Each skipped batch emits a `[skip]` log line that includes the explicit `--force-batches` recipe to re-run it. | |
| req-grid-import-grift-ordering-7 | Lint mode | Implemented | `--lint` scans all selected bundles, reports cross-bundle `entity_id` duplicates, exits non-zero on any duplicate. | |
| req-grid-import-grift-ordering-8 | Absent fields kept on upsert | Proposed | A node or edge routed to an existing entity is applied in keep-absent mode: a field the document omits keeps its stored value and earns no FLIP entry. | `unified-systems-com/tap#1128`; `req-grid-service-write-keepabsent-2`. |
| req-grid-import-grift-ordering-9 | Present fields replace whole | Proposed | A field the document carries replaces its stored value whole, so an object key the sender dropped is dropped; a null on a non-null field resets the field to its model default. | `req-grid-service-write-keepabsent-3`, `-4`. Format "1" narrows this for fields tracked per key, edge `properties` included: `req-grid-flip-nested` rule 5. |
| req-grid-import-grift-ordering-10 | Edge properties replace whole | Proposed | A GRIFT edge document always carries `properties` (the document schema requires it), so an edge routed to an existing entity replaces its stored properties whole; no key of the old properties survives unless re-sent. | Keep-absent changes nothing observable for edges today; the importer still sets it so a future optional edge field inherits the rule. Format "1" narrows this for fields tracked per key, edge `properties` included: `req-grid-flip-nested` rule 5. |

## Strict-No-Overwrite Mode
----
RID: `req-grid-import-grift-ordering-strict`

Status: `Backlog`

A future opt-in mode that fails the import when any node or edge being processed declares an `entity_id` that already exists in the grid. Inverts the per-entity last-write-wins default for environments where overwrites should be a hard error rather than a soft override.

### Motivation

Last-write-wins is the right default for development seeding: edit a file, re-run, see the change. It is the wrong default for two future scenarios:

- **Production-like seeding** — a one-shot `import_plugin_grift` run on a non-development environment, where any pre-existing entity probably indicates a misconfiguration (e.g. running a seed that was already applied) and silent overrides are dangerous.
- **Federated imports** — when GRIFT bundles arrive from another grid (or another tenant) and the local grid is the canonical owner, an inbound bundle that would silently overwrite local state should fail with a clear error rather than apply.

### Shape

The exact spelling is open. Two reasonable forms:

- **Command flag** — `--strict` (or `--mode=strict`) at invocation time. Cheap to add; appropriate for ad-hoc use.
- **Batch-level field** — a `mode` value in the batch envelope or document metadata that declares the bundle's intent. Lets the *file* assert "this batch must not overwrite anything" so the contract travels with the data — useful for federation, where the receiving grid otherwise has no signal about the bundle's intent.

A combined form is plausible: command flag overrides batch field; batch field overrides default. Defer the choice until the use case lands.

### Out Of Scope

- Federation transport, authentication, or routing — this requirement is about local enforcement only.
- Production deployment policy. The importer's `DEBUG`-gated escape valves (`req-grid-import-grift-force-reimport`, `req-grid-import-grift-sweep-purge`) remain the operative control for production hygiene.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-ordering-strict-1 | Strict mode rejects overwrites | Backlog | When strict mode is engaged and any node/edge `entity_id` already exists, the import fails before any writes and rolls back. | |
| req-grid-import-grift-ordering-strict-2 | Per-entity report on failure | Backlog | The error report names every offending `entity_id` (not just the first hit) so a developer can fix all of them in one pass. | |

## Force Re-Import
----
RID: `req-grid-import-grift-force-reimport`

Status: `Implemented`

The importer must expose an explicit, opt-in path to re-execute a batch whose `batch_entity.entity_id` is already present locally. Default behavior (skip-if-exists, per `req-grid-import-grift-identity`) is unchanged.

This is the escape valve promised by *"Future versions may add content-hash or semantic batch comparison, but v0 does not."* It exists for development iteration on GRIFT files — editing content, re-running the importer, and seeing the new state reflected without generating a fresh `batch_entity.entity_id` and bumping plugin contracts.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-force-reimport-1 | Opt-in re-execution | Implemented | An explicit force path re-executes a locally-present batch id; default skip-if-exists is unchanged. | |

### Invocation

- The command line or programmatic API must accept a `--force-batches=<batch_entity_id>[,<batch_entity_id>...]` argument. No flag is permitted to force an entire file or plugin in one call.
- The argument names `batch_entity` identities explicitly. Anything not in the list follows normal skip-if-exists semantics.
- An empty or missing `--force-batches` argument means the feature is inactive; the importer behaves as today.

### Execution

- For each named batch, the importer bypasses the skip check and runs the full batch execution path (`req-grid-import-grift-batch`).
- The batch's node and edge writes go through the service layer with `CallerContext.batch_id = batch_entity.entity_id` — the **original** id, unchanged. Force re-import does not mint a new batch; it re-applies the existing one.
- Upsert semantics apply: existing nodes with matching `entity_id` are updated; new nodes introduced in the revised content are created; unchanged nodes are no-ops.
- Removal sections are re-applied. `deletes` and `purges` declared in the revised batch run on every force re-import in their normal execution position (`req-grid-import-grift-removals` execution order). Their idempotency properties under repeated application come from the section policy knobs (`on_missing`, `on_tombstoned`) and from `entity_expected_version` declarations; the importer itself does not deduplicate removals across force re-imports.
- Sweep removals — entities that existed under this batch previously but are absent from the revised content — are NOT handled by this requirement. Sweep behavior is defined by `req-grid-import-grift-batch-scoped-sweep`; explicit `deletes` / `purges` sections are defined separately by `req-grid-import-grift-removals`. When both apply, explicit removals execute first and sweep skips targets already tombstoned by them (per `req-grid-import-grift-batch-scoped-sweep`).

### Environment Gate

**Invariant:** Force re-import is permitted if and only if Django's `DEBUG` setting is `True` at the moment of invocation. There is no alternate flag, override, settings key, environment variable, or command-line argument that enables it in any other configuration. This invariant is binding on every requirement that builds on force re-import (`req-grid-import-grift-batch-scoped-sweep`, `req-grid-import-grift-sweep-purge`).

- When `DEBUG` is `False`, the importer must refuse the invocation with a dedicated error code (e.g. `force_reimport_refused_production`) distinct from "batch not found" or "invalid argument" errors, so the operator can see exactly why it was rejected.
- The gate is not a security boundary — an operator who can flip `DEBUG` can already read and write the database directly. The gate exists solely to prevent accidental use of dev ergonomics in production deploy scripts. It is not a substitute for deployment discipline and must not be treated as one.
- Future proposals to relax or conditionally bypass this gate (e.g. "staging environments should allow force re-import") must land as explicit, named requirements. This requirement does not anticipate such cases.

### Audit Trail

- Each force re-import must emit a `BatchEvent` (or equivalently-structured event record) of type `FORCE_REIMPORT` against the batch, with:
  - timestamp of the re-import
  - actor (per `req-grid-import-grift-provenance`)
  - count of nodes updated, nodes created, edges updated, edges created, entities swept (per `req-grid-import-grift-batch-scoped-sweep` when that applies)
- The original ingestion's batch events remain untouched. The audit reads as a sequence: initial ingest → force re-import(s) → further activity.
- A batch that has been force-reimported is still the same batch entity. It retains its original `entity_id`, batch metadata, and service-layer ownership semantics.

### Non-Goals

- Force re-import does not compare content hashes, compute semantic diffs, or flag drift proactively. It runs exactly when asked, and only when asked.
- It does not bypass preflight validation. A force-reimported batch still passes through schema validation, reference analysis, and dangling-edge checks.

## Batch-Scoped Sweep
----
RID: `req-grid-import-grift-batch-scoped-sweep`

Status: `Implemented`

When a batch is force re-imported (`req-grid-import-grift-force-reimport`), the revised content may omit nodes or edges that the original ingestion created. The sweep detects those orphans and tombstones them via the service-layer delete path, bounded strictly to entities this batch originally created.

### Ordering Relative To Explicit Removals

Explicit removal sections (`req-grid-import-grift-removals`) execute **before** the sweep within the same batch transaction. The execution sequence is:

1. node and edge upserts
2. explicit `deletes` and `purges`
3. batch-scoped sweep
4. pre-commit consistency phase (hotlinks, etc.)

A candidate entity that has already been tombstoned by an explicit `deletes` target in this same batch is *not* a sweep candidate — the sweep skips already-tombstoned entities by design (it tombstones via the service-layer delete path, which is idempotent against already-tombstoned targets). This avoids double-effort and keeps the audit trail attributable to the explicit removal that fired first.

### Sweep Candidates

A candidate for sweep is an entity meeting all of:

- the entity's **creation history row** (first historical record) carries `batch_id == <the batch being force-reimported>`: a node's `create` event, an edge's `link` event
- the entity's current `entity_id` does not appear in the revised batch's node or edge set, counting only edges the revision wrote (an edge it skipped for an unresolved endpoint, `req-grid-import-grift-edge-endpoints-6`, is absent)
- the entity is not already tombstoned (whether by this batch's explicit `deletes`, by an earlier sweep, or by prior history)

An edge is a candidate on the same terms as a node, whichever batches own its endpoints.

Candidates are computed after the revised batch's upserts have been staged AND after this batch's explicit removal sections have run, so the candidate set reflects the post-explicit-removal graph. This ordering means a bundle author may use explicit `deletes` for entities they want to name explicitly (with attached `reason`) and rely on the sweep for the longer tail of entities the batch originally created.

### Guardrails

A candidate is only swept if **both** guardrails pass:

**Guardrail A — Ownership**

No history row exists for this entity with `batch_id != <this batch>`. If any other batch has written to the entity (create, update, or delete), skip it. The entity has left this batch's exclusive ownership and the sweep must not reclaim it.

**Guardrail B — Referential Integrity**

After the sweep's proposed deletions are applied, no edge exists that is connected to this entity — in either direction. An edge survives the sweep and references the candidate if:

- the edge exists in the current graph AND is not itself being swept (a candidate edge counts as swept only once it has passed Guardrail A, so edge candidates are evaluated before node candidates), OR
- the edge is newly created by the revised batch content and points at this candidate (a content bug in the revision — preflight should catch it, but the guardrail provides a second line of defense)

If any such edge survives, skip the candidate. The entity remains structurally connected to the post-apply graph and must not be removed.

The two guardrails are independent. A candidate skipped by A is reported under reason code `sweep_skipped_external_write`. A candidate skipped by B is reported under `sweep_skipped_referenced`. A candidate skipped by both is reported under A (ownership is the stronger signal).

### Default Action

Swept entities are tombstoned via the service-layer delete path (`Entity.deleted_at`, with cascade to connected edges per the standard tombstone semantics). History rows are preserved. Edges attached to the swept entity that originated in this same batch are tombstoned in the cascade.

### Strict Mode

The importer must expose an optional `--sweep-strict` flag that changes when the sweep executes, not what it does. In strict mode, **any candidate that would fail either guardrail aborts the entire force re-import before any writes occur**.

**Invocation:**

- `--sweep-strict` is only meaningful alongside `--force-batches`. Passing it without force re-import is an invocation error.
- Orthogonal to `--purge` — the two flags combine cleanly. `--force-batches=<id> --sweep-strict --purge` means *"hard-delete the orphans, but only if I can do so cleanly."*
- Inherits the `DEBUG=True` invariant from `req-grid-import-grift-force-reimport`; no additional gate required.

**Execution:**

- Sweep candidates are computed and guardrails evaluated as usual.
- If **any** candidate fails Guardrail A or Guardrail B, the entire force re-import aborts. No node upserts, no edge upserts, no tombstones, no purges are written. The database state is unchanged.
- If all candidates pass both guardrails (or if there are no candidates), the force re-import proceeds exactly as it would have without `--sweep-strict`.
- The abort surfaces as a dedicated error code (e.g. `sweep_strict_aborted`) with a structured report of every candidate that would have been skipped and its reason.

**Rationale:**

Default sweep behavior (skip-with-report) favors completing the operation and surfacing the skips afterward. That's the right default for normal iteration. Strict mode inverts the tradeoff: when the operator expects a clean sweep ("this batch is fully mine, nothing external has touched it"), a silent partial success is worse than no change at all, because it leaves the grid in an ambiguous half-applied state. Strict mode refuses to create that state and forces the operator to resolve ownership or reference issues first.

### Reporting

The importer's force-reimport report must include:

- `swept_entities`: list of `{entity_id, entity_type, reason: "orphaned"}` objects for entities tombstoned
- `sweep_skipped`: list of `{entity_id, entity_type, reason}` objects for candidates that failed a guardrail, with reason codes from the guardrail text above
- `sweep_strict_aborted`: boolean; `true` if `--sweep-strict` was set and the run aborted due to skipped candidates. When `true`, `swept_entities` must be empty and `sweep_skipped` carries the full list of offending candidates.

### Non-Goals

- The sweep does not touch entities whose creation history is not owned by this batch. Dimensional authority, cross-plugin cleanup, and importer-declared ownership over a dimension are out of scope and tracked as a future concern (see *Future* below).
- The sweep does not re-tombstone already-tombstoned entities, and does not restore tombstoned entities.
- The sweep never retires a node on an edge's account. Sweeping an edge whose endpoints other batches own leaves those endpoints in place.

### Future

Authoritative-importer semantics — "this importer owns dimension X; sweep anything present in X not in this import" — is a related but distinct concern. The common case (a recurring AWS pull that wants its absences honored as deletions) is expected to be solvable by using a stable `batch_entity.entity_id` per source and force re-importing on each pull: the batch-scoped sweep then naturally handles absences. If a use case emerges that cannot be expressed this way, a separate authoritative-importer extension requirement can land (RID minted then).

## Sweep Purge
----
RID: `req-grid-import-grift-sweep-purge`

Status: `Implemented`

An optional escalation of `req-grid-import-grift-batch-scoped-sweep` that replaces tombstone with hard-delete for swept entities. Intended for rapid development iteration where accumulated tombstones from ephemeral grift-file edits would obscure rather than document the grid's durable state.

### Invocation

- The command line or programmatic API must accept a `--purge` flag alongside `--force-batches`. `--purge` without `--force-batches` is an invocation error.
- `--purge` applies to the entire force re-import invocation. There is no per-batch toggle; the operator decides purge-or-tombstone at the command level and it applies to every swept entity in the run.

### Environment Gate

**Invariant:** `--purge` is permitted if and only if Django's `DEBUG` setting is `True` at the moment of invocation. This is the same binding invariant as `req-grid-import-grift-force-reimport`'s environment gate, applied independently here so there is no ambiguity when reading this requirement in isolation. There is no alternate flag, override, settings key, environment variable, or command-line argument that enables `--purge` in any other configuration.

- When `DEBUG` is `False`, passing `--purge` must surface a dedicated error code (e.g. `sweep_purge_refused_production`) distinct from other refusal or invocation errors.
- The grid invariant that "history is preserved" is protected by this gate. `--purge` is the single exception to that invariant and is bounded by this requirement alone; no other requirement may delegate hard-delete behavior to this one without its own explicit gate.
- Future proposals to relax this gate must land as explicit, named requirements. This requirement does not anticipate such cases.

### Guardrails

The purge uses **exactly the same guardrails** as the default sweep (Ownership and Referential Integrity) and **exactly the same strict-mode semantics** if `--sweep-strict` is also set. Purge does not relax or bypass either guardrail, and does not alter strict-mode's abort behavior. A candidate that fails a guardrail is skipped in both modes with the same reason code; if `--sweep-strict` and `--purge` are both set and any candidate fails, the entire run aborts before any writes.

### Hard-Delete Action

For each swept candidate, when `--purge` is set:

- The entity row is hard-deleted from the database (not tombstoned).
- Historical records for this entity with `batch_id == <the force-reimported batch>` are hard-deleted. These records are bounded to this batch's lifecycle by Guardrail A.
- Historical records for this entity with `batch_id != <this batch>` must not exist per Guardrail A. If any are found during execution (a spec-bug case), the purge must abort with a loud error rather than deleting them.
- Edges owned by this same batch that were connected to the swept entity are cascade-hard-deleted along with their `batch_id == <this batch>` history rows.
- Edges owned by other batches would have triggered Guardrail B, so the candidate would have been skipped. If one is found during execution (a spec-bug case), the purge must abort with a loud error.

### Audit Trail

- The `BatchEvent` of type `FORCE_REIMPORT` records `purge: true` and lists the `purged_entities: [entity_id, ...]` ids.
- The entities themselves are gone from the DB after purge, so the BatchEvent is the only remaining record that they existed. This is accepted for the narrow use case and cannot be expanded without re-specifying.
- A batch whose purge has executed is still the same batch entity. The batch row and its event history persist; only its ephemeral content is removed.

### Reporting

The importer's force-reimport report must include:

- `purged_entities`: list of `{entity_id, entity_type}` objects for entities hard-deleted (empty when `--purge` is not set)

### Non-Goals

- `--purge` does not enable deletion of entities created by other batches. Guardrail A still applies.
- `--purge` does not purge batch metadata or other batches' records. Scope is strictly the sweep's output for this invocation.
- `--purge` is not a general-purpose hard-delete tool. Any other hard-delete use case must be proposed as a separate requirement with its own gating.

### Future: Chokepoint With Service-Layer Purge

A sibling requirement, `req-grid-service-purge` (in `tap_grid/specs/spec-grid-service-delete.md`), introduces a general per-entity hard-delete primitive (`purge_node`) for the dev-reset use case. Both surfaces enforce the same DEBUG-only invariant and the same "edges go with the entity, neighbors do not" cascade. They were implemented separately so the GRIFT sweep purge's batch-scoped guardrails (Guardrail A / B) stay in place and the dev-reset CLI could land without re-touching the importer.

A future refactor should route this requirement's per-entity hard-delete sequence through `purge_node`, so there is exactly one place that knows how to remove a typed row + Entity row + touching edges + history rows + BatchEvent rows from the grid. The GRIFT sweep retains its batch-scoped ownership guardrails on top of the shared primitive. Until that refactor lands, the two surfaces are kept in sync by hand; any change to the hard-delete sequence here must also land in `purge_node` and vice versa. Tracked by this Future note and the sibling note on `req-grid-service-purge`.

## Dangling Edge Modes
----
RID: `req-grid-import-grift-dangling`

Status: `Implemented`

The importer should support two dangling-edge modes.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-dangling-1 | Two modes, strict rejects | Implemented | Strict mode fails a dangling edge at preflight; permissive mode admits it with a warning. An endpoint is resolved against the file's nodes and the grid's **live** rows: a tombstoned endpoint is dangling, because no live edge may point at a tombstone (`req-grid-service-delete-tombstone-7`, ruled 2026-09-18, Issue# 609 - tap). | `tap_grid/tests/test_edge_onto_tombstone.py::TestCreateOntoATombstone` (strict refusal, permissive skip); the batch corpus's dangling family. |

### Strict Mode

- any dangling edge is a preflight failure
- no batch transaction begins

### Permissive Mode

- preflight records each dangling edge
- execution skips only the offending edges
- each skipped edge is logged
- valid nodes and valid edges may still import

In both modes, dangling-edge analysis is completed during preflight, not discovered opportunistically mid-transaction.

## Edge Endpoints By Natural Key
----
RID: `req-grid-import-grift-edge-endpoints`

Status: `Implemented`

Today an edge endpoint is an id, or a batch-local ref that must name a node of the **same batch** (`req-grid-import-grift-identity-3`; an endpoint naming no node of the batch is `unknown_ref`). A collector that has found a relationship to a node it did not write in this batch, a node an earlier batch or another producer created, has no way to say so without knowing that node's id. This requirement lets an endpoint name a node by **type and natural key**. The build is Issue# 914 - tap; the epic is Issue# 911 - tap.

#### Status Details
Implemented (Issue# 914 - tap): `grift-document.schema.json` carries `from_key` / `to_key`; the preflight check is `tap_grid/grift/importer.py::_endpoint_key_is_sound`, resolution is `::_resolve_endpoint_keys`, and the skip event is `tap_grid/batch.py::record_skip_event`. A document carrying endpoint keys is resolved on a copy, as one carrying refs is, so the caller's dict is never rewritten.

#### Implementation
**Shape.** An edge payload names each endpoint in exactly one of three forms: `from_entity_id` / `to_entity_id` (an id), `from_ref` / `to_ref` (a node ref of this batch), or `from_key` / `to_key`:

```json
"from_key": {
  "entity_type": "package",
  "key": { "ecosystem": "npm", "name": "left-pad" }
}
```

`key` carries exactly the properties the named type declares as its `NATURAL_KEY` (`req-grid-entity-natural-key`), a dotted path where the declaration uses one, and nothing else.

**Resolution** runs inside the batch's transaction, after the batch's own node refs resolve (`req-grid-import-grift-identity-3`), in this order: first the batch's own nodes (a node of that type in this batch whose resolved declared values equal the key), then the **live** grid through the type's generated search (`find_existing`). A tombstoned node is never found. More than one live match fails the batch as `identity_ambiguous`, as for a ref node. A lookup **never creates** a node: an endpoint that names nothing is an unresolved endpoint, not a new one.

**An endpoint key is complete or it is refused.** A declared property that is absent or `null` in `key`, a property the type does not declare, and a type that declares no natural key (`KEYLESS`) or is undeclared are each a malformed endpoint (`incomplete_endpoint_key`, `endpoint_type_unkeyed`), refused with nothing written.

**An unresolved endpoint** (a key naming no live node, and also an endpoint id that names no live entity) is handled by the dangling-edge mode (`req-grid-import-grift-dangling`): strict fails the batch as `dangling_edge`; permissive skips that edge, **writes a `skip` event** and lists it in the import result. Because a key endpoint can only be resolved against the grid inside the transaction, its dangling analysis happens at execution, not at preflight; this is the one exception to "dangling-edge analysis is completed during preflight". An endpoint id that names no entity at all is still analysed at preflight, as today.

**The `skip` event.** `BatchEventType` gains `skip`. It records that an edge was not written: the edge type, which endpoint (`from` or `to`), that endpoint's type and key (or ref or id), and the reason. It is written **inside the batch's own transaction** (ruled 2026-10-02): it commits with the batch and rolls back with it, so a skip event exists exactly when the batch that left the edge out committed, and no crash can separate the two. This is the transactional-outbox shape, the record of a write stored in the same transaction as the write. A batch that fails writes nothing, its skip events included, and its result lists each unresolved endpoint as an issue, which is where a failed run's import failures are read. The event is a record of what the importer *declined to do*; it never changes the graph. Its `entity_id` is the edge's provisional id (the id it would have been written under; no entity with it exists), with `entity_type` `edge`, so the event, the import result and the batch's issues all name the same thing.

**Resolution is a read.** A key endpoint is resolved by searching the live grid, and the result (a resolved id, or every candidate on ambiguity) reaches the submitter. Importing (`grid.import_grift`) and writing (`grid.write`) are not reading (`grid.read`), so the importer authorises `grid.read` in the import's scope before it resolves any key endpoint, and refuses the batch otherwise with nothing written and nothing disclosed.

**Surfaced.** The import result carries the skips (count and list, each with its event id), and a collector's run record references them, so an unresolved endpoint is visible where the run is read. Today a permissive-mode skip is a log line and a warning that `submit_grift` discards.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-edge-endpoints-1 | Three Endpoint Forms, Exactly One | Implemented | An edge payload names each endpoint by exactly one of id, ref or key; the document schema holds the exclusive-or. | Extends `GriftEdgePayload` (`from_key` / `to_key`, `GriftEndpointKey`). `tap_grid/tests/test_grift_edge_endpoints.py::TestResolution`. |
| req-grid-import-grift-edge-endpoints-2 | Batch First, Then Grid | Implemented | A key endpoint resolves against the batch's own nodes first, then the live grid's generated search; a tombstoned node is never found. | Resolution runs inside the batch transaction, after node refs. `tap_grid/tests/test_grift_edge_endpoints.py::TestResolution`. |
| req-grid-import-grift-edge-endpoints-3 | Complete Keys Only | Implemented | A key lacking a declared property, carrying an undeclared one, or naming a `KEYLESS` or undeclared type is refused with nothing written. | `incomplete_endpoint_key`, `endpoint_type_unkeyed`, `endpoint_key_mismatch` (an undeclared property). `tap_grid/grift/importer.py::_endpoint_key_is_sound`; `tap_grid/tests/test_grift_edge_endpoints.py::TestCompleteKeysOnly`. |
| req-grid-import-grift-edge-endpoints-4 | Ambiguity Fails The Batch | Implemented | A key matching more than one live node fails the whole batch as `identity_ambiguous`, naming every candidate. | As `req-grid-entity-natural-key-13`. `tap_grid/tests/test_grift_edge_endpoints.py::TestResolution::test_two_live_matches_fail_the_batch_naming_both`. |
| req-grid-import-grift-edge-endpoints-5 | A Lookup Never Mints | Implemented | Resolving an endpoint creates no node; an endpoint that names nothing is unresolved. | No phantom endpoints. `tap_grid/tests/test_grift_edge_endpoints.py::TestUnresolved`. |
| req-grid-import-grift-edge-endpoints-6 | Unresolved Follows The Dangling Mode | Implemented | An unresolved endpoint fails the batch in strict mode and skips only that edge in permissive mode. Key endpoints are analysed at execution; id endpoints naming no entity keep their preflight analysis. | Refines `req-grid-import-grift-dangling-1`. `tap_grid/tests/test_grift_edge_endpoints.py::TestUnresolved`. |
| req-grid-import-grift-edge-endpoints-7 | A Skip Is Recorded In Its Batch | Implemented | Every edge a permissive batch skipped for an unresolved endpoint has one `skip` `BatchEvent` of that batch, written inside the batch's own transaction, carrying the edge type, the endpoint, its type and key (or ref or id), and the reason; its `entity_id` is the edge's provisional id. A batch that fails writes no skip event; its result lists each unresolved endpoint as an issue. A test covers a permissive skip followed by an execution-time failure in the same batch: nothing is written, and the skip appears only in the result. | Inside the batch transaction (ruled 2026-10-02). `tap_grid/batch.py::record_skip_event`; `tap_grid/tests/test_grift_edge_endpoints.py::TestUnresolved`. |
| req-grid-import-grift-edge-endpoints-8 | Skips Are Surfaced | Implemented | The import result lists every skip with its event id, and the collector run record references them. | The run record lists at most 100 by event id, with the exact count (`tap_cares/collectors/base.py`, `GRIFT_EDGES_SKIPPED`). `tap_grid/tests/test_grift_edge_endpoints.py::TestTheRunRecord`. |
| req-grid-import-grift-edge-endpoints-9 | Resolution Is A Read | Implemented | Before resolving any key endpoint the importer authorises `grid.read` in the import's scope; an actor without it is refused with nothing written and no id disclosed. | Node refs: `req-grid-import-grift-identity-5`. `tap_grid/tests/test_grift_edge_endpoints.py::TestResolutionIsARead`. |


## Edge Removal By Identity
----
RID: `req-grid-import-grift-edge-removal`

Status: `Implemented`

`deletes.edges` targets today name an edge by its `entity_id` (`req-grid-import-grift-removals`, `req-grift-import-deletes`). A collector that no longer knows the id of an edge it wants ended (an id it never held, because the edge was found by identity) cannot say so. This requirement lets a `deletes.edges` target name the edge by its **identity** instead. The build is Issue# 915 - tap.

#### Status Details
Implemented (Issue# 915 - tap): the shape is `GriftEdgeRemovalByIdentity` in `grift-document.schema.json`, checked at preflight by `tap_grid/grift/importer.py::_parse_identity_removal` and resolved at execution by `::_resolve_removal_identities` through the read verb `tap_grid/services::find_edge_by_identity`. Tests: `tap_grid/tests/test_grift_edge_removal.py`.

#### Implementation
**Shape.** A `deletes.edges` target carries either `entity_id` (as today) or an identity form, never both:

```json
{
  "edge_type": "DEPENDS_ON",
  "from": { "entity_type": "package", "key": { "purl": "pkg:npm/left-pad@1.3.0" } },
  "to": { "entity_id": "01962ebd-f9d4-7f8a-9b4e-0e4f4d2dc102" },
  "discriminators": { "scope": "build" },
  "reason": "No longer declared in the manifest."
}
```

`from` and `to` take an endpoint in the id form (`{ "entity_id" }`) or the key form of `req-grid-import-grift-edge-endpoints` (`{ "entity_type", "key" }`, resolved against this batch's nodes, then the live grid); there is no ref form. `discriminators` maps each declared discriminator path to its value and is present exactly when the type declares any; a discriminator the type does not declare is a schema failure. The target carries no `entity_type`: it can only name an edge.

**Only a plain identity can be named.** The type must declare discriminators (an empty list included). A keyless type has no identity to name (deleting one of several identical edges is parked with keyless duplicates, `req-grid-edge-identity`), and an undeclared type has none yet; a target naming either is refused at preflight as `removal_identity_unkeyed`, as an endpoint key naming an unkeyed node type is.

**Meaning.** A key-addressed delete ends **whichever live relationship matches at the moment the batch executes**. It is not bound to the edge that existed when the sender last looked: if that edge was retired and the relationship returned with a new id, the delete ends the new one. "Missing" means no live match, and `deletes.on_missing` governs it. A tombstoned edge never matches, so `on_tombstoned` does not apply to this form. More than one live match is an ambiguity error that aborts the batch. The edge is ended by the existing `delete_edge_by_entity` verb, in the same `write_batch` call and in the same position as an id-addressed delete (`req-grid-import-grift-removals`).

**Purges stay id-addressed.** Hard deletion names an id; there is no key-addressed purge.

**Resolution is a read.** Importing (`grid.import_grift`) and writing (`grid.write`) are not reading (`grid.read`), so the importer authorises `grid.read` in the import's scope before it resolves an identity-addressed target, as for endpoints (`req-grid-import-grift-edge-endpoints-9`); a delete also needs `grid.delete`, which the importer already authorises for a `deletes` section.

**The same lock.** Resolving an identity-addressed target takes the identity lock of `req-grid-edge-identity-4` before it reads the grid, so a delete by identity and a concurrent write of the same relationship serialise.

**No version.** `entity_expected_version` is not accepted on an identity-addressed target: the sender addresses a relationship, and the row whose version it would name is not known to it until the match is made.

**Duplicates.** Two targets that resolve to one live edge are `duplicate_removal_target`, whichever forms named it. An edge the same document also upserts, by id or by identity, is `entity_id_in_upsert_and_removal`; the check is re-applied to the resolved id, as it is for ref nodes (Issue# 606 - tap), and like theirs it is batch-local: a later batch of the same file meets an edge an earlier batch ended as no live match. Every refused target of a batch is listed before the batch fails.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-edge-removal-1 | Id Or Identity, Never Both | Implemented | A `deletes.edges` target carries `entity_id` or the identity form (`edge_type`, `from`, `to`, and `discriminators` where declared); both, or neither, is a schema failure. Only `deletes.edges` accepts the identity form; `purges` and `deletes.nodes` do not. | A `oneOf` in `GriftDeletesSection.edges`. `tap_grid/tests/test_grift_edge_removal.py::TestTheShape`. |
| req-grid-import-grift-edge-removal-2 | Ends The Live Match | Implemented | An identity-addressed delete ends the live edge matching at execution time and no other; "missing" means no live match and follows `deletes.on_missing`. | `on_tombstoned` does not apply. An endpoint key that names no live node is missing too. `::TestTheLiveMatch`. |
| req-grid-import-grift-edge-removal-3 | Replay After A Return Ends The New Edge | Implemented | Delete an edge by identity, let the relationship return as a new edge, then replay the same delete: the new edge ends. | The 2026-10-02 ruling, as a test: `::TestReplay`. |
| req-grid-import-grift-edge-removal-4 | Ambiguity Aborts | Implemented | More than one live match aborts the batch and names every candidate id. | `identity_ambiguous`. `::TestAmbiguity`. |
| req-grid-import-grift-edge-removal-5 | An Incomplete Identity Is Refused | Implemented | A target missing a declared discriminator, or carrying an empty, null or undeclared one, is refused with nothing written, by the rule of `req-grid-edge-identity-8`. | Preflight: `incomplete_edge_key`, or `schema_validation_failed` for an undeclared one; a keyless or undeclared type is `removal_identity_unkeyed`. `::TestAnIncompleteIdentity`. |
| req-grid-import-grift-edge-removal-6 | Duplicates Resolve To One Edge | Implemented | Two targets resolving to one live edge are `duplicate_removal_target`; an edge both upserted and removed in one document is `entity_id_in_upsert_and_removal`, checked on the resolved id. | Within the batch. `::TestDuplicates`. |
| req-grid-import-grift-edge-removal-7 | No Expected Version | Implemented | `entity_expected_version` on an identity-addressed target is a schema failure. | `::TestTheShape`. |
| req-grid-import-grift-edge-removal-8 | Resolution Is A Read | Implemented | Before resolving any identity-addressed target the importer authorises `grid.read` in the import's scope, in addition to the `grid.delete` a `deletes` section already requires. | The verb is read-gated too. `::TestResolutionIsARead`. |


## Set-Based Resolution
----
RID: `req-grid-import-grift-setresolve`

Status: `Implemented`

Before a batch writes anything, the importer resolves what the batch names:
- `resolve_identity` for every ref node (`req-grid-import-grift-identity-3`);
- `resolve_edge_identity` for every ref edge (`req-grid-edge-identity`);
- `find_by_natural_key` for every endpoint named by key (`req-grid-import-grift-edge-endpoints`);
- an `Entity` existence check for every node operation.

Each lookup was a gated service call, so each one also checked the caller's capability, and each check is a database query. On the Issue# 1443 - tap load these lookups were about a third of the import's time, and the capability checks alone were most of that. This requirement makes each kind of lookup one call per batch, authorised once per capability, and the existence check one query. Each object is still answered by its per-object verb's own body. A single-statement set search, one query per entity type, was built and then backlogged as Issue# 1449 - tap (make-it-fast Q103a, 2026-11-30): it was a second implementation of the natural-key search, and review kept finding places where the two disagreed.

#### Status Details

Implemented (make-it-fast, 2026-11-30), down-scoped from build step 1 of `req-grid-service-batch-setbased` (make-it-fast Q103a). Proposed by make-it-fast, Q91a, 2026-11-29. The batched verbs are `resolve_identities`, `find_by_natural_keys`, `resolve_edge_identities` and `existing_entity_ids` in `tap_grid/services`. The identity lock statement is in `tap_grid/set_lookup.py`. Tests: `tap_grid/tests/test_grift_setresolve.py`. The core benchmark is `manage.py grift_bench`. Rule 1's single-statement search is Issue# 1449 - tap.

#### Implementation

1. Each per-object lookup gets a batched twin in the service layer, beside the per-object verb and gated on the same capabilities: `resolve_identities`, `resolve_edge_identities`, `find_by_natural_keys` and `existing_entity_ids`. The first three take every object of one batch and answer each one, in order, through the per-object verb's own body (`_resolve_identity`, `_resolve_edge_identity`, `_find_by_natural_key`). So each object gets exactly what the per-object verb would have returned, the found id, nothing, or every candidate on ambiguity, or the exception it would have raised, returned as a value. There is one search implementation. `existing_entity_ids` is not a search: like the per-object `Entity.objects.filter(pk=…).exists()` it replaces, it recognises an id whether its row is live or tombstoned, in one query per chunk under the backend's bind-parameter bound. So an explicit id naming a tombstone still reaches the tombstone refusal, and never selects a create or reports an OCC conflict with `actual_entity_version=null`.
2. The importer calls the batched verb once per kind per batch, in the order it ran the per-object lookups: ref nodes, then key endpoints, then ref edges, then existence. It then applies the results in the batch's object order. So the first failure it reports, and its path, are the ones the per-object order would have reported.
3. Each batched verb authorises once per call. That is still once per batch that has a lookup of that kind, as `req-grid-import-grift-identity-5` and `req-grid-import-grift-edge-endpoints-9` already require. The per-object bodies inside it are not re-checked. This is explicit, per call: no authorisation state outlives the call, so the stateless backstop (`req-tap-auth-policy-8`) is unchanged. It is the per-batch authorisation `req-grid-service-batch-setbased` rule 5 sets out (ruled 2026-11-29, make-it-fast Q92b).
4. The identity locks a batch needs are taken once, sorted, one statement for node keys and one for edge keys (`req-grid-service-batch-setbased` rule 7): `_take_identity_locks` takes them first and sorted. The lock is the identity lock of `req-grid-entity-identity-lock`: a row claim per key through `claim_identity_keys`, taken in that one statement (Issue# 1348 - tap; it replaced one advisory lock per key). The per-object bodies claim their own key again, which returns at once because a claim is re-entrant within a transaction.
5. Nothing else changes:
   - the duplicate and upsert-versus-removal re-checks against resolved ids (Issue# 602 - tap, Issue# 606 - tap);
   - the identity-undeclared and ambiguity failures, and the application-class Flaw an ambiguity reports;
   - batch-first resolution of key endpoints;
   - dangling-edge handling and `skip` events.

   They run on the batched results as they ran on the per-object ones.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-setresolve-1 | One Authorization Per Call | Implemented | A batched verb checks each of its capabilities once per call, whether it answers 10 objects or 1,000. | The single-statement set search this ACID first described is backlogged as Issue# 1449 - tap (make-it-fast Q103a). |
| req-grid-import-grift-setresolve-2 | Same Ids, Same Failures | Implemented | For every case the identity, edge identity and endpoint suites cover, plus a tombstoned row that matches a search (not found) and an explicit id naming a tombstone, with and without `entity_expected_version` (exists, refused as today), the batched verbs return the ids the per-object verbs return. They also fail the batch with the same code at the same path: found, not found, ambiguous, undeclared, two refs as one object, ref against explicit id, ref against removal target. | Run as a differential test over both. |
| req-grid-import-grift-setresolve-3 | One Read Authorization Per Kind | Implemented | A batch with ref nodes, key endpoints or ref edges authorizes `grid.read` once per kind of lookup. An actor without it is refused with nothing written and no id disclosed, as `-identity-5` requires. | |
| req-grid-import-grift-setresolve-4 | Per-Object Verbs Unchanged | Implemented | `resolve_identity`, `resolve_edge_identity` and `find_by_natural_key` keep their signatures and behaviour for every other caller. | |


## Import-Side Provenance
----
RID: `req-grid-import-grift-provenance`

Status: `Implemented`

GRIFT carries originating identities and batch metadata, but import-side provenance is owned by the importing grid.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-provenance-1 | Import-side provenance recorded | Implemented | The importing grid records its own provenance for each imported batch, distinct from the document's originating metadata. | |

### Rules

- the importing grid records its own actor, history, and batch-side effects locally
- serialized batch actor identity is omitted in v0 and must not be required for import
- local patching or upsert behavior is tracked in the importing grid's own history systems
- GRIFT v0 does not replay foreign history or FLIP state

### Batch Description JSON

The importer should record importer metadata in the local batch `description_json` using the existing TAP structured-description wrapper:

```json
{
  "format": "tap.grift.import.v0",
  "data": {
    "importer": "grift",
    "grift_version": "1",
    "import_mode": "upsert",
    "dangling_edge_mode": "permissive",
    "imported_at": "2026-04-06T16:00:00Z",
    "source_batch_entity_id": "01962ebd-f9d4-7f8a-9b4e-0e4f4d2dc001"
  }
}
```

Rules:

- importer metadata uses `format == "tap.grift.import.v0"`
- if the incoming batch already carries `description_json` with a format other than `tap.grift.import.v0`, the importer preserves the caller's `format` string verbatim at the top level and nests importer metadata under the reserved key `data._tap_grift_import` to avoid collision with caller-owned data keys
- if the imported batch metadata already uses `format == "tap.grift.import.v0"`, the importer may overwrite that format block with the new local import metadata rather than nesting ambiguous duplicate copies
- if the incoming batch carries no `description_json`, has an empty one, or has a malformed shape, the importer emits `{"format": "tap.grift.import.v0", "data": <importer metadata>}`
- the reserved key `_tap_grift_import` inside `description_json.data` is owned by the importer; callers must not use it for their own content
- source batch timestamps from the GRIFT payload must be preserved in importer metadata rather than treated as the local batch creation timestamps
- local batch lifecycle timestamps remain local infrastructure timestamps owned by the importing grid
- when present in the GRIFT batch payload or batch envelope, source batch timestamps must be copied into the importer metadata block (either flat at `description_json.data` when the importer owns the whole block, or nested at `description_json.data._tap_grift_import` when preserving a caller format) under source-prefixed keys
- the importer must not assign GRIFT-provided source batch timestamps to the local `Batch.started_at` or `Batch.closed_at` fields

Recommended preserved source timestamp keys:

- `source_started_at`
- `source_closed_at`
- `source_created_at`
- `source_updated_at`

## The Run's Dimension Stamp
----
RID: `req-grid-import-grift-run-stamp`

Status: `In Development`

A CARES run may carry a dimension stamp: a map of dimension to value that its run configuration sets (`req-tap-cares-runconfig-stamp-dimensions` in `tap_cares/specs/spec-tap-cares-run-configuration.md`, which owns what the stamp is, who may set it and why). The importer applies it. This section says how.

**Rules.**

1. **Core sets it, on the write scope.** The stamp is given to the run's write scope (`run_write_scope`, `tap_grid/write_identity.py`) when the CARES runner enters it, beside the run's write identity (`req-grift-yield` rule 1 in `spec-grift-v0.md`). The importer reads it from the scope. It is not part of the write identity, which is recorded and compared unchanged. Entering the scope again for the same run with a different stamp is refused, as another run's identity is.
2. **No document member.** A GRIFT document has no member that sets, changes or turns off the stamp. A sender that wants a label on what it writes puts the dimension on its entities.
3. **Outside a run, nothing.** An import with no run write scope stamps nothing and reports none of the issues below. An import inside a scope whose stamp is empty writes no stamp member and raises neither overwrite issue, and it still reports a dropped key that stayed (rule 8): a stamp cleared to empty is how its last key is dropped.
4. **When it is merged.** After the upgrade and before the preflight, so validation, the live-dimension declaration, identity keys, locks and the write all read the stamped envelope. A preflight-only import takes the same step.
5. **What is stamped.** Each stamp member is set in `entity.dimensions` of every node and edge record that carries an entity envelope: the batch's `nodes` and `edges`, and the `nodes` and `edges` of `inserts`, `updates` and `replaces`. A record in one of those lists that is named by a batch-local `ref` is written, so it is stamped; a reference that only resolves an entity is an edge's endpoint, never a record of those lists. Not stamped: a reference that only resolves an entity, a `remove` list, `deletes` and `purges` targets, a `retirement` block, and the batch node.
6. **The stamp wins the merge.** An envelope that already carries a stamped key with a different value takes the stamp's value. That settles what the record sends; what is stored afterwards is rule 7's. The record's batch event records the replaced value with its key, one entry per record.
7. **A stamped key is an ordinary key after the merge.** It is owned, yielded, kept and removed by the rules every dimension key follows (nested FLIP rule 12; `req-grift-partial-update`), under the run's write identity. So a record that yields to another source (`on_other_source: yield`) leaves that source's value of a stamped key stored, as it leaves any other key, and the yield is reported as a yield is. A stamped dimension that is part of a type's identity key takes part in the key, so a stamp that drops or changes it makes the next record match a different entity; the entity matched before is not written and keeps what it held.
8. **Three issues, none of them an error.** Each goes in `warnings`, fails no batch and changes no count of what was written. A stored value and the source that owns it are a read of the grid. When the import's caller does not hold `grid.read`, the importer reads no stored value for the stamp: `stamp_overwrote_other_source` is not raised, and `stamp_key_kept_by_owner` is raised only for a key the record itself still sends. `stamp_overrode_component` comes from the document alone and is raised as always. Nothing is refused for the missing capability.
   - `stamp_overrode_component`, level `warn`: the envelope carried a stamped key with a different value (rule 6).
   - `stamp_overwrote_other_source`, level `warn`: the stored entity held a stamped key with a different value whose FLIP entry names a batch of another source, and the write replaced it. It is raised only when the stored value is replaced: a record that left the other source's value in place under rule 7 raises none. An equal value raises nothing and the entry stays the other source's.
   - `stamp_key_kept_by_owner`, level `info`: a key dropped from the stamp is still stored on an entity the import wrote, because the record sent it or its entry belongs to another source. A dropped key is one in the `stamp_dimensions` that the `run_configuration` metadata of the configuration's most recent batch under an earlier revision records, and not in the stamp now. The CARES runner, which owns that metadata key, works the dropped keys out when it enters the scope and gives them to the scope beside the stamp; the importer reads them from the scope, reads no batch metadata for it, and no other record of an earlier stamp is kept.
9. **Aggregated per batch.** One issue per batch per code, key, replaced value, new value and other owner. Its `data` holds `key`, `old`, `new`, `other_owner` (a write identity, or `null`) and `count`, the number of records it covers. No sample of records is kept and nothing caps the count. `entity_id` is `null` and `path` is the batch's.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-run-stamp-1 | Stamped From The Scope | In Development | An import inside a run write scope that holds a stamp sets every stamp member in the envelope of every node and edge record in `nodes`, `edges` and the `nodes` and `edges` of `inserts`, `updates` and `replaces`. A record that does not yield to another source is stored with them; one that yields leaves the other source's value of a stamped key stored (rule 7). The same document imported outside a run write scope is written without them and reports no stamp issue. Inside a scope with an empty stamp it is written without them and reports neither overwrite issue; a dropped key that stayed is still reported (ACID 6). | Rules 1, 3, 5 |
| req-grid-import-grift-run-stamp-2 | Not Stamped | In Development | After such an import, a reference that only resolved an entity, a removal target and the batch node carry no stamp member. | Rule 5 |
| req-grid-import-grift-run-stamp-3 | Merged Before Validation | In Development | Validation and identity read the stamped envelope: a stamp member the envelope rules refuse is refused as the same member sent by the component would be, and a type whose identity key includes a stamped dimension is matched on the stamped value. | Rules 4, 7 |
| req-grid-import-grift-run-stamp-4 | Overrides Are Reported | In Development | An envelope carrying a stamped key with another value takes the stamp's value, and a record that does not yield to another source is stored with it. Its batch event records the replaced value, and the result's `warnings` hold one `stamp_overrode_component` issue at level `warn` for the batch with the count of such records. | Rules 6, 8, 9 |
| req-grid-import-grift-run-stamp-5 | Another Source's Value | In Development | A stamp that replaces a different stored value another source owns reports `stamp_overwrote_other_source` at level `warn`, naming that source in `data.other_owner`. An equal stored value another source owns reports nothing and keeps its entry. A record that yields to another source leaves that source's value stored and reports no `stamp_overwrote_other_source`. | Rules 7, 8 |
| req-grid-import-grift-run-stamp-6 | A Dropped Key That Stays | In Development | Inside a scope that was given a dropped key, an import that leaves that key stored on an entity it wrote, because the record sent the key or its entry belongs to another source, reports `stamp_key_kept_by_owner` at level `info`, whether the scope's stamp is empty or not. An `updates` record of the same source that omits the key keeps it, as it keeps any key it does not carry, and reports nothing. A scope given no dropped key reports none. | Rules 3, 8 |
| req-grid-import-grift-run-stamp-7 | Never A Failure | In Development | An import that reports any of the three issues has `success` true, writes every record, and rolls back no batch for them. | Rule 8 |

## Import Results
----
RID: `req-grid-import-grift-results`

Status: `Implemented`

The importer should return a structured result describing what happened.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-results-1 | Structured result | Implemented | The importer returns imported, skipped, and error collections with per-batch counts. | |

### Result Shape

At minimum the result should include:

- `success`: overall boolean
- `grift_version`: file version string
- `import_mode`: importer mode string
- `dangling_edge_mode`: importer dangling-edge mode string
- `reference_time`: RFC 3339 UTC datetime string
- `counts`: aggregate counts object
- `imported_batches`: array
- `skipped_batches`: array
- `errors`: array
- `warnings`: array

### Issue Object

`errors` and `warnings` share one issue object shape.

Every issue object should include:

- `code`: stable machine-readable code
- `message`: human-readable message
- `phase`: one of `parse`, `schema`, `validation`, `preflight`, `execution`
- `path`: simple JSONPath string
- `entity_id`: UUID string or `null`
- `batch_entity_id`: UUID string or `null`
- `entity_type`: string or `null`
- `operation`: string or `null`

Optional edge context when relevant:

- `from_entity_id`
- `to_entity_id`
- `edge_entity_id`

Optional on any issue:

- `level`: `warn` or `info`. It says how much a reader should make of an issue that is in `warnings`. An issue without one is read as `warn`. It does not decide whether an issue is an error: the code does.
- `data`: an object of the issue's own values, for a code whose reader needs them without parsing the message (`req-grid-import-grift-run-stamp` rule 9). `null` or absent on every other code.

Rules:

- every non-file-level issue should include an `entity_id` when the affected object can be identified
- every issue must include a `path`
- file-level issues use `path == "$"` and `entity_id == null`
- one issue is emitted per violated field, not one giant grouped object per entity
- the run-stamp issues are the exception: each is one issue per batch with a count (`req-grid-import-grift-run-stamp` rule 9)
- the `str | bytes` arm never raises: every decoder failure is a `parse`-phase issue in `errors` (`req-grid-import-grift-preflight-3`)

### Batch Summary Object

Each entry in `imported_batches` should include:

- `batch_entity_id`
- `path`
- `nodes_imported`
- `edges_imported`
- `edges_skipped`
- `errors_count`
- `warnings_count`

Each entry in `skipped_batches` should include:

- `batch_entity_id`
- `path`
- `reason`

### Counts Object

Recommended aggregate counts:

- `batches_imported`
- `batches_skipped`
- `nodes_imported`
- `edges_imported`
- `edges_skipped`
- `errors`
- `warnings`

### Error Code Taxonomy

v0 should define stable codes for common importer outcomes, including:

- `invalid_json` — the decoder could not read the text or bytes (syntax, encoding, digit limit, nesting)
- `duplicate_json_key` — an object repeated a key (`req-grid-import-grift-preflight-3`)
- `non_finite_number` — `NaN`, `Infinity`, `-Infinity` or a literal overflowing to infinity
- `unsupported_grift_version` — `metadata.grift_version` is not a format this importer reads (`req-grid-import-grift-preflight-4`)
- `version_unstated`, `version_newer`, `version_too_old`, `version_break`, `version_no_link`, `record_refused_by_upgrade`, `upgrade_step_failed` — what a document's stated versions refuse, before validation (`req-grid-entity-model-version` rules 20, 23 and 24 in `spec-grid-entity.md`). `field_dropped_by_upgrade` is the warning for a field a step dropped (rule 25)
- `run_stamp_refused` — returned by a run's `after_upgrade` step, not raised by the importer itself: a node of a `RunMinted` type names a `tap_run_id` that is not the submitting run's id, and the whole document is refused before validation (`req-tap-cares-run-id-7` in `tap_cares/specs/spec-tap-cares-run.md`)
- `write_once_refused` — a record would change a field its type declares as written once (`tap_grid.write_once`), or the type's own hooks return a different value from the one submitted. Decided over the whole document after the preflight and before any batch runs (phase `preflight`, path of the field), and again for each row as it persists (phase `execution`, refusing that row's batch). Core's one such field is the run stamp (`req-tap-cares-run-id-10`, `-13`, `-18`).
- `model_version_pending` — the document carries a type whose class declares a greater version than this grid's rows are at; nothing is imported until migrations are applied (`req-grid-entity-model-version` rule 4)
- `schema_validation_failed`
- `duplicate_entity_id`
- `duplicate_batch_id`
- `unknown_entity_type`
- `payload_validation_failed`
- `timestamp_in_future`
- `timestamp_order_invalid`
- `collection_time_not_recorded`, `collection_time_older_read`, `collection_time_out_of_order` — warnings, never errors, about a collection window a document states (`req-grift-collection-window` rules 9 and 10 in `spec-grift-v0.md`; `req-grid-entity-collection-time` rules 5 to 7 in `spec-grid-entity.md`): a window not recorded and the row's pair left empty, an older read arriving late that moved the pair, and a window out of order with the event time or the time of the write. None refuses the document. Proposed: the write operation raises all three today, and the import result does not yet carry them
- `stamp_overrode_component`, `stamp_overwrote_other_source`, `stamp_key_kept_by_owner` — warnings, never errors, about a run's dimension stamp (`req-grid-import-grift-run-stamp`)
- `batch_identity_mismatch` — a refusal: a write that joins an existing batch, or a force re-import that re-executes one, resolves to a write identity other than the one core recorded when it opened the batch; nothing is written (`req-grift-yield` rule 1 in `spec-grift-v0.md`). Proposed, not built
- `tracked_field_whole_remove_under_yield` — a refusal: an `updates` record under `on_other_source: yield` lists a field tracked per key as a whole in `remove`; the remedy named is per-key paths (`req-grift-partial-update` rule 10 in `spec-grift-v0.md`). Proposed, not built
- `tracked_field_whole_null_refused` — a refusal: a record in `nodes`, `updates` or `replaces` sends a field tracked per key as a whole `null`, under either `on_other_source`, nullable or not; the remedy named is a `null` per key, or `remove` of the field in `updates` under `overwrite` (`req-grift-partial-update` rule 10 in `spec-grift-v0.md`). Proposed, not built
- `entity_type_mismatch`
- `dangling_edge`
- `batch_already_imported`
- `execution_failed`

### Result Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "urn:tap:grift-import:v0:result",
  "type": "object",
  "additionalProperties": false,
  "required": [
    "success",
    "grift_version",
    "import_mode",
    "dangling_edge_mode",
    "reference_time",
    "counts",
    "imported_batches",
    "skipped_batches",
    "errors",
    "warnings"
  ],
  "properties": {
    "success": {
      "type": "boolean"
    },
    "grift_version": {
      "type": "string",
      "minLength": 1
    },
    "import_mode": {
      "type": "string",
      "minLength": 1
    },
    "dangling_edge_mode": {
      "type": "string",
      "enum": ["strict", "permissive"]
    },
    "reference_time": {
      "type": "string",
      "format": "date-time"
    },
    "counts": {
      "$ref": "#/$defs/Counts"
    },
    "imported_batches": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/ImportedBatch"
      }
    },
    "skipped_batches": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/SkippedBatch"
      }
    },
    "errors": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/Issue"
      }
    },
    "warnings": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/Issue"
      }
    }
  },
  "$defs": {
    "Counts": {
      "type": "object",
      "additionalProperties": false,
      "required": [
        "batches_imported",
        "batches_skipped",
        "nodes_imported",
        "edges_imported",
        "edges_skipped",
        "errors",
        "warnings"
      ],
      "properties": {
        "batches_imported": {"type": "integer", "minimum": 0},
        "batches_skipped": {"type": "integer", "minimum": 0},
        "nodes_imported": {"type": "integer", "minimum": 0},
        "edges_imported": {"type": "integer", "minimum": 0},
        "edges_skipped": {"type": "integer", "minimum": 0},
        "errors": {"type": "integer", "minimum": 0},
        "warnings": {"type": "integer", "minimum": 0}
      }
    },
    "Issue": {
      "type": "object",
      "additionalProperties": false,
      "required": [
        "code",
        "message",
        "phase",
        "path",
        "entity_id",
        "batch_entity_id",
        "entity_type",
        "operation"
      ],
      "properties": {
        "code": {
          "type": "string",
          "minLength": 1
        },
        "message": {
          "type": "string",
          "minLength": 1
        },
        "phase": {
          "type": "string",
          "enum": ["parse", "schema", "validation", "preflight", "execution"]
        },
        "path": {
          "type": "string",
          "minLength": 1
        },
        "entity_id": {
          "oneOf": [
            {"type": "null"},
            {"type": "string", "format": "uuid"}
          ]
        },
        "batch_entity_id": {
          "oneOf": [
            {"type": "null"},
            {"type": "string", "format": "uuid"}
          ]
        },
        "entity_type": {
          "oneOf": [
            {"type": "null"},
            {"type": "string", "minLength": 1}
          ]
        },
        "operation": {
          "oneOf": [
            {"type": "null"},
            {"type": "string", "minLength": 1}
          ]
        },
        "from_entity_id": {
          "type": "string",
          "format": "uuid"
        },
        "to_entity_id": {
          "type": "string",
          "format": "uuid"
        },
        "edge_entity_id": {
          "type": "string",
          "format": "uuid"
        },
        "level": {
          "type": "string",
          "enum": ["warn", "info"]
        },
        "data": {
          "oneOf": [
            {"type": "null"},
            {"type": "object"}
          ]
        }
      }
    },
    "ImportedBatch": {
      "type": "object",
      "additionalProperties": false,
      "required": [
        "batch_entity_id",
        "path",
        "nodes_imported",
        "edges_imported",
        "edges_skipped",
        "errors_count",
        "warnings_count"
      ],
      "properties": {
        "batch_entity_id": {"type": "string", "format": "uuid"},
        "path": {"type": "string", "minLength": 1},
        "nodes_imported": {"type": "integer", "minimum": 0},
        "edges_imported": {"type": "integer", "minimum": 0},
        "edges_skipped": {"type": "integer", "minimum": 0},
        "errors_count": {"type": "integer", "minimum": 0},
        "warnings_count": {"type": "integer", "minimum": 0}
      }
    },
    "SkippedBatch": {
      "type": "object",
      "additionalProperties": false,
      "required": ["batch_entity_id", "path", "reason"],
      "properties": {
        "batch_entity_id": {"type": "string", "format": "uuid"},
        "path": {"type": "string", "minLength": 1},
        "reason": {"type": "string", "minLength": 1}
      }
    }
  }
}
```

## Capabilities A Document Requires
----
RID: `req-grid-import-grift-required-capabilities`

Status: `Implemented`

The importer asks for a capability only when a batch needs it. A caller that must answer "may this caller import this document" before anything is written, such as an agent tool, needs the same answer ahead of the import. One function gives it, so no caller keeps its own copy of the rule.

#### Status Details
Built: `grift_required_capabilities` in `tap_grid/grift/importer.py`. Owner rulings 2026-12-28: Q353 (agent submission of a GRIFT document), Q358 (removals ride the document and the service layer decides). The registry rule this serves is `req-tap-ai-tool-may-require` in `tap_ai/specs/spec-tap-ai-v0.md`, ruled 2026-12-28 (Q361).

The importer asks for these, all in the import's scope. The table was corrected when the function was built (2026-12-29): the first version, written from reading the code, missed the two backstops and three of the `grid.read` cases. The `-2` test records what a real import is asked and is what keeps the table honest.

| Capability | When |
| --- | --- |
| `grid.import_grift` | Always, at the top of `grift_import`. |
| `grid.read` | Always: the preflight reads the grid (whether a batch already exists), and the read backstop asks `grid.read` of every actor. `grid.import_grift` does not cover it. Also asked explicitly where a batch resolves a ref node (`req-grid-import-grift-identity-5`), a ref-addressed edge or an edge of a keyless type, a key endpoint (`req-grid-import-grift-edge-endpoints-9`), an identity-addressed removal (`req-grid-import-grift-edge-removal-8`) or an authority claim. |
| `grid.write` | Always: every batch commits through the batch writer, whose backstop asks `grid.write` of every actor. `grid.import_grift` does not cover it. |
| `grid.delete` | A batch has executable `deletes` targets, or carries `retirement` blocks (`req-grid-import-grift-retired-1`). |
| `grid.purge` | A `purges` section executes: the service purge verbs' own gate, reached only where `DEBUG` is true. |

#### Implementation
1. `tap_grid.grift` exposes one read-only function that takes a parsed GRIFT document and returns the set of capabilities importing it will ask for, beyond `grid.import_grift`.
2. It derives the set from the document alone, from the same parsed structures the importer uses, and reads no grid row. A document that fails to parse or fails the schema has no answer: the function reports the preflight issues instead.
3. It may name a capability the import turns out not to need (a `deletes` target that is skipped by `on_missing`), and never omits one the import asks for. Declared targets decide, not outcomes, the same rule as the purge gate (`req-grid-import-grift-removal-preflight`, "Purge Gate").
4. It authorizes nothing and is no gate. The importer's own checks stand unchanged, and are what holds if a caller skips this function.
5. It does not change the purge gate: a document with a declared purge target is refused at preflight where `DEBUG` is false, whoever asks.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-required-capabilities-1 | Names What The Import Asks For | Implemented | For every document the function returns `grid.read` and `grid.write`, and for a document with only node and edge upserts by `entity_id` exactly those; with a `deletes` target or a `retirement` block it includes `grid.delete`; with a `purges` target it includes `grid.purge`. | Corrected 2026-12-29 when built: the first wording said an upsert-only document needs nothing and that `grid.read` depends on content. Every import is asked for both (table above). |
| req-grid-import-grift-required-capabilities-2 | Never Less Than The Importer | Implemented | For each document shape above, a test imports the document as an actor holding every capability and records each capability `tap_auth.policy` authorizes; every one is `grid.import_grift` or in the function's answer. | The same method as `req-tap-ai-tool-capabilities-2`. |
| req-grid-import-grift-required-capabilities-3 | Reads No Row, Writes Nothing | Implemented | The function runs with no database query. | |

## Preflight Without Import
----
RID: `req-grid-import-grift-preflight-only`

Status: `Implemented`

A sender wants to know whether a document would be accepted before sending it for real. The importer already completes a full-file preflight before any mutation (`req-grid-import-grift-preflight`); this makes that pass callable on its own.

#### Status Details
Built 2026-12-29: `grift_preflight` in `tap_grid/grift/importer.py`. Owner ruling 2026-12-28, Q353. `validate_grift_document` is public and checks the schema only. The preflight reads the grid, so its actor needs `grid.read` as well as `grid.import_grift`, as an import's does (`req-grid-import-grift-required-capabilities`).

#### Implementation
1. `tap_grid.grift` exposes a public entry that runs the full-file preflight on a document, with the same `dangling_edge_mode` argument as the import and no default for it, and returns the preflight's issues in the import result's issue shape (`req-grid-import-grift-results`).
2. It writes nothing: no batch row, no event, no observation pointer.
3. It requires `grid.import_grift`, as the import does. Whatever the preflight reads from the grid is authorized as the preflight authorizes it in an import.
4. A clean answer is not a promise. The checks made inside a batch's transaction (target existence, tombstone state, expected versions, capabilities asked for per batch) are not part of it; the answer says so.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-preflight-only-1 | Same Issues As The Import's Preflight | Implemented | For a document that fails preflight, the entry returns the issues an import of the same document reports in phases `parse`, `schema`, `validation` and `preflight`. | |
| req-grid-import-grift-preflight-only-2 | Writes Nothing | Implemented | After the entry runs on a valid document, the grid holds no batch, entity or event it did not hold before. | |
| req-grid-import-grift-preflight-only-3 | Requires The Import Capability | Implemented | An actor without `grid.import_grift` is refused. | |

## A Refused Permission Has Its Own Code
----
RID: `req-grid-import-grift-permission-denied`

Status: `Implemented`

A capability the importer asks for inside a batch, and the actor or its token lacks, fails that batch. Before this was built, the failure was reported as `execution_failed` with the capability named only in the message text, and a caller could not tell a refused permission from a broken write without reading prose.

#### Status Details
Built 2026-12-29. Found 2026-12-28 while specifying `req-grid-import-grift-agent-tools`. The outcome does not change: the batch rolls back and nothing it described persists. Only the issue's code and fields change, and the test that pins today's code moves with the build.

#### Implementation
1. A `tap_auth` authorization refusal raised inside a batch's transaction is reported as one issue with code `permission_denied`, phase `execution`, at the batch path, with the batch's id.
2. The issue carries the capability refused, as a field and not only in the message, and the kind of refusal: `scope`, the actor holds it and the bearer token's scopes omit it, or `capability` for every other refusal: the actor does not hold it, or the refusal names no capability (a missing or inactive actor), where the capability field is null. A caller that must answer the two differently has both without reading prose. The two are optional fields of the import result's issue (`req-grid-import-grift-results`), named `capability` and `refusal_kind`, with no value on every other issue code, as the issue's other diagnostic fields are: a tool that returns the issue emits both keys as `null` there, and a caller tests the value, not the key's presence. The result shape, and any output schema a tool declares over it, admits them, so a result carrying this issue is never refused for its shape.
3. `permission_denied` is an error code: the batch rolls back, the batch row does not survive, and `success` is false, exactly as for `execution_failed` today.
4. Batches that committed before it stay committed (`req-grid-import-grift-batch`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-permission-denied-1 | Typed Refusal | Implemented | A batch with a `deletes` target, imported by an actor without `grid.delete`, reports one `permission_denied` issue whose capability field is `grid.delete`, and no `execution_failed` issue for it. | Replaces the `execution_failed` assertion of the delete-denied test. |
| req-grid-import-grift-permission-denied-2 | Outcome Unchanged | Implemented | In that import the target is not tombstoned, the batch row does not exist, and `success` is false. | |
| req-grid-import-grift-permission-denied-3 | The Kind Is Carried | Implemented | The same batch imported by an actor holding `grid.delete` under a bearer ceiling that omits it reports `permission_denied` with kind `scope`; imported by an actor without `grid.delete` it reports kind `capability`. | PR #2145 review round 1. |

## Agent Tools
----
RID: `req-grid-import-grift-agent-tools`

Status: `Implemented`

Two agent tools let an agent submit a GRIFT document to the grid, and check one first. `tap_grid` declares them and registers them with the `tap_ai` registry from its own `ready()` (`req-tap-ai-plugin-tools`). They hold no data logic: each calls one `tap_grid.grift` function as the caller.

#### Status Details
Built: `tap_grid/agent_tools.py`, registered from `tap_grid`'s `ready()`. Owner rulings 2026-12-28: Q353 (one synchronous document per call, a validate twin, the existing request body limit), Q354 (the caller's own capabilities decide, a bearer token's scopes cap them, on every credential kind), Q358 (one tool carries the whole document, removals included). Both tools are admitted by `grid.import_grift`, and that scope alone reaches neither: validate also requires `grid.read`, and submit also requires `grid.read` and `grid.write` (rule 4, `req-tap-auth-oauth-scopes-14`). Depends on `req-tap-ai-write-tools`, and on `req-tap-ai-tool-may-require` (Q361, which also places `grid.purge` among the capabilities only some documents need).

| Tool | Class | Calls |
| --- | --- | --- |
| `grid.grift.submit` | `write` | `grift_import` |
| `grid.grift.validate` | `read` | The preflight-only entry (`req-grid-import-grift-preflight-only`) |

#### Implementation
1. **Input**, both tools: `document`, one GRIFT document as a JSON object, and `dangling_edge_mode`, `strict` or `permissive`, required. Nothing else. `force_batches`, `sweep_strict` and `purge` (`req-grid-import-grift-force-reimport`) are not inputs.
2. **Output of `grid.grift.submit`** is the import result as `req-grid-import-grift-results` defines it: `success`, the modes, `reference_time`, `counts`, `imported_batches`, `skipped_batches`, `errors` and `warnings`. The tool derives nothing from it.
3. **Output of `grid.grift.validate`** is the preflight's issues and a statement that in-transaction checks were not run (`req-grid-import-grift-preflight-only` rule 4).
4. **Declared capabilities.** `grid.grift.submit` is admitted by `grid.import_grift`, requires `grid.read` and `grid.write` on every call, and declares `grid.delete` and `grid.purge` as capabilities only some documents need (`req-tap-ai-tool-may-require`). `grid.grift.validate` is admitted by `grid.import_grift` and requires `grid.read`. The `-2` test of `req-tap-ai-tool-capabilities` fixed these sets when the tools were built (2026-12-29): it found every import is asked for `grid.read` and `grid.write`, so they are required by every call and not left to the document. A token therefore needs three scopes to submit anything, and `grid.write` joins the scope vocabulary.
5. **The document is checked before anything is written.** `grid.grift.submit` asks `req-grid-import-grift-required-capabilities` what this document needs and authorizes each capability as the caller. A missing one refuses the whole call with the registry's typed refusal, and no batch runs. When that requirement has no answer, because the document does not parse, upgrade or pass the schema, the call is refused `invalid_input` carrying those issues and the import is not started: no batch runs without this check.
6. **A refusal the pre-check missed.** If a batch still reports `permission_denied` (`req-grid-import-grift-permission-denied`), what the tool answers depends on whether anything landed. With no batch landed, the tool raises the registry's typed refusal for the issue's kind, `capability_denied` or `insufficient_scope`, naming the capability, exactly as the pre-check would have. The `insufficient_scope` answer is given only for a capability the tool declares. A scope refusal of a capability outside the tool's declared set is a declaration defect and is answered `execution_failed`, as `req-tap-ai-tool-may-require` rule 6 says: the caller is never told to obtain a scope the tool does not declare. With a batch landed, the tool returns the import result, `success` false, with the landed batch ids and the `permission_denied` issue in it (`req-tap-ai-write-tools` rule 7): a result, never an error, so the record of the call names what was written. That issue is the importer's, returned unchanged (rule 2): it names the capability and the kind of refusal even when the capability is outside the tool's declared set. The two branches do not conflict. The rule that a caller is never told to obtain an undeclared scope governs the registry's refusal, which is what a client acts on to re-authorize; after a batch has landed the importer's permission issue is never turned into a registry refusal, so no step-up is offered and nothing tells the caller to obtain the scope. (The registry can still refuse such a call for another reason, a result over the size backstop, and that refusal carries the landed batch ids: `req-tap-ai-write-tools-7`.) The issue in the result reports what the importer refused. A capability outside the declared set appearing there is still a declaration defect, to be fixed in the declaration (rule 4).
7. **A document is not one transaction.** Each batch commits alone (`req-grid-import-grift-batch`). The tool's description and output say so; a result with a failed batch has `success` false and still names the batches that landed.
8. **The write is the caller's.** The import runs under the caller context the adapter bound, so the batch's actor is the human, a bearer token's scopes cap every check the import makes, and the batch carries the credential's provenance as any request's write does.
9. **Purges are unchanged.** A declared purge target is refused at preflight where `DEBUG` is false.
10. **Size.** A network adapter's request body limit bounds the document; the tools add no limit of their own. A larger submission is split into several calls by the sender.

#### Development
A separate tool for removals was considered and ruled out (Q358): removals are part of the format, and the service layer already refuses what the caller may not do. Declaring `grid.delete` as required by every call was ruled out with it: a caller that only adds would be refused. A job-backed asynchronous submission is not built; it waits on a measurement showing that real documents do not fit a request (Q353).

A retired entity is not restored by any service verb today, so a retirement an agent submits in error is not undone through these tools. `grid.delete` is its own scope, so an agent can be granted import without it.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-import-grift-agent-tools-1 | Submit Imports As The Caller | Implemented | `grid.grift.submit` called by a caller holding `grid.import_grift`, `grid.read` and `grid.write` with a valid document returns the import result; the batch exists on the grid and its actor is the caller's user. | |
| req-grid-import-grift-agent-tools-2 | Refused Whole Before Any Write | Implemented | A two-batch document whose second batch has a `deletes` target, submitted by a caller without `grid.delete`, is refused `capability_denied` naming `grid.delete`; neither batch exists afterwards. | |
| req-grid-import-grift-agent-tools-3 | A Token's Scopes Cap It | Implemented | The same document submitted with a bearer ceiling that omits `grid.delete`, by a human who holds it, is refused `insufficient_scope` naming `grid.delete`, and nothing is written; with a ceiling that omits `grid.import_grift` the tool is refused before it runs. | |
| req-grid-import-grift-agent-tools-4 | Add-Only Needs No Delete | Implemented | A document with only upserts by `entity_id` is imported for a caller holding `grid.import_grift`, `grid.read` and `grid.write` and not `grid.delete`. | |
| req-grid-import-grift-agent-tools-5 | Per-Batch Outcome Reported | Implemented | A two-batch document whose second batch fails in its transaction returns `success` false, the first batch in `imported_batches` and an error naming the second; the first batch is on the grid. | |
| req-grid-import-grift-agent-tools-9 | A Late Refusal After A Landed Batch Is A Result | Implemented | With the pre-check bypassed in a test, a two-batch document whose first batch lands and whose second is refused `grid.delete` returns a result with `success` false, the first batch's id and a `permission_denied` issue; with a one-batch document the tool raises `capability_denied` and nothing is written. | PR #2145 review round 1. |
| req-grid-import-grift-agent-tools-10 | An Undeclared Capability After A Landed Batch Is Reported, Not Offered | Implemented | With the pre-check bypassed and the tool's declaration narrowed in a test to omit `grid.delete`, a two-batch document whose first batch lands and whose second is refused `grid.delete` by the token's scopes returns a result with `success` false, the first batch's id and a `permission_denied` issue naming `grid.delete` with the scope kind; the tool raises no `insufficient_scope` and the answer carries no step-up. With a one-batch document under the same conditions the tool raises `execution_failed` and nothing is written. | PR #2145 review round 5. |
| req-grid-import-grift-agent-tools-6 | Validate Writes Nothing | Implemented | `grid.grift.validate` on a valid document returns no error and the grid is unchanged; on an invalid one it returns the preflight's issues. | |
| req-grid-import-grift-agent-tools-7 | Re-Import Knobs Absent | Implemented | An input carrying `force_batches`, `sweep_strict` or `purge` fails the tool's input schema. | |
| req-grid-import-grift-agent-tools-8 | Purge Refused Outside DEBUG | Implemented | With `DEBUG` false, a document with a purge target submitted by a caller holding every capability returns `grift_purge_refused_production` and writes nothing. | |
