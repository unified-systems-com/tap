# Grid Service Batch Specification

## Philosophy

Batching is the write execution model for the TAP service layer. Treating all writes, including single-object writes, as batch-backed operations keeps provenance and execution semantics consistent while allowing dry-run, per-item diagnostics, and transactional all-or-nothing behavior.

Batch records should also be legible as first-class change events. They need enough human-readable and machine-readable metadata to explain what a batch represents, why it happened, and how it can be related back to upstream systems such as source control, scanners, import jobs, and other structured change producers.

## Goals

|    |                  |                                                                                 |
| :---: | ---           | ---                                                                             |
| 1. | Unified           | All writes participate in the same batch semantics                              |
| 2. | Transactional     | Multi-operation writes can be validated and committed consistently              |
| 3. | Inspectable       | Dry-run and per-item diagnostics support humans and bots before commit          |


## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-grid-service-batch-model | [Batch Model](#batch-model) | Implemented | Batch as a first-class Entity with lifecycle states and service functions |
| req-grid-service-batch-event | [Batch Event Log](#batch-event-log) | Implemented | Append-only per-operation audit log linked to each Batch |
| req-grid-service-batch-evidence | [Evidence Is Atomic With The Write](#evidence-is-atomic-with-the-write) | Implemented | A write and the batch's record of it commit together or not at all |
| req-grid-service-batch-all | [All Writes Are Batch-Backed](#all-writes-are-batch-backed) | Implemented | Single and multi-object writes share batch semantics |
| req-grid-service-batch-metadata | [Batch Metadata Fields](#batch-metadata-fields) | Implemented | Human-readable and machine-readable batch metadata |
| req-grid-service-batch-infra | [Batch ID As Infrastructure](#batch-id-as-infrastructure) | Implemented | CallerContext introduced; batch_id threading via ContextVar implemented |
| req-grid-service-batch-signals | [Signal Elimination](#signal-elimination) | Implemented | tap_flip/batch/signals.py deleted; provenance in BaseModel.save() |
| req-grid-service-batch-dryrun | [Dry-Run Behavior](#dry-run-behavior) | Implemented | Full validation without persistence |
| req-grid-service-batch-diag | [Per-Item Diagnostics](#per-item-diagnostics) | Implemented | Batch partial diagnostics and reporting |
| req-grid-service-batch-tx | [Transactional Commit Behavior](#transactional-commit-behavior) | Implemented | All-or-nothing commit model |
| req-grid-service-batch-precommit-consistency | [Pre-Commit Consistency Phase](#pre-commit-consistency-phase) | Implemented | After per-op success, before commit, run cross-row graph-consistency checks (hotlinks, and checks registered in `tap_grid.batch_consistency`) and attribute failures per-op |
| req-grid-service-batch-occ | [Optimistic Concurrency Per Operation](#optimistic-concurrency-per-operation) | Approved for Development | `WriteOperation.entity_expected_version` declares the local `Entity.version` an op expects; the verb performs an atomic check-and-mutate and surfaces `entity_version_conflict` |
| req-grid-service-batch-caller-name | [Caller-Named Service Batches](#caller-named-service-batches) | Implemented | `write_batch` and every single-operation verb accept `batch_name` / `batch_description` for the batch the call mints; made mandatory by `req-grid-service-batch-label-required` |
| req-grid-service-batch-label-required | [A Minted Batch Must Say What The Change Is](#a-minted-batch-must-say-what-the-change-is) | Implemented | A service write that mints its batch without a name and description is refused with `batch_label_required`, nothing written; joining an existing batch is exempt |
| req-grid-service-batch-caller-metadata | [Caller Context Batch Metadata](#caller-context-batch-metadata) | Implemented | A `CallerContext` may carry `batch_metadata` for the batch a service write mints for it; ignored on a join, as the context's label is; a key a subsystem reserved is refused outside that subsystem's own scope |
| req-grid-service-batch-request-provenance | [Request Batch Provenance](#request-batch-provenance) | Implemented | Facts about the request that every batch it creates carries, opened by the key's owner around the request; a write under it may not join a batch created without it; a run carries it to its worker through its job |
| req-grid-service-batch-setbased | [Set-Based Batch Execution](#set-based-batch-execution) | In Development | `write_batch` reads, locks and writes a batch's rows as sets, a bounded number of statements per entity type, with the same results, rows, history and records as the per-operation pipeline; a batch the set engine cannot take runs per operation and says why |
| req-grid-service-batch-matrix | [The Write Matrix](#the-write-matrix) | In Development | A corpus of write-path scenarios as data, each run under `per_row` and under the buffered engine from the same grid and held to the same results and rows; the scenarios for parallel import and cancel are data until those features exist |


### Batch Model
----
RID: `req-grid-service-batch-model`

Status: `Implemented`

A Batch is a first-class TAP Entity representing a logical group of writes. It carries lifecycle state and metadata describing what the batch represents, why it happened, and how it relates to upstream systems.

#### Status Details
`Batch` extends `BaseModel` (ENTITY_TYPE `"batch"`), giving it a backing Entity on the spine. Batches can be queried, linked, and traversed like any other entity. Batch is intended to be an internal-only model type managed by dedicated batch services rather than ordinary generic CRUD. History is inherited from BaseModel.

#### Fields

| Field | Type | Nullable | Default | Description |
| --- | --- | --- | --- | --- |
| `entity` | OneToOne → Entity | No | — | Backing Entity on the TAP spine. `entity.entity_type = "batch"`. |
| `name` | CharField(255) | No | `""` | Human-readable batch name; mirrors the backing Entity name. |
| `description` | TextField | No | `""` | Long-form free-text description of the batch purpose. |
| `description_json` | JSONField | Yes | `null` | Structured metadata; must conform to `{format, data}` shape when present. See `req-grid-service-batch-metadata`. |
| `status` | CharField choices | No | `"open"` | Lifecycle state. One of `open`, `closed`, `failed`. |
| `source` | CharField(255) | No | `""` | Source identifier, e.g. `"scanner:aws"`, `"import:csv"`, `"api:v1"`. |
| `metadata` | JSONField | No | `{}` | Free-form metadata: parameters, counts, correlation keys, etc. |
| `actor` | FK → User | Yes | `null` | User who initiated the batch. `SET_NULL` on user deletion. |
| `started_at` | DateTimeField | No | auto | When the batch was opened. Set once on creation. |
| `closed_at` | DateTimeField | Yes | `null` | When the batch was closed or failed. Null while open. |
| `error_message` | TextField | No | `""` | Error details populated when status is `"failed"`. |

#### Lifecycle

```
open ──► closed   (via close_batch())
open ──► failed   (via fail_batch())
```

Transitioning from any non-open state is an error. Closed and failed are terminal states; there is no re-open transition in v1.

#### Service Functions

| Function | Description |
| --- | --- |
| `create_batch(source, actor, name, description, description_json, metadata)` | Create a new open Batch and its backing Entity. `name` is used for both the Batch and its backing Entity. |
| `close_batch(batch)` | Transition `open → closed`; sets `closed_at`. Raises `ValueError` if not open. |
| `fail_batch(batch, error_message)` | Transition `open → failed`; sets `closed_at` and `error_message`. Raises `ValueError` if not open. |
| `get_batch(batch_id)` | Retrieve a Batch by its Entity UUID. Returns `None` if not found. |
| `get_batch_events(batch_id)` | Return all `BatchEvent` records for a Batch. |
| `get_entity_batches(entity_id)` | Return all Batches that have events touching a given Entity. |

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-batch-model-1 | Batch Is An Entity | Implemented | Batch extends BaseModel and has a backing Entity on the TAP spine. | ENTITY_TYPE = `"batch"` |
| req-grid-service-batch-model-2 | Lifecycle States | Implemented | Batch supports `open`, `closed`, and `failed` states. | `BatchStatus` TextChoices |
| req-grid-service-batch-model-3 | Open Is Default | Implemented | New batches begin in `open` state. | |
| req-grid-service-batch-model-4 | Closed At Set On Transition | Implemented | `closed_at` is set when status transitions to `closed` or `failed`. | |
| req-grid-service-batch-model-5 | Invalid Transition Rejected | Implemented | Attempting to close or fail a non-open batch raises an error. | `ValueError` |
| req-grid-service-batch-model-6 | Actor Captured | Implemented | Batch records the initiating user as `actor`; survives user deletion as `null`. | |
| req-grid-service-batch-model-7 | Infrastructure Exempt From Recursive Batching | Implemented | Batch creation is handled as service infrastructure rather than an ordinary user-managed write path, preventing recursive provenance loops. | `Batch.INTERNAL_ONLY = True`; FLIP skipped; see `req-grid-service-batch-all-3` and `req-grid-entity-internal` |

#### Future
Define whether batches should support named kinds (import, user-edit, sync, admin) as a `source` convention or a structured field. Define re-open semantics if operational needs require them.


### Batch Event Log
----
RID: `req-grid-service-batch-event`

Status: `Implemented`

Each Batch accumulates an append-only log of per-operation events. Events record what happened to which Entity within the batch, enabling correlation, replay, and audit without requiring full delta reconstruction.

#### Status Details
`BatchEvent` is a standalone model (not a BaseModel subclass) — it is internal bookkeeping and does not need its own Entity on the spine. Events are immutable after creation. Delta reconstruction is handled by `django-simple-history` on the affected models; `BatchEvent` provides correlation, not content.

#### Fields

| Field | Type | Nullable | Default | Description |
| --- | --- | --- | --- | --- |
| `id` | UUIDField (PK) | No | uuid7 | Unique event identifier. |
| `batch` | FK → Batch | No | — | The Batch this event belongs to. `CASCADE` on batch deletion. |
| `event_type` | CharField choices | No | — | One of `create`, `update`, `observe`, `delete`, `link`, `unlink`, the importer's and reconciliation's own types (`force_reimport`, `skip`, `authority_proposed`), and `maintenance` for a spine value the grid re-derived itself (`req-grid-entity-event-time` rule 17), each specified where it is written. |
| `entity_id` | UUIDField | No | — | The affected Entity's UUID. |
| `entity_type` | CharField | No | — | Type slug of the affected Entity (denormalised for fast filtering). |
| `model_name` | CharField | No | `""` | ORM model class name, e.g. `"Character"`. Empty for raw entity ops. |
| `timestamp` | DateTimeField | No | auto | When the event was recorded. |
| `actor` | FK → User | Yes | `null` | User responsible for this specific operation. `SET_NULL` on user deletion. |
| `metadata` | JSONField | No | `{}` | Free-form per-event metadata (e.g. field names changed, count deltas). |
| `collected_start` | DateTimeField | Yes | `null` | When the collector began reading the object in this pass, as the write operation stated it (`req-grid-entity-collection-time` in `spec-grid-entity.md`). Empty when not stated; never the write time. |
| `collected_end` | DateTimeField | Yes | `null` | When it finished. |

#### Event Types

| Value | Meaning |
| --- | --- |
| `create` | A new node or edge was created. |
| `update` | An existing node or edge was mutated (patch or replace). |
| `observe` | A patch, replace or import named an existing node or edge and changed nothing (`req-grid-history-reobservation`, Issue# 322 - tap). The object has no new version and no history row; the event is the batch's record that it saw the object. |
| `delete` | A node or edge was deleted (tombstoned). |
| `link` | An edge was created between two existing nodes. |
| `unlink` | An edge was removed. |

An `observe` event is written once per unchanged object per pass, so on a scheduled collector the event table grows by the number of objects the collector re-sends on every pass. No retention rule for these rows is specified yet. It is an open decision (Issue# 322 - tap) and nothing prunes them today.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-batch-event-1 | Events Are Append-Only | Implemented | BatchEvent records are created once and never modified. | No update or delete permissions in admin |
| req-grid-service-batch-event-2 | Event Links To Batch | Implemented | Every BatchEvent belongs to exactly one Batch. | FK with CASCADE |
| req-grid-service-batch-event-3 | Entity Identity Captured | Implemented | Each event records the affected Entity's UUID and type. | Enables cross-batch entity audit |
| req-grid-service-batch-event-4 | All Five Event Types Supported | Implemented | `create`, `update`, `delete`, `link`, `unlink` are all valid event types. | |
| req-grid-service-batch-event-5 | Actor Captured Per Event | Implemented | Each event records the acting user; survives user deletion as `null`. | |
| req-grid-service-batch-event-6 | Events Cascade On Batch Delete | Implemented | Deleting a Batch removes its events. | `on_delete=CASCADE` |
| req-grid-service-batch-event-7 | Unchanged Re-Observation Is `observe` | Implemented | An update-shaped operation that re-observed its object unchanged records one `observe` event and no `update`; a changed one records `update`. Readers of a batch's observations count `observe`. | `tap_grid/tests/test_write_classification.py`: `test_identical_reimport_leaves_no_row`, `test_every_committed_write_has_a_record`; `tap_grid/candidates.py::_OBSERVATION_EVENTS` |
| req-grid-service-batch-event-8 | Recording Events Does Not Re-Read The Batch Row | Implemented | A `write_batch` call reads its batch's row once for recording events, after the row exists and inside the call's transaction, and every event the call records names that row, whichever spelling of the batch id the call was given. The call's other reads of the row (creating or joining the batch, checking its label) are unchanged, so the call's total reads of the batch row are a constant that does not grow with the number of operations. `record_batch_event` called outside a call still reads the row it is given, and records nothing for a batch that does not exist. | `tap_grid/batch.py::batch_row_held`; `tap_grid/tests/test_batch.py::TestBatchRowReadOncePerCall`. Measured on a 10,076-envelope GRIFT import: 10,078 identical reads of the batch row, one per operation (make-it-fast T22, 2026-12-04). The set engine's rule 6 (`req-grid-service-batch-setbased`) is the same rule for that engine |

#### Future
Define whether event log retention should be configurable separately from Batch retention. Define whether events should carry a delta hash or reference to the history record for deeper traceability.


### All Writes Are Batch-Backed
----
RID: `req-grid-service-batch-all`

Status: `Implemented`

Every service-layer write participates in batch semantics, including single-object writes.

#### Status Details
This requirement captures the decision to use one consistent batch model rather than a split system for “simple writes” versus “real batches.”

#### Implementation
Single-object writes are represented as one-operation batches. Multi-object write flows are represented as multi-operation batches. If TAP later needs to distinguish batch kinds, that can be modeled as a batch property rather than a separate write system.

**Exemption:** Batch ID creation itself is an infrastructure-level operation and is explicitly exempt from this requirement. The service layer creates a batch_id before executing writes; that creation does not recursively require its own batch context. See `req-grid-service-batch-infra`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-batch-all-1 | Single Writes Use Batch Semantics | Implemented | Single-object writes are treated as batch-backed operations. | |
| req-grid-service-batch-all-2 | Multi Writes Use Same Batch Model | Implemented | Multi-object writes use the same batch abstraction rather than a separate execution system. | |
| req-grid-service-batch-all-3 | Batch Creation Is Exempt | Implemented | The infrastructure operation of creating a batch_id is explicitly exempt from the batch-backed requirement. | |

#### Future
Add batch-type metadata if later operational needs require distinguishing import, user edit, sync, or admin-driven batch categories.


### Batch Metadata Fields
----
RID: `req-grid-service-batch-metadata`

Status: `Implemented`

Batch records should carry a small, explicit metadata surface that supports both human understanding and machine-usable correlation.

#### Status Details
This requirement introduces richer batch metadata beyond batch identity alone. It is intended to make batches useful as contextual change records for humans, bots, and future search/reporting surfaces.

#### Implementation
A batch should support these metadata fields:

- `name`: required human-readable batch name (also used as the backing Entity name)
- `description`: optional longer free-form human-readable description
- `description_json`: optional structured metadata object supplied by the batch creator

`name` should be stored as a standard short text field such as a `CharField`.

`description` should be stored as a free-form text field.

`description_json` should be constrained to this fixed top-level shape:

```json
{
  "format": "git",
  "data": {
    "commit": "abc123"
  }
}
```

Rules for `description_json`:

- top-level value must be an object
- top-level keys are fixed to `format` and `data`
- `format` is a required non-empty string describing the payload format
- `data` is a required object
- `additionalProperties` is false at the top level
- callers may add arbitrary format-specific fields inside `data`

`description_json` is caller-supplied metadata. TAP does not impose a canonical domain schema beyond the fixed top-level wrapper and object-only requirements.

#### Auto-Created Batches

`name` is required of *every* batch, including the ones the service layer mints itself. When `write_batch` executes with a `batch_id` that has no `Batch` row, `_ensure_batch` creates one — and it must create it through `create_batch()`, not by hand.

The reason is a defect, not a style preference. `_ensure_batch` used to hand-roll the pair:

```python
entity = Entity.objects.create(id=..., entity_type="batch", name=f"Batch {batch_id[:8]}")
Batch.objects.create(entity=entity, actor=user)          # no name=
```

`Batch.objects.create()` runs `BaseModel.save()`, whose spine sync projects `Batch.get_name()` down onto `Entity.name` (`spec-grid-node.md` `req-grid-node-display`). `Batch.get_name()` returns `self.name` — `""` here, because none was passed — so the sync blanked the Entity name two statements after it was set. Every batch the service layer ever auto-created was therefore nameless on both the Batch and the spine. `create_batch()` is the one place that resolves a name once and hands the same value to both ends, so the two cannot diverge; `_ensure_batch` calls it with the pre-specified `entity_id` and stays idempotent behind its existence check.

Names are also **clamped at that same chokepoint**, to the shortest `max_length` among `Batch.name` and `Entity.name` (read off the fields, so widening a column cannot leave a stale constant behind). A caller composing a name from data it does not control — a schedule name, a plugin slug, a bundle path, each of them 255 itself — cannot know the budget left after its own prefix, and a batch is frequently opened *inside* the caller's transaction, so an overlong name does not merely lose a label: it rolls that caller's work back. A truncated display name is the far smaller loss. Because the clamp lives at the one place that writes both ends, no caller carries a second copy of the limit.

The clamp covers **authored** names, not only generated composites, and the trade is stated rather than assumed. Every production caller composes from data it does not own, and the table-panel editor composes from raw user form input — narrowing the clamp to generated names would leave a user's long panel title blowing up their own save. What is given up is that two names sharing a 255-character prefix become indistinguishable. That is acceptable **only because `Batch.name` is a display label**: it carries no uniqueness constraint, and nothing resolves a batch by it — identity is the backing `Entity` UUID, and `get_batch` / `batch_summary` both key on `entity_id`. Should a batch name ever become identifying, this clamp must be revisited before that change lands. A clamp that actually trims is logged at INFO, so the truncation is recorded rather than silent.

The name used to be **derived from the operations** (`"Service write: create_node schedule_fire"`). That derivation is gone: `req-grid-service-batch-label-required` makes every minting write supply its own name and description, because an operation-derived name says what was written and never why. `source` still names the service layer as the producer, which is the true answer — these batches have no plugin, collector or importer behind them. That keeps three states distinguishable rather than two: produced by a named producer / produced by the service layer itself / producer not recorded (`source = ""`, which after this only pre-existing rows carry).

This structure gives TAP a stable discriminator for parsing, rendering, search, and downstream automation without forcing all callers into one shared domain-specific schema.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-batch-metadata-1 | Name Required | Implemented | Each batch stores a required human-readable `name`; also used as the backing Entity name. | Intended for humans and AI context. |
| req-grid-service-batch-metadata-2 | Description Optional | Implemented | Each batch may store an optional longer-form `description`. | |
| req-grid-service-batch-metadata-3 | Description JSON Optional | Implemented | Each batch may store optional structured `description_json` metadata. | |
| req-grid-service-batch-metadata-4 | Fixed Top-Level JSON Shape | Implemented | `description_json`, when present, must be an object with exactly `format` and `data` keys. | No additional top-level keys. |
| req-grid-service-batch-metadata-5 | Data Object Only | Implemented | `description_json.data` must itself be an object. | |
| req-grid-service-batch-metadata-6 | Format String Required | Implemented | `description_json.format` must be a non-empty string describing the metadata format. | |
| req-grid-service-batch-metadata-7 | Auto-Created Batches Are Named And Attributed | Superseded | Was: a batch the service layer mints for a write that supplied none of its own carries a `name` derived from that write's operations. Superseded by `req-grid-service-batch-label-required`: a minting write must now supply its own name and description, so there is no unlabelled write left to derive a name for. What remains true: a minted batch is never nameless, `source = "tap_grid.services.write_batch"`, and `_ensure_batch` routes through `create_batch()`. | See Auto-Created Batches below. |
| req-grid-service-batch-metadata-8 | Name Clamped To Both Ends | Implemented | `create_batch()` clamps `name` to the shortest `max_length` among `Batch.name` and `Entity.name`, read off the fields. Applies to authored names as well as generated ones. A clamp that actually trims is logged. | `clamp_to_fields`. A batch opened inside a caller's transaction would otherwise take that transaction down when the name overflowed. |

#### Future
Define whether TAP should publish a registry of known batch metadata formats and whether specific formats should get richer search/rendering helpers.



### Caller-Named Service Batches
----
RID: `req-grid-service-batch-caller-name`

Status: `Implemented`

A batch the service layer mints is named after its operations (`req-grid-service-batch-metadata-7`) — `"Service write: 6 ops (create_edge, create_node)"`. That is true, and it says nothing about *why* the change was made. Collectors and GRIFT imports open their own batches through `create_batch(name=..., description=...)` below the service boundary, so their batches say what they are. An ad-hoc write through the public service layer — an operator or agent editing a live grid directly — had no way to do the same: the only batch argument was `caller_context.batch_id`, which joins a batch someone else already opened.

This requirement lets that caller name the change. `req-grid-service-batch-label-required` then makes it mandatory for a write that mints its batch.

#### Implementation

- `write_batch(..., batch_name=None, batch_description=None)`. When the call mints its batch (no `caller_context.batch_id`, or one with no `Batch` row yet), `_ensure_batch` passes them to `create_batch()`. A blank or whitespace-only value counts as not supplied.
- Every single-operation verb that routes through `write_batch` takes the same two keyword arguments and passes them through unchanged: `create_node`, `patch_node`, `replace_node`, `delete_node`, `patch_edge`, `replace_edge`, `delete_edge_by_entity`, and the `create_edge` compatibility wrapper.
- The arguments are named `batch_name` / `batch_description`, not `name` / `description`, because the verbs already carry a *subject's* name: `create_node`'s payload `name`, `create_edge`'s positional `name` for the edge's Entity. A bare `name` beside them would invite naming the node when the batch was meant, or the reverse.
- `source` stays `tap_grid.services.write_batch`. The service layer is still the producer; the caller only says what the change was.
- **Joining an existing batch keeps that batch's name.** A `batch_name` or `batch_description` that equals the existing batch's value is accepted; one that differs is refused with `ValueError` before any operation runs. The check runs inside `write_batch`'s transaction, after `_ensure_batch` and before any operation, against whatever `Batch` row the write will land in, under a row lock. The caller's own freshly minted batch matches by construction (the name compared as `create_batch` clamped it), and a batch another writer created first is refused. If two writes race to mint the same new `batch_id`, the loser's create fails inside the transaction and the whole write fails closed as an `internal_error` with nothing written, rather than being refused with `ValueError`; either way it cannot land in the other writer's batch under the wrong label. Two callers minting one caller-chosen id at the same instant is a caller bug, and the service layer does not serialize it. The error names only the caller's value, never the stored name or description, so probing a guessed `batch_id` discloses nothing. The rule applies to the batch scope in force however it arrived: an explicit `caller_context.batch_id`, or an ambient one bound at a boundary (a program actor's scope, the test harness's per-test batch). Request handling binds no batch, so an ordinary ad-hoc write mints its own. The alternatives were worse: silently ignoring the argument lets a caller believe its label landed, and applying it would relabel every write already in that batch after the fact.
- Names are clamped exactly like every other batch name, at `create_batch()` (`req-grid-service-batch-metadata-8`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-batch-caller-name-1 | Write Batch Names The Batch It Mints | Implemented | `write_batch` with `batch_name` / `batch_description` persists them on the minted `Batch`, and the backing `Entity.name` equals the `Batch.name`. | |
| req-grid-service-batch-caller-name-2 | Single-Operation Verbs Pass Through | Implemented | Each single-operation verb listed above forwards `batch_name` / `batch_description` to `write_batch` unchanged. | |
| req-grid-service-batch-caller-name-3 | Omitted Keeps The Derived Name | Superseded | Was: omitted, blank or whitespace-only values fall back to an operation-derived name. Superseded by `req-grid-service-batch-label-required-1`: a minting write without them is refused. Blank or whitespace-only still counts as not supplied. | |
| req-grid-service-batch-caller-name-4 | A Joined Batch Keeps Its Own Name | Implemented | With `caller_context.batch_id` naming an existing `Batch`, a matching `batch_name` / `batch_description` is accepted and a differing one raises `ValueError` before any write; the existing batch is unchanged. A `batch_id` with no `Batch` row yet is minted with the caller's name. | |
| req-grid-service-batch-caller-name-5 | Caller Names Are Clamped | Implemented | An overlong `batch_name` is clamped per `req-grid-service-batch-metadata-8`, not refused. | |

#### Non-Goals

- Opening a batch through the public service layer as a separate call. A single `write_batch` already groups any number of operations under one name; a caller that needs several calls in one batch still passes `caller_context.batch_id`.

### A Minted Batch Must Say What The Change Is
----
RID: `req-grid-service-batch-label-required`

Status: `Implemented`

`req-grid-service-batch-caller-name` gave an ad-hoc service write a way to name its change. This requirement makes that the rule. A grid edited through the service layer is a working copy whose batch history is its change log, and scoped export selects from it; a change that does not say what it was makes that history unreadable. Asked for by the maintainer (Issue# 805 - tap), and ruled: mandatory for a write that mints its batch, joins exempt, description as required as the name, the web UI supplying its own default until it has an affordance.

#### Implementation

- **The rule.** Before `_ensure_batch`, inside `write_batch`'s transaction, a write whose effective batch id has no `Batch` row yet is *minting*. A minting write with no name or no description is refused: the transaction rolls back, nothing is written, and the result is `success=False` with one batch-level `ServiceError(code="batch_label_required")` naming what is missing. A result, not a raise — the same closed shape as a refused delete reason (`req-grid-service-delete-reason`). Every single-operation verb surfaces it as its own failed `WriteResult`; `create_edge` raises it as it raises any failed write.
- **Joining is exempt.** A write whose effective batch id already has a `Batch` row joins it and needs no label: that batch was labelled by whoever opened it — a collector run, a GRIFT import, a schedule fire, the reconcile verb, the table-panel editor. The exemption is by row existence, not by whether an id was passed, so passing a fresh id does not evade the rule.
- **Where the label comes from.** The write's own `batch_name` / `batch_description` first; otherwise the ones its `CallerContext` was bound with; otherwise the ambient context's. `CallerContext` gains `batch_name` / `batch_description` for exactly this: a boundary that binds a context for a known purpose labels its writes once rather than at every call. A context label is a default for minting only; `req-grid-service-batch-caller-name-4`'s rename refusal still judges only the write's own values.
- **Blank is absent.** Empty or whitespace-only counts as not supplied, as before.
- **Callers.**
  - The web UI binds a default derived from the edit on the request's context for the duration of a save — `"Web edit: <subject>"` / `"Edited in the web UI by <user> via the <surface>."` — around the panel editor, the panel JSON editor, the generic object editor, and a panel type's POST handler dispatched from the panel fragment endpoint (the editor panel saves through a registered editor's `handle_save` there). The request middleware binds a fresh context with no batch and no label at request entry (`CallerContextMiddleware`), and the default is bound after form validation and immediately around the save, so no write in the request precedes it. Because it rides on the context, it also labels the service writes a plugin's own editor or panel type makes in its `handle_save`, with no plugin change. There is deliberately no visible field yet: the affordance waits until enough edits come through the UI to design it.
  - The reconcile verb labels each verdict's write (`"Reconcile: <write> <entity id>"`), through the context, so a bound batch scope is still joined.
  - The REST edge-create endpoint required `batch_name` and `batch_description` in the request body; that endpoint was removed with the entity and edge routers (Issue# 957 - tap).
  - The scheduler names its own writes (`"Create schedule: <name>"`, `"Enable schedule: <name>"`); a schedule and its `SCHEDULED_TARGET` edge now land in one batch. The collector-node reconcile names its batch. Writes that join a batch they opened (schedule fires, collection-job lifecycle, `arm_reconcile`, the plugin validator's smoke batch, the table panel) are unchanged.
  - The test harness binds each test's context with `"pytest: <node id>"` / `"Writes made by the test <node id>."`, so tests need no per-call label. A test of the rule itself opts out with `@pytest.mark.no_default_batch_label`. The default has a cost, stated rather than hidden: a production caller that forgot its own label would still pass a test that runs under it. So the production minting paths are also exercised unlabelled — the web edits, the REST create, and the `tap_cares` scheduler, collector-node reconcile, tick and worker (`TestProductionCallersLabelTheirOwnBatches`) — and a new minting path should add such a case.
  - **The harness default cannot stand in for a production caller.** It has a cost: a production caller exercised by a test inherits the harness's batch id and label, so it could pass there and be refused in production, where nothing binds either. The harness therefore audits every write that relies on its scope — the name or the description it would mint under is the harness's (each judged on its own, so supplying one and inheriting the other is caught), and it lands in the harness batch or mints a new one — tracing it to its first caller outside the service layer. If that caller is production code, the test fails naming the file and line. Nothing is listed by name: the service layer's modules are read off the service functions, and "production" is any module under the pytest rootdir that is not a test module and not under an `--ignore`d path, so each repository audits its own code and a plugin's code is audited by the plugin's own test run.
- **Removed.** The legacy Entity-level functions (`create_entity`, `update_entity`, `delete_entity`, `update_edge_properties`, `delete_edge`) minted no batch because they never routed through `write_batch`; they were removed (Issue# 957 - tap).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-batch-label-required-1 | An Unlabelled Minting Write Is Refused | Implemented | `write_batch` minting a batch with no name, no description, or blank values returns `success=False` with a `batch_label_required` error and writes nothing — no `Batch`, no `Entity`, no operation. | |
| req-grid-service-batch-label-required-2 | Joining An Existing Batch Is Exempt | Implemented | A write whose `caller_context.batch_id` (explicit or ambient) names an existing `Batch` succeeds without a label. A fresh id with no row is minting and is refused. | |
| req-grid-service-batch-label-required-3 | Single-Operation Verbs Refuse The Same Way | Implemented | Each single-operation verb returns a failed `WriteResult` carrying `batch_label_required` for an unlabelled minting write. | |
| req-grid-service-batch-label-required-4 | A Context Label Names The Minted Batch | Implemented | With no label on the call, a label bound on the `CallerContext` (or the ambient one) names and describes the minted batch; the call's own label wins over it. | |
| req-grid-service-batch-label-required-5 | The Web UI Supplies A Default | Implemented | A save through the web UI's panel editor or object editor mints a batch named `"Web edit: <subject>"` with a description naming the user and surface, including when the save is made by a registered editor's own `handle_save`. | |
| req-grid-service-batch-label-required-6 | The REST Edge Create Requires A Label | Deprecated | `POST /api/v1/edges/` without a non-empty `batch_name` and `batch_description` is rejected with no edge created; with them, the minted batch carries them. | The endpoint was removed with the entity and edge routers (Issue# 957 - tap). |
| req-grid-service-batch-label-required-7 | The Harness Scope Cannot Stand In For Production | Implemented | Under the test harness's default label, a write whose first caller outside the service layer is production code under the rootdir, and which relies on the harness batch or label, fails the test naming the call site; test code, a labelled production write, and code outside the rootdir are not flagged. | `_HarnessLabelAudit` in `tap/pytest_harness.py`. |

### Caller Context Batch Metadata
----
RID: `req-grid-service-batch-caller-metadata`

Status: `Implemented`

A boundary that binds a `CallerContext` for a known purpose can already label the batches minted under it (`req-grid-service-batch-label-required`, "Where the label comes from"). Some boundaries also need a minted batch to carry structured keys in its `metadata`: a run's identity on the batch a core helper opens on the run's behalf, when that helper mints its own batch and so cannot join the run's. Without a seam, such a batch is attributed to nothing.

#### Implementation

- **The field.** `CallerContext.batch_metadata`, an optional mapping with string keys, default `None`. When `write_batch` mints its batch, the minted `Batch.metadata` starts as a copy of it. Every single-operation verb routes through `write_batch` and behaves the same.
- **Which context.** Only the context the write resolves: the one it was passed, or the ambient one when it was passed none. A context passed explicitly without `batch_metadata` does not inherit the ambient context's. This is narrower than the label, on purpose: a label is a default every minted batch needs, and metadata is a statement about one batch. A service that mints a batch of its own on a caller's behalf passes the caller's `batch_metadata` on in the context it builds, by name; the file store's holding helper does (`req-tap-files-hold`).
- **Joining ignores it.** When the write joins an existing batch (`caller_context.batch_id`, explicit or ambient, names a `Batch` row), `batch_metadata` is ignored and the existing batch's `metadata` is unchanged, exactly as the context's `batch_name` is ignored on a join. The batch belongs to whoever opened it.
- **Reserved keys.** A subsystem that owns a metadata key as its own statement about a batch reserves it by name when its app loads (`tap_grid.caller_context.reserve_batch_metadata_keys(owner, keys)`). The grid imports no owner; a key held by one owner cannot be reserved by another. `tap_cares` reserves `run_configuration`, `collector` and `action` (`req-tap-cares-runconfig-traceability-2`), and, ahead of the code that writes them, `job` (`req-tap-cares-runconfig-traceability-7`), `emitter` (`req-tap-cares-runconfig-traceability`) and a reception's `receiver` and `reception`; `arm_reconcile`, the audit record its arming writes on a batch of its own, and `schedule_write`, who asked for a schedule write (`req-tap-cares-scheduler-command-5`): a key specified as core's statement about a batch is reserved from the moment a caller could otherwise set it, not from the moment core first writes it.
- **The grid's own keys are reserved too.** A minted batch's `metadata` starts as the caller's copy, and the grid later writes and reads keys of its own on the same field. So the grid reserves each of them under the owner `tap_grid`, when `tap_grid.caller_context` loads: `write_engine` (which engine wrote the batch and why, `req-grid-service-batch-setbased`), `candidates`, `completeness` and `verdicts` (the reconcile records), `reconcile_config` (the run's reconcile configuration, which the opener of a lifecycle batch sets through `create_batch`) and `removals` (the hard-deleted rows the grid's batch counts read). A caller context naming one is refused like any reserved key. No grid code opens the `tap_grid` scope: the grid writes these on the batch row itself, never through a caller context. A grid key added later is added to that list in the same change.
- **A caller setting a reserved key is refused.** `write_batch` raises `ReservedBatchMetadataKeyError` (a `ValueError`) naming the keys, before anything is written, and whether the write would mint or join. A `batch_metadata` that is not a mapping with string keys raises `TypeError` at the same point.
- **A value that cannot be stored is refused there too.** The metadata is encoded as the batch's own JSON column would encode it, at that same point: a value the encoder refuses (an object, a set, bytes, a date-time, a circular structure) or that is not JSON (`NaN`, an infinity) raises `TypeError` from `write_batch` before anything is written, on a mint and on a join. Without the check such a value failed only when the batch was minted, part-way into the write: the mint's failure was logged and the write went on to fail later, with nothing committed and no reason given. The file store's holding helper makes the same check before it stores any bytes. No size and no depth is checked.
- **And a value that encodes but the database refuses.** Encoding in Python does not prove the batch's `jsonb` column takes the value. Three kinds encode and are refused by PostgreSQL, each observed against PostgreSQL 18 with the encoder's own output: a string or a key containing U+0000, at any depth; a string or a key containing an unpaired surrogate (in a Python string a surrogate code point is always unpaired); and an integer of more than 131072 digits, the most `numeric` holds before the decimal point (`10**131072 - 1` is stored, `10**131072` is refused). The same check refuses all three, at the same point, with a message that names the kind and never the value. Observed as stored: other control characters, noncharacters, an astral character, a 400-digit integer, the smallest float, an empty key, 900 levels of nesting; the largest float is stored and reads back as an integer. The integer bound is the database's own and is not a ceiling of TAP's.
- **How the owner supplies its own.** The owner's code opens `supplying_reserved_batch_metadata(owner)` around the one call that mints the batch. While it is open in that execution context, a `batch_metadata` may carry that owner's keys, and still no other owner's. This follows the lifecycle batch's precedent, where core stamps the batch itself under a named below-pipeline writer after refusing the same keys in a component's document (`req-tap-cares-collector-version`): the component's input is checked, and core's statement arrives by a door only core's code opens. The scope is a named, deliberate act, found by a search for its name. It keeps a component from setting core's key by mistake or habit. It is not an anti-forgery control against code running in the same process, and is not claimed as one.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-batch-caller-metadata-1 | A Minted Batch Carries It | Implemented | `write_batch` with a caller context carrying `batch_metadata`, minting its batch, leaves a `Batch` whose `metadata` holds those keys; with none, the minted batch's `metadata` is unchanged from before this requirement. | |
| req-grid-service-batch-caller-metadata-2 | A Joined Batch Ignores It | Implemented | With `caller_context.batch_id` naming an existing `Batch`, a `batch_metadata` on the context is ignored: the write succeeds and the existing batch's `metadata` is unchanged. | As `batch_name` on a context is ignored on a join. |
| req-grid-service-batch-caller-metadata-3 | A Reserved Key Is Refused | Implemented | A caller context whose `batch_metadata` names a reserved key raises `ReservedBatchMetadataKeyError` from `write_batch` and writes nothing, on a minting write and on a joining one; the same key reserved again by another owner is refused at reservation. | The keys `tap_cares` reserves are `run_configuration`, `collector`, `action`, `arm_reconcile`, `schedule_write`, and, ahead of their writers, `job`, `emitter`, `receiver` and `reception` (added 2026-12-05, PR# 1736 - tap review). With the grid's own six (`-6`) these are every top-level batch metadata key the grid batch spec and the cares collector, run-configuration, receiver and action specs name as written or read by core. |
| req-grid-service-batch-caller-metadata-4 | The Owner Supplies Its Own | Implemented | Inside `supplying_reserved_batch_metadata(owner)`, a `batch_metadata` naming that owner's reserved keys is accepted and lands on the minted batch; a key reserved by a different owner is still refused there; after the block the refusal applies again. | |
| req-grid-service-batch-caller-metadata-5 | An Explicit Context Does Not Inherit | Implemented | With an ambient context carrying `batch_metadata`, a write passed its own context without it mints a batch with none of the ambient keys. | |
| req-grid-service-batch-caller-metadata-6 | The Grid's Own Keys Are Reserved | Implemented | `write_engine`, `candidates`, `completeness`, `verdicts`, `reconcile_config` and `removals` are reserved under `tap_grid` with no fixture's help; a caller context whose `batch_metadata` names one raises `ReservedBatchMetadataKeyError` and writes nothing, so a batch written by the default engine carries no `write_engine` a caller chose. | Added 2026-12-05 (PR# 1736 - tap review). |
| req-grid-service-batch-caller-metadata-7 | An Unstorable Value Is Refused First | Implemented | A caller context whose `batch_metadata` holds a value the batch's JSON column cannot store (a value the column's encoder refuses, `NaN`, an infinity, and what encodes but PostgreSQL's `jsonb` refuses: U+0000 or an unpaired surrogate in a string or a key at any depth, an integer of more than 131072 digits) raises `TypeError` from `write_batch` with no batch and no entity written, on a minting write and on a joining one, and from the file store's holding helper before any bytes are stored; any JSON value is stored as given, whatever its size or depth. | Added 2026-12-05 (PR# 1736 - tap review, round 3); the database's own refusals added in round 4. |


### Request Batch Provenance
----
RID: `req-grid-service-batch-request-provenance`

Status: `Implemented`

A batch written while serving a request made with an explicit credential records which credential made it (owner rulings 2026-12-06, Q13a-c; design by action-packed). `batch_metadata` (`req-grid-service-batch-caller-metadata`) cannot carry this: it is a caller's statement about the one batch its write mints, deliberately not inherited, and a context rebuilt part-way through a request drops it. Provenance is a fact about the whole request.

#### Implementation

- **The slot.** `tap_grid.batch_provenance` holds a `ContextVar`. The owner of a reserved key opens it with `batch_provenance(owner, key, value)` around the request; nobody else can, the same key cannot be opened twice in one context, several owners' keys stack, and the value gets the same JSON and `jsonb` checks as `batch_metadata` and is held as the column will store it (a tuple becomes a list), so a batch the request created always matches it again. `tap_auth` reserves `tap_auth.credential` and its credential middleware opens it around every request with a valid token or signature (`spec-tap-auth-agent-oauth-v0`).
- **Every batch carries it.** `tap_grid.batch.create_batch`, the one place every batch is created, merges what is open into the new row's `metadata`. No code in between passes it on, so nothing can drop it.
- **No joining another batch (Q13b).** While provenance is open, `write_batch` refuses a write that joins an existing batch unless that batch carries the open provenance exactly, raising `ForeignBatchJoinError` before anything is written: a credentialed request writes only into batches it created. Like the label check, it runs after the batch is ensured, against whichever row now exists, locked: a batch another writer created concurrently is refused, not adopted. With nothing open (scheduled, boot and session work) it never refuses.
- **A run carries it to its worker (Q13c).** `CollectionJob`, `EmissionJob` and `ActionJob` record what the starting request had open in `request_provenance`, in the write that creates the job (`{}` when nothing was open). The run's task, and the abort clean-up task for the run, run their whole body under `reopened(...)`, so every batch the run creates later carries it. `reopened` sets exactly the recorded provenance for the block, setting aside whatever is open and restoring it after: a task a synchronous backend runs inline inside another request (an abort clean-up a mop-up dispatched) is attributed to its own run, never to that request. A key no owner reserves any more is skipped. A missing job re-opens nothing and is logged (`[c7e2]`). The token's scope ceiling is not carried: the run executes as its component's program actor (owner ruling 2026-12-06, Q17a; tap#1804).
- **New threads.** A thread inherits no `ContextVar`. Code that starts one to do a run's work hands over exactly the caller's identity: its `CallerContext` (actor, batch scope and token scope ceiling) and its open provenance through `reopened(current())`, and nothing else, as `tap_cares.collectors.timeout.run_with_ceiling` does. Authorization grants, write buffers and other context stay with the caller. The ceiling thread is abandoned, not killed, at the ceiling, so a write the callable makes after its caller gave up still commits as the caller's actor and under its provenance; the helper's existing rule (wrap only a read or an idempotent write) is what bounds that. The mop-up and reaper act outside any request, so a batch they create carries no provenance, by design.
- **Written once.** Nothing patches `request_provenance` after the job is created. Core has no write-once field mechanism, so this is a convention, as for `requested_by`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-batch-request-provenance-1 | Only The Owner Opens It | Implemented | `batch_provenance` raises `ValueError` for a key the caller does not own or a key already open in the context; owners' keys stack. | |
| req-grid-service-batch-request-provenance-2 | Every Created Batch Carries It | Implemented | A batch created while provenance is open has the open keys in its `metadata`; with none open, nothing is added. | |
| req-grid-service-batch-request-provenance-3 | No Joining A Foreign Batch | Implemented | Under open provenance, a write joining an existing batch created without the same provenance raises `ForeignBatchJoinError` and writes nothing, while a request joining a batch it minted succeeds, whatever types its value used; with none open, a join is never refused. | Q13b. |
| req-grid-service-batch-request-provenance-4 | A Run's Worker Re-Opens It | Implemented | A run started under open provenance records it on its job, and a batch its task creates later, outside the request, carries it; a run started with none open records `{}` and stamps nothing; the call-ceiling helper's thread carries it. | Q13c. |
| req-grid-service-batch-request-provenance-5 | Re-Opening Is Exact | Implemented | Inside `reopened(recorded)`, exactly the recorded provenance is open (keys no owner reserves skipped), whatever was open before, which is restored after the block; `reopened({})` runs with nothing open. | Set-exactly replaced merge-and-compare after the PR# 1815 review. |

### Batch ID As Infrastructure
----
RID: `req-grid-service-batch-infra`

Status: `Implemented`

The service layer is responsible for generating a batch_id at the start of every write operation and threading it downstream to models. Models consume the batch_id; they do not create it.

#### Status Details
This requirement formalises the boundary between the service layer's orchestration responsibility and the model's provenance responsibility. It replaces the previous approach where batch context was managed via a thread-local context manager in `tap_flip`.

#### Implementation
At the start of every write pipeline execution the service layer:

1. Checks CallerContext for an existing batch_id (for callers that have pre-established a batch scope).
2. If none is present, generates a new UUIDv7 as the batch_id for this operation.
3. Places the batch_id in the CallerContext that flows through the rest of the pipeline.

Models receive batch_id through CallerContext and use it to update `flip_map` and any other provenance fields during `save()`. Models do not call out to a batch service to register or track the batch; they only record the identifier they were given.

Batch_id creation does not require persisting a Batch entity before writes can proceed. Any Batch audit entity is an optional append-only artifact that may be written after the primary write completes, not a prerequisite for it.

The previous `batch_context()` context manager in `tap_flip.batch.service` is superseded by this mechanism and should be removed during the FLIP simplification pass.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-batch-infra-1 | Service Layer Generates Batch ID | Implemented | The service layer generates a batch_id at the start of each write pipeline execution if none is present in CallerContext. | |
| req-grid-service-batch-infra-2 | Batch ID Flows Via Context | Implemented | batch_id reaches models through CallerContext rather than a thread-local or separate context manager. | |
| req-grid-service-batch-infra-3 | Models Consume Not Create | Implemented | Models use the batch_id provided to them; they do not initiate batch creation. | |
| req-grid-service-batch-infra-4 | No Batch Entity Prerequisite | Implemented | A Batch audit entity is not required to exist before writes can proceed; it is an optional post-write artifact. | |

#### Future
Define whether Batch audit entities are written synchronously after each pipeline execution or asynchronously, and what their retention policy is.


### Signal Elimination
----
RID: `req-grid-service-batch-signals`

Status: `Implemented`

Signal-based batch event recording is eliminated. Provenance is recorded directly in `BaseModel.save()` using the batch_id from CallerContext.

#### Status Details
The previous implementation used Django signals (`tap_flip.batch.signals`) to intercept model saves and record `BatchEvent` records. This approach is being replaced because:

- Signals fire outside the service layer pipeline, making them invisible to dry-run, authz, and other pipeline stages.
- Signal ordering is fragile and difficult to test in isolation.
- The service layer's batch_id threading model makes signals unnecessary.

#### Implementation
`BaseModel.save()` consumes the batch_id from the active CallerContext directly and updates `flip_map`. No signal handlers are needed for this path.

The existing signal registration in `tap_flip.batch.signals` should be removed during the FLIP simplification pass. Any `BatchEvent` append behavior that needs to survive should be moved into a method called explicitly within `BaseModel.save()` or the service layer pipeline step 10 (provenance recording).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-batch-signals-1 | No Signal-Based Batch Recording | Implemented | Batch provenance recording does not rely on Django post-save signals. | |
| req-grid-service-batch-signals-2 | Provenance In Save | Implemented | `BaseModel.save()` handles flip_map updates using batch_id from CallerContext. | |
| req-grid-service-batch-signals-3 | Legacy Signals Removed | Implemented | `tap_flip.batch.signals` signal handlers are removed during the FLIP simplification pass. | |

#### Future
Evaluate whether any observability events (not provenance) benefit from a lightweight signal or hook after the primary write pipeline stabilises.


### Dry-Run Behavior
----
RID: `req-grid-service-batch-dryrun`

Status: `Implemented`

The batch system should support dry-run execution for both single-object and multi-object writes.

#### Status Details
This requirement reflects the preferred development and operational workflow for safe validation-first execution.

#### Implementation
Dry-run mode:

- runs the full validation stack
- produces per-item diagnostics
- does not persist changes
- does not commit the transaction

Dry-run is a request-time flag, not a separate API family.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-batch-dryrun-1 | Dry Run Available For All Writes | Implemented | Dry-run mode is available for single-object and multi-object write execution. | |
| req-grid-service-batch-dryrun-2 | Full Validation In Dry Run | Implemented | Dry-run mode executes the same validation stack as a real write. | |
| req-grid-service-batch-dryrun-3 | No Persistence In Dry Run | Implemented | Dry-run mode performs no durable writes. | |

#### Future
Clarify whether dry-run should record ephemeral observability events once the instrumentation story is designed.


### Per-Item Diagnostics
----
RID: `req-grid-service-batch-diag`

Status: `Implemented`

Batch execution should return structured per-item diagnostics so callers can understand which requested operations would fail and why.

#### Status Details
This requirement defines “batch partial diagnostics” even when commit behavior remains all-or-nothing.

#### Implementation
Per-item diagnostics should support, at minimum:

- requested operation
- target object/type
- status
- stable error code when failed
- safe human-readable message
- machine-usable detail payload
- correlation/debug reference where applicable

These diagnostics are especially important for dry-run flows but also useful for failed committed batches.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-batch-diag-1 | Operation Identified Per Item | Implemented | Batch diagnostics identify the requested operation for each item. | `WriteResult.operation` |
| req-grid-service-batch-diag-2 | Safe Message And Stable Code | Implemented | Failed item diagnostics include a safe message and stable error code. | |
| req-grid-service-batch-diag-3 | Machine Detail Payload | Implemented | Diagnostics include structured machine-usable detail payloads for automation and tooling. | |

#### Future
Define how verbose result mode enriches per-item diagnostics with deeper references for admin and bot workflows.


### Transactional Commit Behavior
----
RID: `req-grid-service-batch-tx`

Status: `Implemented`

Committed batch writes should use all-or-nothing transaction semantics.

#### Status Details
This requirement captures the current intended commit model.

#### Implementation
If a committed batch fails validation or persistence for any operation, the batch does not partially commit graph changes. Dry-run diagnostics may still report which operations would have failed, but real commit behavior remains transactional.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-batch-tx-1 | All Or Nothing Commit | Implemented | A committed batch either fully succeeds or fully rolls back. | |
| req-grid-service-batch-tx-2 | Diagnostics Survive Failure | Implemented | Failed committed batches still return structured diagnostics explaining the failure set. | |

#### Future
Revisit partial commit models only if a concrete operational need emerges; they are not part of the v1 batch contract.

### Pre-Commit Consistency Phase
----
RID: `req-grid-service-batch-precommit-consistency`

Status: `Implemented`

A batch is the smallest unit in which cross-row graph-consistency invariants can be evaluated. Per-row validation in `_execute_write_pipeline` is the right place to check that *a row's payload* is well-formed, but it is the wrong place to check invariants about *the post-batch graph* — those invariants need every node and edge in the batch to have already landed. The batch pipeline therefore exposes a dedicated phase that runs after every per-op pipeline has succeeded and before the atomic transaction commits.

In v0 the sole consumer is hotlink validation (`req-grid-hotlink-deferred` in `spec-grid-hotlink.md`). The phase is specified here to formalize *when* such checks run inside `write_batch`, so future graph-consistency checks have a documented seam to attach to rather than reinventing the timing one consumer at a time.

#### Status Details
Implemented in `tap_grid/services.py` `write_batch`. Hotlink deferral activates the phase by enqueuing checks via the side-channel ContextVar defined in `tap_grid/caller_context.py`. After the per-op loop completes successfully, `write_batch` drains the queue, attributes any failures to the matching per-op `WriteResult`, and raises `_BailOut` on any failure so the surrounding `transaction.atomic()` rolls back. Dry-run rollback semantics are preserved.

#### Implementation

**Phase position.** The consistency phase runs inside the same `transaction.atomic()` block as the per-op loop, after the loop completes with every `WriteResult.success == True`, and before the dry-run rollback / commit boundary. If any per-op pipeline failed earlier, the batch has already short-circuited via `_BailOut`; the consistency phase is skipped because the atomic block is already rolling back.

**Drain behavior.** Hotlinks deposit work into a context-bound queue during the per-op loop and drain it first. Every other consumer registers a check in `tap_grid.batch_consistency` (`register_batch_check(name, check)`, at app `ready()`): after the hotlink drain, the phase builds the batch's touched set once, every entity id an operation created, changed or retired, tombstoned rows included, plus both endpoints of every edge it touched, and runs every registered check over it in name order. The set also says which of those ids an operation wrote itself (`written_ids`: its target, its minted id or its result), so a check can tell a write of an entity from an edge that only names it as an endpoint. A check reads the in-transaction graph and returns `ConsistencyFailure`s; it never writes. A failure reaches its operation's result as a `constraint_violation` error whose `detail` names the check's own code (`consistency_check`), since a service error's code is a closed set. The first registered consumer is run configurations (`req-tap-cares-runconfig-edge`). During the per-op loop the batch's operations are exposed read-only (`pending_edges`), so a row's write hook can see an edge the same batch is about to write; GRIFT writes nodes before edges.

**Failure attribution.** Per-row validation failures attribute to one `WriteResult` naturally because the failure happens inside that op's pipeline. Consistency-phase failures are *about* one or more entities — typically one — and must be attributed back to the `WriteResult` of the operation whose `entity_id` the consistency check is reporting on. The phase does this by entity_id lookup against the `results` list: each matching result is flipped to `success=False` and the consistency error is appended.

**Collect-all semantics.** A consistency phase collects every failure across its inputs before raising, matching the all-fields behavior already established in per-row validation (`BaseModel.full_validate` collects every field error before raising). Each consumer enumerates its full deferred set rather than stopping at the first failure, so a single drain pass surfaces the complete picture of what the batch left inconsistent.

**Rollback consequence.** Any consistency-phase failure raises `_BailOut`, rolling back the entire atomic block. The batch is all-or-nothing whether the failure originated in per-row validation or in the consistency phase.

**Error code separation.** Consistency-phase failures should use codes distinct from per-row `validation_error`, so downstream consumers (e.g. the GRIFT importer's `execution_failed` mapping) can distinguish payload bugs from cross-row consistency bugs. Hotlinks use `hotlink_validation_failed`; future consumers should follow the same convention.

#### Development
The seam exists because cross-row invariants are real and recurring: hotlinks today, plausibly future constraint checks that depend on a node + its neighbors landing together, plausibly future referential-integrity assertions across edges that the batch creates simultaneously. Each one breaks if validated per-row. Codifying the phase once means future consumers attach to a known boundary instead of inventing one inside their own subsystem.

The phase deliberately runs *before* commit, not after. A post-commit check could only report failures after data persisted, which would invert the batch contract from "all-or-nothing" to "best-effort with eventual diagnostics" — wrong for v0's transactional model. The cost is the consistency phase reads from the in-transaction snapshot, which is exactly what every consumer wants (it sees the batch's intended end-state graph).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-batch-precommit-consistency-1 | Phase Runs Inside Atomic Block | Implemented | The consistency phase runs inside the same `transaction.atomic()` as the per-op loop, so any failure rolls back every batch write. | |
| req-grid-service-batch-precommit-consistency-2 | Phase Runs After Per-Op Success | Implemented | The phase runs only after every per-op `WriteResult.success == True`. A prior per-op failure short-circuits the batch via `_BailOut` and the phase is skipped. | The atomic block rolls back regardless. |
| req-grid-service-batch-precommit-consistency-3 | Phase Runs Before Commit / Dry-Run Rollback | Implemented | The phase runs before the dry-run rollback branch and before the implicit commit at the end of the atomic block. | Dry-run semantics preserved. |
| req-grid-service-batch-precommit-consistency-4 | Per-Op Failure Attribution | Implemented | Consistency failures are attributed to the `WriteResult` whose `entity_id` matches the failure's subject; that result is flipped to `success=False` with the failure appended. | If multiple operations touched the same entity, attribution falls on the last such operation. |
| req-grid-service-batch-precommit-consistency-5 | Collect All Failures | Implemented | The phase collects every failure before raising, matching the all-fields behavior of per-row validation. No first-failure bail. | Mirrors `BaseModel.full_validate` collection semantics. |
| req-grid-service-batch-precommit-consistency-6 | All-Or-Nothing Rollback | Implemented | Any consistency-phase failure rolls back the entire batch via `_BailOut`. | Same code path as per-op failures. |
| req-grid-service-batch-precommit-consistency-7 | Distinct Error Codes | Implemented | Consistency-phase failures use codes distinct from per-row `validation_error` so callers can distinguish payload errors from cross-row consistency errors. | Hotlinks use `hotlink_validation_failed`. |
| req-grid-service-batch-precommit-consistency-8 | Registered Checks | In Development | A check registered with `register_batch_check` runs after the hotlink drain on every batch that touched anything, over the touched set (tombstoned rows and both edge endpoints included); a failure it reports flips the matching result and rolls the batch back; a different check under a registered name is refused. | cares-config r8, first consumer run configurations. |
| req-grid-service-batch-precommit-consistency-9 | Pending Operations Visible | In Development | During the per-op loop a write hook can read the `create_edge` operations of the batch in progress (`pending_edges`), and the pending entity id of a create with a prespecified id is set before the write hook runs. | GRIFT writes a node before its edges. |

#### Future
v0 has exactly one consumer (hotlink validation, `req-grid-hotlink-deferred`). If a second consumer lands, extract a small registry that lets consumers register `drain_callback(results)` against the phase rather than each subsystem hard-coding its own ContextVar plumbing. Do not pre-build the registry; let demand pull it.

The phase is also the natural attachment point for future read-side consistency assertions (e.g. "every edge created by this batch resolves to a node that is either pre-existing or created earlier in this same batch"). Such checks are out of scope for v0 but should land here when they land.


### Optimistic Concurrency Per Operation
----
RID: `req-grid-service-batch-occ`

Status: `Approved for Development`

Service-layer write and delete verbs expose an `entity_expected_version` parameter so callers can engage optimistic concurrency control at per-operation granularity. The verb enforces the version check via a single conditional Entity-row guard inside the verb's transaction (see Atomic Entity-Row Guard below for the two equivalent shapes the guard may take), guaranteeing a zero-width race window between the check and the act and recording exactly one `Entity.version` increment per successful call.

This requirement is the service-layer half of GRIFT's optimistic-concurrency contract (`req-grift-concurrency-version` in `spec-grift-v0.md`, enforced by `req-grid-import-grift-occ` in `spec-grid-import-grift.md`) and is also available to non-GRIFT callers. Direct service-layer callers (admin tools, future API surfaces, internal scripts) can opt into OCC without going through GRIFT.

#### Status Details

Approved for Development. Implementation extends `WriteOperation` with an optional `entity_expected_version` field, threads it through `_execute_write_pipeline` to the underlying verb, and surfaces conflicts as `WriteResult.errors[].code == "entity_version_conflict"`. The per-verb specifications (`spec-grid-service-write.md`, `spec-grid-service-delete.md`) define the parameter signature on each public verb.

#### Implementation

**`WriteOperation` carries `entity_expected_version`.** A new optional field, type `int | None`, default `None`. When `None`, the verb runs without a version check (existing behavior). When set, the verb enforces the check via a single conditional Entity-row guard inside the verb's transaction (see Atomic Entity-Row Guard below for the two equivalent shapes the guard may take).

**Atomic Entity-row guard.** The verb enforces the version check via a single conditional guard on the `Entity` row inside the verb's own `transaction.atomic()`. The guard takes one of two equivalent shapes:

1. **Conditional Entity-row update.** A statement of the form `UPDATE entity SET version = version + 1, updated_at = now() WHERE id = X AND version = N RETURNING ...` runs as the first SQL action of the verb. If zero rows match, no other state in this verb's pipeline has changed; the verb raises (see Result Shape below) and the surrounding `transaction.atomic()` rolls back. If one row matches, `Entity.version` has incremented exactly once and the verb proceeds to the typed-model save, history, FLIP propagation, spine name sync, and any other downstream steps inside the same transaction.
2. **`SELECT … FOR UPDATE` on the Entity row.** The verb takes a row-level lock on `Entity` at the start of its pipeline, reads the current version, compares to `entity_expected_version`, raises on mismatch, then proceeds with the same downstream steps and a single explicit `Entity.version += 1` on success.

Both forms satisfy the contract because they share three properties:

- the version comparison and the version increment are part of the same transaction-scoped guard
- exactly one `Entity.version` increment is recorded per successful verb call that changes the object; a patch or replace that re-observes it unchanged records none (`req-grid-history-reobservation`), and its version check still runs first
- on any failure downstream (typed-model validation, history failure, FLIP failure, hotlink check, deferred hook), the surrounding `transaction.atomic()` rolls back and the increment is undone

The choice between forms is an implementation detail of each verb. Patch/replace verbs that need typed-model `save()` machinery (which currently bumps `version` itself) typically lock the row first and skip a duplicate increment; verbs whose work is fully expressible as a single SQL update (most edge deletes, some purges) typically use the conditional UPDATE form. The contract above is what callers can rely on; the SQL shape is not.

**No double version-bump.** Whichever form a verb uses, the typed-model `save()` path must contribute exactly one effective `Entity.version` increment per successful verb call that changes the object (a re-observed-unchanged call does not save, so it contributes none). If `BaseModel.save()` would otherwise increment `version` on its own, the OCC guard arranges to set or skip that increment so the net change is +1. Verbs are responsible for documenting their integration with `BaseModel.save()` and `HistoricalRecords` so reviewers can confirm the single-increment invariant.

**Verb signatures.** Every write verb accepts `entity_expected_version: int | None = None`:

- `create_node` — `entity_expected_version` is meaningless (no prior version); the parameter is rejected with a stable error if set
- `patch_node`, `replace_node` — `entity_expected_version` enforced as described
- `delete_node` — `entity_expected_version` enforced
- `create_edge` — same rejection-if-set rule as `create_node`
- `patch_edge`, `replace_edge` — `entity_expected_version` enforced
- `delete_edge_by_entity` / `delete_edge` — `entity_expected_version` enforced
- `purge_node`, `purge_edge` — `entity_expected_version` enforced (see `spec-grid-service-delete.md`)

**Result shape.** Two distinct failure cases must be distinguishable in the result:

| Caller state | Local Entity state | Result code | `detail.actual_entity_version` |
| --- | --- | --- | --- |
| `entity_expected_version` omitted | entity missing | `not_found` | absent |
| `entity_expected_version` omitted | entity exists | (success or other error per verb contract) | — |
| `entity_expected_version = N` | entity missing entirely | `entity_version_conflict` | `null` |
| `entity_expected_version = N` | entity exists, `Entity.version = N` | success | — |
| `entity_expected_version = N` | entity exists, `Entity.version ≠ N` | `entity_version_conflict` | `<actual int>` |

Rationale for the split: a direct caller who did not engage OCC and hit a missing entity meant "operate on this entity" and the absence is the relevant failure (`not_found`). A direct caller who declared `entity_expected_version` was asserting "this entity exists with version N" — the absence falsifies that assertion in the same way a wrong-version row does, and the caller's retry-or-surface logic wants to treat both as conflicts. GRIFT removal targets layer their own `on_missing` policy on top of this; see `req-grid-import-grift-occ`.

A `entity_version_conflict` failure becomes a `WriteResult` with:

- `success = False`
- `errors[0].code = "entity_version_conflict"`
- `errors[0].message` — human-readable message including expected vs actual (or "expected vs missing")
- `errors[0].detail` — `{ "entity_expected_version": <int>, "actual_entity_version": <int | null>, "entity_id": <uuid str> }`

A `not_found` failure (direct caller, no OCC, missing entity) uses the existing `ServiceNotFoundError` / `not_found` code with no `actual_entity_version` field — this path is unchanged from pre-OCC behavior.

The new `entity_version_conflict` code is added to the `ServiceError.code` Literal so type-checkers see it.

**Batch interaction.** A `entity_version_conflict` on any operation triggers the standard `_BailOut` path: the surrounding `transaction.atomic()` rolls back; subsequent operations in the batch are not executed. This matches the all-or-nothing commit contract (`req-grid-service-batch-tx`).

**Dry-run.** Dry-run mode performs the version check normally and reports a conflict as it would in real commit mode. The rollback at the end of the dry-run does not change the conflict semantics: callers see the conflict in `WriteResult.errors` even though no data was persisted.

#### Caller Guidance

OCC is opt-in. Callers that engage it own the retry-or-surface decision on conflict. The recommended pattern is the same one documented in `req-grid-import-grift-occ` Client Guidance: re-read state, re-evaluate intent, resubmit or surface to the operator.

The service layer does NOT retry automatically. A future helper module may wrap retry-with-backoff for common patterns (mirror of `client-go`'s `RetryOnConflict`), but that is out of scope for this requirement.

#### Non-Goals

- Caller-managed broad locking is out of scope. A verb may use a verb-internal `SELECT … FOR UPDATE` on its own target Entity row as the implementation of the OCC guard (see Atomic Entity-Row Guard above), but this requirement does not introduce a public surface for callers to declare or hold broader pessimistic locks across multiple operations. Tactical `SELECT FOR UPDATE` inside caller-owned transactions remains available but is not a public verb-contract feature.
- "Latest version wins" or "force overwrite" modes are out of scope. The verbs perform exactly the check the caller declared and never bypass it; bypassing OCC is simply "omit `entity_expected_version`," which is the default behavior.
- Range checks (e.g. `entity_expected_version_at_least`) are out of scope; deferred to a future seam if a use case lands.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-batch-occ-1 | Optional Field On WriteOperation | Approved for Development | `WriteOperation.entity_expected_version: int \| None = None` is added; omitted means no check. | |
| req-grid-service-batch-occ-2 | Atomic Entity-Row Guard | Approved for Development | The version check is enforced via a single conditional guard on the `Entity` row (atomic `UPDATE … WHERE version = N` or `SELECT … FOR UPDATE` + compare) inside the verb's own transaction. Exactly one `Entity.version` increment is recorded per successful verb call that changes the object, none for one that re-observes it unchanged (`req-grid-history-reobservation`); downstream typed-model save / history / FLIP / spine sync run inside the same guarded transaction and contribute no additional version bumps. | Race window is zero; integration with `BaseModel.save()` documented per verb. |
| req-grid-service-batch-occ-3 | Conflict Vs Not-Found Distinguished | Approved for Development | A direct caller with no OCC and a missing entity sees `not_found`. A direct caller with OCC and a missing entity sees `entity_version_conflict` with `actual_entity_version = null`. A direct caller with OCC and a wrong-version entity sees `entity_version_conflict` with `actual_entity_version = <int>`. Detail payload `{entity_expected_version, actual_entity_version, entity_id}`. | GRIFT removal `on_missing` policy applies on top of this in `req-grid-import-grift-occ`. |
| req-grid-service-batch-occ-4 | Create Verbs Reject Expected Version | Approved for Development | `create_node` and `create_edge` reject `entity_expected_version` if set (no prior version exists to expect). | Stable error code, distinct from `entity_version_conflict`. |
| req-grid-service-batch-occ-5 | Conflict Triggers Batch Rollback | Approved for Development | A `entity_version_conflict` triggers the existing `_BailOut` path; the `transaction.atomic()` block rolls back. | All-or-nothing per `req-grid-service-batch-tx`. |
| req-grid-service-batch-occ-6 | Dry-Run Honors The Check | Approved for Development | Dry-run mode performs the check and reports conflicts; the surrounding rollback does not mask the conflict in results. | |
| req-grid-service-batch-occ-7 | No Implicit Retry | Approved for Development | The service layer does not retry on conflict. Callers own retry logic. | |

#### Future

- A future client-side helper module wraps retry-with-backoff for callers that want the K8s `RetryOnConflict` ergonomics; not in v0 scope.
- A future `entity_expected_version_at_least` predicate could support forward-only writers; deferred until demand lands.


**Note — caller-managed rollback (2026-04-10):** Plugin validation (`validate_plugin --level runs`) needs to exercise the full write pipeline and then discard all side effects, including auto-created Batch entities. This is handled today by the validation system wrapping its checks in a caller-owned `transaction.atomic()` block that always rolls back. The batch system itself does not offer a built-in "disposable" or "rollback" mode because the decision to discard results is a caller-level concern, not a batch-level one. `_ensure_batch` was moved inside the service layer's `transaction.atomic()` so that it participates in rollback rather than leaking orphan Batch rows. If a second caller emerges with the same execute-then-discard need, consider extracting a shared `rollback_transaction()` context manager as a utility — but do not add rollback semantics to the batch model itself.


### Evidence Is Atomic With The Write
----
RID: `req-grid-service-batch-evidence`

Status: `Implemented`

The batch's record of an operation is evidence other parts of the grid rely on. It commits with the write it describes, or neither commits.

#### Status Details
Implemented in the service write pipeline, which the GRIFT importer writes through (Issue# 322 - tap; Issue# 896 - tap, finding 3, holds the review). `_record_provenance` in `tap_grid/services/_impl.py` raises when the event cannot be written or when there is no batch row to write it in; the pipeline holds the save and the record in one savepoint and reports the failure as `evidence_not_recorded`, and `write_batch` rolls the batch back on it as on any failed operation.

Before this, the pipeline caught any exception from recording, logged it and continued, and the recording function returned nothing when the batch row could not be found, so a write could commit with no record of it while reconciliation and candidate derivation read those records as proof of what a batch touched (`spec-grid-reconcile.md`).

`record_batch_event` itself still returns nothing when it has no batch, for callers outside the write pipeline; the pipeline is what treats that as a failure. The spine stamp rule 4 speaks of is `req-grid-entity-batch-pointers`, built with Issue# 323 - tap: a re-observation's record is its `observe` event and the observed pair on the entity row.

#### Implementation
1. Recording an operation's event happens inside the operation's transaction.
2. If the record cannot be written, the operation fails and its write rolls back. In a multi-operation batch the failure is attributed to that operation and the batch rolls back (`req-grid-service-batch-tx`).
3. An operation that reaches the recording step with no batch, or with a batch that does not exist, fails; it does not skip the record.
4. The same holds for an operation classified re-observed unchanged (`req-grid-history-reobservation`): however that observation is recorded, it is recorded atomically with the spine stamp it accompanies.
5. This requirement covers the service write pipeline and the GRIFT importer. Retirement already has it (`req-grid-flip-retirement-4`, `req-grid-service-delete-reason`).

#### Development
Best-effort recording was reasonable while the event log was a convenience. It became evidence when reconciliation started reading it, and evidence that can silently be missing reads as absence.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-batch-evidence-1 | Failure Rolls Back The Write | Implemented | With event recording made to fail, a create, a patch and a replace each fail and leave the object as it was. | `tap_grid/tests/test_write_classification.py`: `test_a_failed_record_rolls_back_the_write` |
| req-grid-service-batch-evidence-2 | No Batch, No Write | Implemented | An operation that reaches recording with no batch in context fails rather than committing unrecorded. | `tap_grid/tests/test_write_classification.py`: `test_no_batch_no_write` |
| req-grid-service-batch-evidence-3 | Import Covered | Implemented | A GRIFT batch whose event recording fails for one object is rejected whole. | `tap_grid/tests/test_write_classification.py`: `test_import_with_a_failed_record_is_rejected_whole` |
| req-grid-service-batch-evidence-4 | Every Committed Write Has A Record | Implemented | After any committed batch, every object it changed has an event naming that batch. | `tap_grid/tests/test_write_classification.py`: `test_every_committed_write_has_a_record` |

### Set-Based Batch Execution
----
RID: `req-grid-service-batch-setbased`

Status: `In Development`

`write_batch` runs every operation through `_execute_write_pipeline` one at a time. Each one loads its target, takes its own locks, checks the caller's capability, runs a savepoint, saves its typed row through `save()`, writes its history row and its batch event, and reloads the batch to record it. That is about eighteen statements and ten milliseconds per written row, whatever the batch size. A collector run of 20,000 Qualys detections (141,606 rows) takes 25 minutes to load and 28 minutes to re-observe unchanged (Issue# 1443 - tap, measured 2026-11-29 on a synthetic load through `qualys_load`). The cost is linear in rows. No batch size, chunking or parallelism in a plugin can reduce it, because the work is per row inside core.

This requirement adds a second engine to `write_batch`: the **set engine**. It does the same work over the whole batch at once. It reads what the batch needs in one query per table, takes its locks in one statement, decides each operation in memory, and writes each table's rows in one statement. The per-operation pipeline stays as the reference engine and the engine for everything the set engine does not take. Nothing a caller or a reader can observe changes except the time and the statement count. That covers results, rows, versions, history, FLIP, spine pointers, batch events, consistency failures and error codes.

This is the fix for Issue# 1443 - tap. Every collector that imports through GRIFT gets it with no change to the collector.

#### Status Details

In Development (make-it-fast, 2026-11-30). Proposed by make-it-fast, Q91a, 2026-11-29; per-batch authorization ruled Q92b the same day. Build step 1, set-based resolution (`req-grid-import-grift-setresolve`), is built down-scoped: batched lookups under one authorisation per capability, the identity locks in one statement, and the per-object search kept. Its single-statement set search is backlogged with the rest (make-it-fast Q103a). Steps 2 to 4, the engine itself, were backlogged as Issue# 1449 - tap (make-it-fast Q99b, 2026-11-30). The backlog was lifted on 2026-12-04 (make-it-fast Q146), with a step 0 added in front: the existing-capability pass (rules 15 to 18, Issue# 1600 - tap). It moves the per-operation pipeline's own per-row writes onto the bulk calls Django and django-simple-history already provide, and measures the result, before any purpose-built engine code is written (make-it-fast Q147a, 2026-12-04). Steps 2 to 4 are built after it, if its measurement still calls for them. Two gates come before they are built: a measurement of the share of real batches the engine could take (Issue# 1601 - tap), and a trial of step 2 alone against a real load. The measurement this design is sized against is in Issue# 1443 - tap. The harness that produced it is kept with the make-it-fast session and is re-run against the built engine to show the effect (rule 14).

#### Implementation

**Engine selection.**

1. `write_batch` chooses an engine once per batch, before any write. The set engine takes a batch when every operation in it is `create_node`, `replace_node`, `patch_node`, `create_edge`, `replace_edge` or `patch_edge` on a set-eligible type (rule 2), no entity is the target of more than one operation in the batch, and no update-shaped operation changes a value a unique field or unique constraint of its type covers. Every other batch runs on the per-operation engine. That includes any batch with a delete, a retirement, a cascade, a repeated target or a unique-value change. A unique-value change is order-dependent. If one operation frees a value and a later one reuses it, or two rows swap values, the per-operation engine may succeed or fail on the order of its writes. Distinct targets alone do not make the operations independent. So the first set engine declines those batches rather than reasoning about write order (PR# 1444 - tap, Codex).
2. A type is **set-eligible** when its model class inherits every persistence and validation hook from `BaseModel` (or from `Edge`) without overriding any: `save()`, `delete()`, `validate()`, `clean()`, `full_validate()`, `full_clean()`, `prepare_for_write()`, `validate_unique()` and `validate_constraints()`. It must also declare no hotlinks, and every field validator must be a value-only validator from the allowlist the registry holds: Django's built-in validators and TAP's JSON-schema validator. An override is where a type reads the grid or keeps state outside its row. `Dimension` is the example in core: its `validate()` reads the live vocabulary, and a `post_save` receiver clears that vocabulary's cache. A check over the same function, run before any of the batch is persisted, can see a different grid than it sees per operation. So the set engine supports a narrow set of types and declines the rest by name. The check is mechanical: the registry reads it from the class at registration. A type with its own `save()` has behaviour the set engine would skip, so it always runs per operation. A type is also ineligible while any `pre_save`, `post_save`, `pre_delete` or `post_delete` receiver is connected for it other than TAP's history recorder as its own `post_save` handler (rule 16 says where that exemption holds). The history recorder's own `pre_create_historical_record` filler (`fill_history_row`) is called by the set engine directly, for each history row it writes. The set engine's bulk statements send no signals, so a receiver would run on one engine and not the other. The check reads the connected receivers at engine selection, not a list kept by hand. The same holds for the rows the set engine writes beside the typed row: a type is ineligible while any receiver is connected to `pre_save`, `post_save`, `pre_create_historical_record` or `post_create_historical_record` for its history model other than `fill_history_row` on the two historical-record signals, or any receiver is connected to `pre_save` or `post_save` for the spine model `Entity` other than `live_dimensions.invalidate_entity` on `post_save`, and no batch is taken while one is connected for `BatchEvent`. Those are the receivers rule 16 accounts for by name, each only on the model and signal named: the test is one test, read by both engines. The set engine's bulk history and event writes send none of those signals either (rule 16; PR# 1611 - tap, Codex). A plugin needs no declaration to be eligible, and it cannot declare itself eligible.
3. The choice is explicit, never silent. `BatchWriteResult` carries `engine: "set" | "per_operation"`, and on `per_operation`, the first reason the set engine declined (`verb:<verb>`, `type:<slug>`, `repeated_target:<entity_id>`, `unique_change:<slug>`, `receiver:<name>`, `forced`). A `type:<slug>` reason names the hook, receiver, hotlink or validator that made the type ineligible. The batch's `metadata` records the same pair under the key `write_engine`, so a batch that took the slow road says so in its own record. It is `metadata` and not `description_json`, which holds only what the caller supplied, in a fixed two-key shape (`req-grid-service-batch-metadata-4`; maintainer ruling Q164, 2026-12-04). The pair is written when there is a reason to give: a batch that ran buffered with nothing forced writes nothing. A batch may be written by several calls. Only a call that reports a reason writes the key, so the key holds the pair of the latest call that had one, and a later call with no reason leaves it as it is. Its presence says at least one call did not take the default road (maintainer ruling Q165c, 2026-12-04).
4. A setting, `TAP_GRID_WRITE_ENGINE`, forces the engine: `auto` (the default, rule 1), `per_operation`, or `set`. A fourth value, `per_row`, runs the per-operation engine with every write issued at its own operation, as it was before the existing-capability pass (rule 16). `set` fails a batch the set engine cannot take with `set_engine_declined` and the reason, rather than falling back. Tests use it to hold each engine to the same suite (rule 13).

**What the set engine does, in order, inside the batch's one `transaction.atomic()`.**

5. **Authorize once per capability.** A set-engine batch decides authorization at exactly two points, the same two for every capability it needs (`grid.write`, and `grid.read` where it resolves identities). The first is before its first read, with the same `policy.authorize` the per-operation decorators call. The second is at its commit chokepoint, with the stateless backstop (`req-tap-auth-policy-8`), once per capability rather than once per row. Nothing is cached across batches, calls or threads.

   The precise effect of a revocation:
   - committed before the batch's commit-time backstop: it rejects the whole batch, and nothing is written;
   - committed after it: it applies from the next batch, including a revocation that lands in the gap between the backstop and the transaction's commit.

   A revocation never splits a batch, because a batch is all-or-nothing (`req-grid-service-batch-tx`). The per-operation engine keeps its per-row checks and its commit backstop, so on both engines the batch rolls back whole when the revocation is committed before the commit backstop. A batch is the unit of authorization, as it is already the unit of commit and rollback (ruled 2026-11-29, make-it-fast Q92b; decision points made precise after PR# 1444 - tap, Codex).
6. **Read the batch row once.** The batch's `Batch` row is read once, and every event the batch records names it. `record_batch_event` is not called per operation.
7. **Lock in one statement per kind.** The identity locks the batch needs (`req-grid-entity-natural-key`) are claimed with `claim_identity_keys` (`req-grid-entity-identity-lock`): one statement for the node keys and one for the edge keys, each in ascending `key_hash` order. Row locks on existing targets and on edge endpoints are taken in one `SELECT … WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE`. Both engines already take the identity locks first and sorted (`_take_identity_locks`, Issue# 943 - tap), so those cannot cycle between them. The per-operation engine takes row locks operation by operation, each in ascending id order (`_lock_rows`). So two per-operation batches touching the same rows in different operation orders can already deadlock, and Postgres fails one of them. The set engine takes all of a batch's row locks in one global ascending order. That is no worse against a per-operation batch, and two set-engine batches cannot cycle at all. Row locks take no slot in PostgreSQL's shared lock table, and identity claims are row locks too, so no lock a batch takes grows that table with the batch's size (Issue# 1348 - tap).
8. **Load what exists, per table.** For each entity type in the batch, it loads the existing `Entity` rows, the typed rows and, for edge types, the existing edges between the batch's endpoints, in one query per table, keyed by id.
9. **Decide each operation in memory, with the pipeline's own code.** It runs each operation through the same functions the per-operation engine uses, against the loaded rows:
   - payload handling (`req-grid-service-write-payloads`, keep-absent, explicit-null);
   - the model's write hook (`BaseModel.prepare_for_write`);
   - `full_validate` and the edge property schema;
   - OCC (`req-grid-service-batch-occ`);
   - FLIP stamping (`req-grid-flip-change`);
   - the classification into created, changed or re-observed unchanged (`req-grid-history-reobservation`).

   The operations are decided in operation order, and the engine stops at the first one that fails, as `write_batch` does today. The `BatchWriteResult` then holds the results up to and including that failure, with the same codes and paths. Each operation's outcome is a plan of the rows it writes, and the `WriteResult` it returns. These are extracted from the pipeline into functions both engines call. They are not reimplemented, so there is one definition of each rule.
10. **Check uniqueness as a set.** Field and constraint uniqueness, which `full_clean` checks with one query per row and constraint, is checked with one query per type and constraint over the batch's values. Duplicates within the batch are found in memory. A violation produces the same `validation_error` on the same operation.
11. **Write each table once.** Nodes go before edges, and new rows before changed rows. Each of these is one statement per table:
    - new `Entity` rows;
    - new typed rows;
    - updated typed rows and the `Entity` version, `updated_at` and pointer moves of changed operations;
    - the `last_observed_*` and collection-window stamp of every re-observed-unchanged operation (`req-grid-entity-batch-pointers` rule 3);
    - one history row for every created or changed object (`TapHistoricalRecords`, with the batch id, user and FLIP map the per-operation save would have written);
    - every `BatchEvent` (`create`, `update`, `observe`, `link`).

    "One statement per table" means one statement per table per chunk. A chunk is sized so that the statement stays under the backend's bind-parameter bound (PostgreSQL's 65,535 parameters, divided by the table's column count). The size is derived, not configured. Every chunk runs in the batch's one transaction, so the batch is still all-or-nothing. Rows are correlated with their operations by the client-generated ids the batch already carries (UUIDv7), never by the order a database returns rows in. Each row's natural key (`req-grid-entity-natural-key`) is derived in memory and written in the same set statements. The engine writes typed rows through `BaseModelQuerySet.bulk_create` and `bulk_update`, so the write guard those methods carry runs for it as for any other caller (amended 2026-12-04, make-it-fast Q147b; this rule first went around them). What made that possible is rule 18: their key maintenance (`_copy_keys_to_spine`) no longer issues one statement per row. History rows are written by one bulk insert per history model, and each is filled by the same `fill_history_row` the history recorder's signal calls. Rule 15 says why simple-history's own `bulk_history_create` is not the call (PR# 1684 - tap, Grok).

    Two checks that `save()` runs per row run once per type and once per batch here, before the first write: the model version guard, and the write-scope guard (`enforce_service_write`, `tap_grid/write_guard.py`), which fails a graph-row write made outside the service layer. The write-scope guard checks no capability. The capability re-check at commit is rule 5's backstop, a separate check that stays where rule 5 puts it. Every step `BaseModel.save()` and `Edge.save()` perform is listed in the set engine's source beside the set-engine step that does it: the write-scope guard, the version guard, entity creation and type check, spine sync, FLIP and history. A test pins that list against the steps the two `save()` methods actually call, so a step added to `save()` without a set-engine counterpart fails CI instead of running on only one engine.
12. **Then the consistency phase, unchanged.** The pre-commit consistency phase (`req-grid-service-batch-precommit-consistency`) runs over the same touched set and attributes failures the same way. Its seam does not move.

**Equivalence is the contract.**

13. For any batch both engines can take, the set engine and the per-operation engine produce the same thing. That covers the same `BatchWriteResult` (successes, errors, codes, paths, states, in operation order) and the same committed rows: entity, typed, edge, history, FLIP map, version, spine pointers and batch events. Generated ids and timestamps are excepted, and the batch's own engine fields. A failure anywhere rolls the whole batch back, as `req-grid-service-batch-tx` already requires. The proof is a differential test. It runs one corpus of batches through each engine on a fresh grid and compares the grids row by row. It compares every table in the database, not a chosen list, so a side effect the set engine skipped shows up as a difference wherever it would have written. The corpus covers creates, replaces, patches, keep-absent, explicit nulls, first assertions, spine-only changes, OCC conflicts, re-observation, edge endpoints by key, hotlink failures, validation failures and uniqueness violations. The existing service, history, FLIP and GRIFT suites also run once per engine through `TAP_GRID_WRITE_ENGINE`.
14. **The speed is measured, not asserted.** The make-it-fast harness re-runs the Issue# 1443 - tap loads (200 and 1,000 hosts, on a fresh grid, first load and re-load) against both engines. It posts on that issue the wall time, Python time, time inside SQL, statement count, peak memory, and the share of batches that chose each engine, beside the baseline. The structural property is tested in CI: a set-engine batch issues no statement per operation. A test counts the statements for batches of 10, 1,000 and one more than a chunk boundary, of the same shape. Any difference between the counts must be explained by the number of chunks per table, and nothing else.

**The existing-capability pass comes first (step 0).**

15. **The per-operation engine's batchable writes go through existing bulk calls.** Three of the writes the per-operation pipeline issues for every operation need nothing from the database that a later operation of the same batch reads back. The pipeline buffers them in the batch and writes each buffer with a call that already exists:
    - every `BatchEvent` the pipeline records (`create`, `update`, `observe`, `link`), with `BatchEvent.objects.bulk_create`, in operation order;
    - the `last_observed_*` and collection-window stamp of a re-observed-unchanged operation (`req-grid-entity-batch-pointers` rule 3), with one queryset `update()` over the ids that share a collection window;
    - the history row of a created or changed object. simple-history's recorder still builds the row at the object's own operation and sends `pre_create_historical_record` there, so `fill_history_row` sets its copies, event time and batch from that operation's stash (`stash_history_copies`) exactly as before. Only the insert waits: the history base model hands the built row to the buffer, and a flush inserts each history model's rows with Django's `bulk_create`. So each row holds the values, the history date and the stash its operation had when it saved, never the values a later operation of the batch left on the object. simple-history's own `bulk_history_create` is not used: it builds its rows from the objects as they stand when it is called and sends no `pre_create_historical_record`, so it would need the filler called by hand and could not keep one object's two writes apart. These limits keep the waiting insert equal to the immediate one (PR# 1684 - tap, Codex and Grok). Only the recorder's plain insert of the operation's own history row waits. A history save that names a database, or that a database router would send anywhere but the batch's database, is written at once, and the rows that do wait are inserted on that database by name, at the flush and in the row-by-row fallback; so is a history row some other code saves, and a history row of any model other than the operation's type, since the limits of rule 16 were read for that type only. The row is taken with its JSON values copied, so it holds what its operation gave it even if the object is changed in place before the flush. A type whose recorder tracks many-to-many fields is not buffered, because the recorder writes their history rows straight after the history row's save and they point at it. And nothing is taken between a flush and the next operation's own writes, so a row saved there is inserted at once. `post_create_historical_record` is sent by the recorder before the buffered insert; the pipeline connects nothing to it, and a type with a receiver on it other than the ones rule 16 accounts for by name is not buffered.

    The typed row and the `Entity` row are still written by `save()` at their own operation, because a later operation reads them: an edge locks and loads the endpoints the batch created. Moving those is steps 2 to 4.
16. **A buffer is flushed before anything can read it.** The buffers are written, in the order events, stamps, history:
    - before any operation that is not a `create_*`, `replace_*` or `patch_*`. A delete, a retirement and a cascade write their own events and history rows at once, and those must land after the rows of the operations before them;
    - before a new edge loads its endpoints, when the edge model has a hook override or a receiver of its own: the edge keeps the endpoint rows it loaded, and such a hook or receiver may read them (PR# 1667 - tap, Codex). A plain edge reads only an endpoint's liveness and type, which no buffered write changes;
    - before an operation whose target already has a buffered write in this batch. The per-operation engine accepts a repeated target. A later operation on the same object reads the stored collection window to report an older read arriving late (`req-grid-entity-collection-time`), and a changed save writes the same spine columns a buffered stamp holds. Flushing first keeps both in operation order (PR# 1611 - tap, Codex);
    - before an operation on a type that overrides any hook rule 2 names, or that has a `pre_save` or `post_save` receiver connected other than the history recorder. The operation saves three rows, so the receivers read are those connected for the typed model, for the spine model (`Entity`) and for the type's history model, the last including `pre_create_historical_record` and `post_create_historical_record` other than `fill_history_row`. One core receiver on `Entity` is accounted for by name and does not count: `live_dimensions.invalidate_entity`, which reads nothing from the grid and acts only on a Dimension's row, a type that is never buffered (PR# 1660 - tap, Codex). Each accounted-for receiver is exempt only where it is connected by design: TAP's one history recorder (declared on `BaseModel` and inherited by every type), as its own `post_save` handler on a `BaseModel` type, `fill_history_row` on the two historical-record signals, `invalidate_entity` on `Entity`'s `post_save`. Found on any other model or signal, it counts like any receiver (PR# 1667 - tap, Grok). Rule 2 reads both from the class and from the connected receivers, and the pass uses the same test. Such a hook or receiver runs inside the operation's `save()` and may read the grid, including the events, the history and the stored collection window an earlier operation left, so it must see what the unbuffered pipeline would have written by then. That operation's own event, stamp and history row are not buffered either: they are written at the operation, as `per_row` writes them, because a receiver that runs after the history recorder may read the row its own operation just wrote (PR# 1611 - tap, Codex and Grok);
    - before the pre-commit consistency phase (`req-grid-service-batch-precommit-consistency`);
    - before a dry run rolls back, so a dry run meets any failure the flush would raise;
    - before a failed operation's result is reported. A write still in a buffer could be the one the unbuffered pipeline would have failed on first, at an earlier operation, and the batch must report that failure and not the later one (PR# 1611 - tap, Codex).

    A flush that fails does not report the failure of a whole buffer, and it does not look only inside the buffer that failed. The three buffers are written one after another, so the first to fail need not hold the earliest failing operation. The engine undoes the flush to a savepoint and writes everything pending from all three buffers row by row, in operation order, each operation's writes in the order the unbuffered pipeline issues them. The first write that fails names the operation. That operation carries the error, with the code the unbuffered pipeline gives it, and the results end there. If every row succeeds, the failure belonged to the bulk statement and not to any row. The rows are then written, by that row-by-row pass, exactly as `per_row` would have written them. The batch goes on, and the engine logs that a bulk flush failed and its rows were written singly, with the error the bulk statement raised (maintainer, Q153a, 2026-12-04). That keeps the result equal to `per_row`, which would have written the same rows one at a time and succeeded. The row-by-row pass is the only second attempt: a row that fails in it fails the batch, and nothing is tried a third time.

    Every flush runs in the batch's one `transaction.atomic()`. A pending write that fails in the row-by-row pass fails the whole batch, and nothing is applied without its record (`req-grid-service-batch-evidence`).

    **The bulk calls send no signals, so a batch is buffered only when no receiver would miss one.** A per-row insert of a `BatchEvent` or a history row sends `pre_save` and `post_save` for that model, and the history recorder sends `pre_create_historical_record` and `post_create_historical_record`. `bulk_create` sends none of them, and the observe stamp is a queryset `update()` on both paths, which never did. So the engine reads the connected receivers, as rule 2 reads them for the set engine, in two scopes. Batch-wide, at the start of a batch: if any receiver is connected to `pre_save` or `post_save` for `BatchEvent`, the whole batch runs unbuffered, and `BatchWriteResult` and the batch's `metadata` say so with the reason `receiver:<name>` (rule 3). Every operation writes a batch event, and that receiver may read anything the operations before it wrote, so the history rows and observe stamps of rule 15 are not buffered either. Per operation: a receiver other than the ones the flush rule above accounts for by name stops buffering, by that flush rule, for every operation it is connected for. A receiver on a type or on that type's history model is connected for that type's operations only, so the other types' operations in the batch stay buffered. A receiver on `Entity` is connected for every operation, because every operation saves a spine row, so nothing in the batch is buffered while it is connected. In both cases this pass reports no reason of its own, because no signal is missed. The set engine's decline of such a type, and the reason rule 3 requires for it, are rule 2's and are not changed by this (PR# 1667 - tap reviews 3 and 4, Codex and Grok). A receiver connected with no sender counts for every sender. Core has two today, the run checks `tap_cares` connects to `pre_save` (`refuse_foreign_self_owner`, `refuse_bad_conclusion`). Each returns at once for an instance that is not a run row (`RunMixin`), so on every other model it checks nothing. This pass connects them to the run types, every concrete `RunMixin` type including one a plugin defines, so they stop counting for other models. No row loses a check it has today, and a test holds that: every concrete run type has both receivers connected (PR# 1611 - tap, Grok). With `TAP_GRID_WRITE_ENGINE=per_row` nothing is buffered. That value exists so rule 13's differential test can hold the buffered pipeline to the unbuffered one, table by table, with generated ids and timestamps excepted. Within one entity, the order of its history rows and of its events is compared and must be the same.
17. **The pass is measured piece by piece, and the measurement decides what is built next.** Each of the three buffers, and rule 18's change, lands with its own run of `manage.py grift_bench` (200 hosts, first load and re-load) posted on Issue# 1443 - tap beside the run before it: wall time, time in SQL, Python time and statements per row. When the pass is complete, the same figures decide whether steps 2 to 4 are still worth building, and that decision is the maintainer's.
18. **Spine key maintenance is one read and only the writes that are needed.** `_copy_keys_to_spine` reads the stored spine keys of the rows it was given in one query, derives each row's key in memory, and writes only the rows whose key differs. A bulk write whose keys are already right, the usual case, costs one statement for its key maintenance whatever its size. The result on the spine is unchanged (`req-grid-entity-natural-key-19`).

#### Development

**Why a second engine and not a faster pipeline.** The per-operation pipeline's cost is its shape: one operation, then its reads, then its writes. Caching inside it removes some reads but keeps one `save()`, one history insert and one event insert per row, and the profile puts about 60% of the time in Python per row besides. Only a set shape removes both. Keeping the per-operation engine is what makes the set engine safe to build. It is the reference the differential test compares against, and it takes every batch shape the set engine does not.

**Why selection is per batch.** Splitting one batch across both engines would reorder its writes and give it two lock orders. A whole batch on one engine keeps `req-grid-import-grift-ordering` and the lock order simple.

**Why eligibility is read from the class.** A declared flag can be wrong. An override of `save()` is the exact thing the set engine would skip, and the class shows it.

**Why existing calls first.** `bulk_create` and `bulk_update` are written, tested and maintained by other people, across many more databases and shapes than TAP will meet. A purpose-built engine is TAP's to keep correct for ever. So the pass that uses only those calls runs first and is measured, and the purpose-built steps are built for whatever cost is still there afterwards (maintainer, make-it-fast Q147a, 2026-12-04). The profile behind this is on Issue# 1600 - tap: the event insert, the history insert and the row saves are about half the time of a first load.

**Build order.** The existing-capability pass is step 0 (rules 15 to 18). The unbuffered pipeline (`TAP_GRID_WRITE_ENGINE=per_row`) is the reference the pass is held to (rule 16). The set engine is then built in four steps, and the per-operation engine is the reference it is held to throughout (rule 13):
1. set-based resolution (`req-grid-import-grift-setresolve`);
2. the unchanged re-observation path: one stamp statement and its `observe` events;
3. creates;
4. changed writes.

Each step lands with its share of the differential corpus and its own measurement on the Issue# 1443 - tap harness, so the speedup is shown step by step rather than claimed at the end.

**Locks are tested, not argued.** Sorted locks avoid the cycles that sorted locks can avoid. They do not prove that no deadlock is possible. The concurrency tests therefore run two writers at once in each of these cases: set against set, set against per-operation, competing natural-key creates of the same object, an OCC conflict, and a write racing the retirement of one of its edge endpoints. Each case asserts that both writers end committed or cleanly refused.

**What it costs.** One more place where the write rules are executed, held to the per-operation engine by rule 13, and each rule's code extracted once so both engines call it (rule 9). The risk is that the two engines drift. The differential test and the per-engine suite runs are what stop it, so a change to a write rule that breaks either one fails CI.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-batch-setbased-1 | One Engine Per Batch | Proposed | `write_batch` chooses the engine once per batch. A batch of only create, replace and patch operations on set-eligible types, with no repeated target and no change to a unique-covered value, runs on the set engine. Any other batch runs per operation. | Rule 1. |
| req-grid-service-batch-setbased-2 | Eligibility From The Class | Proposed | A type is set-eligible exactly when its model inherits every hook rule 2 names unchanged, declares no hotlinks, uses only allowlisted field validators, has no save or delete receiver other than TAP's history recorder as its own `post_save` handler, has no receiver other than `fill_history_row` (on the two historical-record signals) connected to the four signals rule 16 names for its history model, and no receiver other than `live_dimensions.invalidate_entity` (on `post_save`) is connected to `pre_save` or `post_save` for the spine model `Entity`. No batch is taken while one is connected for `BatchEvent`. `Dimension` is ineligible, and the reason names its `validate()` override. | Rule 2. PR# 1444 - tap reviews 2 (Grok) and 3 (Codex). |
| req-grid-service-batch-setbased-3 | The Engine Is Reported | Proposed | `BatchWriteResult.engine` names the engine that ran for that call and, for `per_operation`, `BatchWriteResult.engine_reason` gives the first reason the set engine declined. A call that has a reason also writes the pair to `write_engine` in the batch's `metadata`; a call with no reason writes nothing there. So on a batch several calls wrote, the stored pair is the latest call's that had a reason, and it can differ from the result of a later call that had none. | Rule 3. No silent fallback. |
| req-grid-service-batch-setbased-4 | The Engine Can Be Forced | Proposed | `TAP_GRID_WRITE_ENGINE=per_operation` runs every batch per operation. With `set`, a batch the set engine cannot take fails with `set_engine_declined` and its reason, and writes nothing. | Rule 4. |
| req-grid-service-batch-setbased-5 | One Authorization Per Capability | Proposed | A set-engine batch calls `policy.authorize` once per capability before its first read, and the backstop re-checks once per capability at commit. An actor without the capability is refused with nothing written. A revocation committed before the batch's commit-time backstop rejects the whole batch on either engine. One committed after that backstop applies to the next batch. | Rule 5. Ruled Q92b, 2026-11-29. Includes a revocation-during-batch test on both engines. |
| req-grid-service-batch-setbased-6 | Locks In One Statement, In Order | Proposed | Identity locks are claimed through `claim_identity_keys` (`req-grid-entity-identity-lock`), one statement for node keys and one for edge keys, each in ascending `key_hash` order, and row locks in one statement in ascending id order across the whole batch. Each holds the same set of locks the per-operation engine would. Two set-engine batches over the same rows in opposite operation orders both commit, with no deadlock. | Rule 7. |
| req-grid-service-batch-setbased-7 | Same Grid, Either Engine | Proposed | The differential test runs its corpus through both engines on fresh grids and finds the same results and the same committed rows, generated ids and timestamps excepted. | Rule 13. |
| req-grid-service-batch-setbased-8 | Suites Pass On Both Engines | Proposed | The service write, batch, history, FLIP, hotlink and GRIFT import suites pass with `TAP_GRID_WRITE_ENGINE=set` forced where the set engine can take the batch, and with `per_operation`. | Rule 13. |
| req-grid-service-batch-setbased-9 | No Statement Per Operation | Proposed | Set-engine batches of 10, 1,000 and one more than a chunk boundary, of the same shape, issue statement counts that differ only by their number of chunks per table. | Rules 11 and 14. PR# 1444 - tap review 3 (Codex). |
| req-grid-service-batch-setbased-10 | Speed Measured On The Reference Load | Proposed | The Issue# 1443 - tap loads are re-run on both engines. Wall time, Python time, SQL time, statements, peak memory and engine shares are posted on that issue, beside the baseline. | Rule 14. |
| req-grid-service-batch-setbased-11 | One Definition Of Each Rule | Proposed | Payload handling, the write hook, validation, OCC, FLIP and the classification run through functions both engines call. Neither engine has its own copy. | Rule 9. |
| req-grid-service-batch-setbased-12 | Every Save Step Has A Counterpart | Proposed | A test pins the steps `BaseModel.save()` and `Edge.save()` call against the set engine's listed counterparts. A step added to either `save()` without one fails. The differential test compares every table, not a list. | Rules 11 and 13. PR# 1444 - tap review 2 (Grok). |
| req-grid-service-batch-setbased-13 | Order-Dependent Batches Decline | Proposed | A batch whose update changes a unique-covered value runs per operation with `unique_change:<slug>`. The corpus includes freeing and reusing a unique value, a swap, and several failures where operation order decides which one is reported. Each gives the per-operation engine's result. | Rules 1 and 9. PR# 1444 - tap review 3 (Codex). |
| req-grid-service-batch-setbased-14 | First Failure, In Order | Proposed | A set-engine batch with several invalid operations reports exactly the results the per-operation engine reports: every result up to and including the first failure in operation order. | Rule 9. |
| req-grid-service-batch-setbased-15 | Concurrent Writers | Proposed | Each concurrency case in Development ends with both writers committed or cleanly refused, never deadlocked or partly written: set against set, set against per-operation, competing natural-key creates, an OCC conflict, and an endpoint retirement. | PR# 1444 - tap review 3 (Codex). |
| req-grid-service-batch-setbased-16 | Buffered Events, Stamps And History | Proposed | With `TAP_GRID_WRITE_ENGINE` at `auto` or `per_operation`, a batch of create, replace and patch operations that needs no flush before its end (distinct targets, and no type that rules 15 and 16 leave unbuffered: a hook override, a receiver other than the ones rule 16 accounts for by name, or many-to-many history) inserts its batch events, its observe stamps and its history rows with a number of statements that does not grow with the number of operations, other than by chunk. Each history row holds its own operation's values when one object is written twice in a batch. The bound covers the history rows a database router leaves on the batch's database; rule 15 writes any other at once. | Rule 15. |
| req-grid-service-batch-setbased-17 | Flushed Before It Is Read | Proposed | The buffers are written before a delete, retirement or cascade operation, before an operation on a target that already has a buffered write, before a new edge loads its endpoints when the edge model has a hook override or a receiver of its own, before an operation on a type that overrides a hook rule 2 names or has a save receiver other than the ones rule 16 accounts for by name (on the typed model, on `Entity` or on the type's history model), before the pre-commit consistency phase, before a dry run rolls back, and before a failed operation's result is reported. When a bulk flush fails, everything pending from all three buffers is written row by row in operation order. A row that fails there fails the batch, nothing is written, and the failure is reported on that row's operation. Where an injected failure hits only the bulk statement and every single row succeeds, the rows are written, the bulk failure is logged, and the batch goes on to the outcome `per_row` gives it: success where `per_row` succeeds, and where the flush came before reporting an operation that had already failed, that operation's failure and a rolled-back batch. An operation on a type with a save receiver other than the ones rule 16 accounts for by name writes its own event, stamp and history row at the operation. | Rule 16. PR# 1611 - tap review 1 (Codex). |
| req-grid-service-batch-setbased-18 | Buffered Equals Per Row | Proposed | The differential test runs its corpus with `TAP_GRID_WRITE_ENGINE=per_row` and with `per_operation` on fresh grids and finds the same results and the same committed rows in every table, generated ids and timestamps excepted, with each entity's history rows and events in the same order. The corpus includes an unchanged observation followed by a changed patch of the same object, an operation whose hook reads an earlier operation's history, an injected event-insert failure at an earlier operation than a validation failure, an injected history-insert failure at an earlier operation than an injected event-insert failure, a typed model's `post_save` receiver that reads an earlier operation's history, and one connected after the history recorder that reads its own operation's history row. | Rules 13 and 16. PR# 1611 - tap review 1 (Codex). |
| req-grid-service-batch-setbased-19 | The Pass Is Measured | Proposed | Each buffer and the spine key change is posted on Issue# 1443 - tap with its `grift_bench` figures beside the run before it. | Rule 17. |
| req-grid-service-batch-setbased-20 | Spine Keys In One Read | Proposed | `BaseModelQuerySet.bulk_create` and `bulk_update` of 10 and of 1,000 rows whose spine keys are already right issue the same number of statements for key maintenance. A row whose key differs is still corrected. | Rule 18. |
| req-grid-service-batch-setbased-21 | No Receiver Misses A Signal | Proposed | Two scopes. Batch-wide: while any receiver is connected to `pre_save` or `post_save` for `BatchEvent`, the whole batch runs unbuffered, and `BatchWriteResult.engine_reason` and `write_engine` in the batch's `metadata` say `receiver:<name>`; the set engine declines such a batch with the same reason. Per operation: an operation on a type is never buffered, and the buffer is flushed before it, while a receiver other than the ones rule 16 accounts for by name, each on its own model and signal, is connected to `pre_save` or `post_save` for the type, for `Entity` or for the type's history model, or to `pre_create_historical_record` or `post_create_historical_record` for that history model; the operations it is not connected for stay buffered (a receiver on `Entity` is connected for every operation) and this pass reports no reason for it. The two `tap_cares` run checks are connected to every concrete run type and to no other model, and a test fails a run type without them. | Rule 16. PR# 1611 - tap reviews 1 and 2 (Grok); PR# 1667 - tap review 3 (Codex, Grok). |

#### Future

Batches with deletes, retirements and cascades stay on the per-operation engine. A set path for them is a later requirement, written when a measured load needs it.

### The Write Matrix
----
RID: `req-grid-service-batch-matrix`

Status: `In Development`

The write matrix is a corpus of small write-path scenarios, ordered from the situations most likely in real use to the rare ones. It is the scenario corpus of the buffered per-operation engine (`req-grid-service-batch-setbased` rules 15, 16 and 18), and it holds the scenarios for two features that build on that engine and are not built yet. It exists so that coverage of the write path is chosen from a stated list of situations, and so that a change to how the engine buffers is held to the unbuffered pipeline by more than the cases its author thought of.

#### Status Details

In Development (make-it-fast, 2026-12-04, Issue# 1600 - tap). The corpus, its loader, its reference model, its kit and its tests are written. The tests run and pass in the fast lane (first run 2026-12-05). Every criterion below stays Proposed until the test that holds it carries its marker.

#### Implementation

1. **Where it lives.** The scenario files, their schema, the loader and the reference model are in `tap_grid/write_matrix/`. The kit that runs a scenario is `tap_grid/tests/write_matrix_kit.py`, beside the tests, because it calls the write surface directly as a test does. The scenarios for the two unbuilt features are in `tap_cares/write_matrix/`, in the same format and read by the same loader.
2. **Three areas.** Area A is the buffered per-operation engine. Area B is parallel import inside a run (`req-tap-cares-collector-parallel`). Area C is a cancel or a deadline during a run (`req-tap-cares-cancel-parallel-import`, `req-tap-cares-cancel-threads`). A scenario's id is its area and a number (`A-07`), and the ids of an area have no gap.
3. **Scenarios are data.** A scenario is an entry of a `<family>.matrix.toml` file, one family per file. The loader validates every file against `tap_grid/write_matrix/matrix.schema.json` when it reads it, and refuses a file that does not fit. It also refuses what the schema cannot state: a call with no expectation, an edge onto a node the scenario never wrote, a fault on an object the scenario never writes, and a scenario with the shape of another area.
4. **What an area A scenario says.** Its calls, in order, from an empty grid: each is one `write_batch` call or one `grift_import` of a single-batch document. Beside the calls it may give a fixture type behaviour of its own (a save receiver, a hook override, or a receiver on the batch-event model, the spine model or a history model), inject a failure (the insert of a batch event, the insert of a history row, a pre-commit consistency check), lower the bind-parameter bound so a chunk boundary is a few rows away, or name two writers and the row lock that orders them. Every scenario also says how likely the situation is and why, what must hold, and which requirement ids it serves.
5. **A hand-written expectation, and a model that must agree with it.** Every area A scenario states what each call must report: success or failure, and one token per reported operation (`create`, `update`, `observe`, `link`, `delete`, `unlink`, `noop`, `fail:<code>`). The reference model (`tap_grid/write_matrix/model.py`) works out the same answer from the scenario alone. It imports nothing from the pipeline or from Django. The loader refuses a scenario whose hand-written expectation the model disagrees with, and names both sides. This happens at load, before any database work.
6. **The differential.** Each area A scenario is run twice from the same starting grid: once with `TAP_GRID_WRITE_ENGINE=per_row`, the unbuffered pipeline, and once with `auto`, the buffered pipeline. The two runs must agree on three things:
   - what every call reported: success, each operation's result and state, its error codes and its warnings;
   - what every hook and receiver the scenario connected could read of the grid when it ran: the run's events in order, each object's count of history rows, and each object's stored collection window;
   - the rows left in every table the scenario can touch: the batch events in order per batch, the spine rows, the typed rows, each object's history rows in order, the edges and the batch rows, and the number of entities and events added to the whole grid.

   Generated ids and write-time timestamps are left out, as rule 16 leaves them out. Every id a scenario chooses is fixed, so an object has the same id in both runs.
7. **The reference run is checked on its own.** Two engines can be wrong the same way. So the `per_row` run is held to the hand-written expectation, and to the liveness and node versions the model gives each object.
8. **What each engine says about itself is checked apart.** The engine's reason differs between the two runs by design, so it is left out of the comparison and checked on its own. A `per_row` run reports the reason `forced` on its result and records it on the batch row. An `auto` run that nothing kept unbuffered reports no reason and records none. With a receiver connected to the batch-event model, the `auto` run reports and records `receiver:<name>`.
9. **Two writers.** A two-writer scenario is a fixed schedule of two transactions on two connections. One writer takes a row lock in an open transaction. The other is observed blocked on that lock, by backend pid, or finishes without touching it. Only then does the first writer write and commit. No sleep orders anything. The schedule is run once per engine, each run on ids of its own, and the two runs are compared by the scenario's names.
10. **Public surface only.** The kit and the tests reach the engine through `tap_grid.services.write_batch`, `tap_grid.grift.grift_import` and the `TAP_GRID_WRITE_ENGINE` setting. They import nothing from the write buffer or from a private module of the service layer.
11. **Pending.** A scenario that waits on something carries `pending`, and the value says what it waits on.
    - A known defect is written `owner/repo#n`. The scenario is run like any other. A mismatch is reported as an expected failure that names the issue. A scenario that holds fails as a stale tag, so the tag is removed when the defect is fixed.
    - A feature that is not built is written as its requirement id. Rule 12 says what happens to it.
12. **Areas B and C are data until their features exist, and a feature may arrive in stages.** Each scenario of these areas states one call and the outcome the spec requires of it. No test calls an interface that does not exist. A scenario that still waits names the requirement it waits on (`pending`), and may name further definitions a later stage of that requirement adds (`needs`). It is an expected failure while any definition it names is absent from `tap_cares`, outside its tests, and fails as a stale tag once all exist: that is when it is run for real and the tag removed. A scenario with no `pending` is built, and is run by its family's runner; a built scenario of a family that has no runner is refused by a test, so a row cannot be marked built and run nowhere. A waiting scenario that names nothing still to come is refused the same way. The scan that decides "absent" is itself tested against a definition that exists (PR# 1694 - tap, Codex and Grok).
13. **The corpus covers what it claims to.** Every requirement id a scenario serves is a row of the spec that owns it. Every acceptance criterion of the three requirements areas B and C wait on is served by at least one scenario. Every dimension area A crosses has at least one scenario. Within a family file, a likelier situation is never listed after a rarer one.
14. **The matrix document lists exactly the corpus.** `tap_grid/write_matrix/MATRIX.md` has one row per scenario, with its status: `built`, or `pending:` and what it waits on. A test fails when a row names no scenario, a scenario has no row, or a status differs.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-batch-matrix-1 | Validated At Load | Proposed | A scenario file that does not fit the schema is refused when it is read. So are a call with no expectation, an edge onto a node the scenario never wrote, a fault on an object the scenario never writes, and an area B shape in an area A file. | Rule 3. `tap_grid/tests/test_write_matrix.py::test_the_loader_refuses_a_file_that_does_not_fit_the_schema`, `::test_the_loader_refuses_a_scenario_it_cannot_stand_behind`. |
| req-grid-service-batch-matrix-2 | The Model Agrees Before Any Database Work | Proposed | A hand-written expectation the reference model agrees with loads. One that calls an unchanged patch a change, or a failed batch a success, is refused at load with both sides named. | Rule 5. `tap_grid/tests/test_write_matrix.py::test_the_loader_accepts_an_expectation_the_model_agrees_with`, `::test_the_loader_refuses_a_scenario_it_cannot_stand_behind`. |
| req-grid-service-batch-matrix-3 | A Whole Corpus, Likeliest First | Proposed | The area A corpus holds every family, its ids have no gap, no family lists a rarer situation before a likelier one, and every dimension the matrix crosses has a scenario. | Rules 2 and 13. `tap_grid/tests/test_write_matrix.py::test_the_corpus_is_area_a_with_every_family_present`, `::test_the_ids_are_the_matrix_order_with_no_gap`, `::test_the_most_likely_situations_come_first_in_every_file`, `::test_every_dimension_of_the_matrix_has_a_scenario`. |
| req-grid-service-batch-matrix-4 | Citations Resolve | Proposed | Every requirement id a scenario serves is a row of the spec that owns it, and the scan that checks this is shown to have read the specs. | Rule 13. `tap_grid/tests/test_write_matrix.py::test_every_covers_entry_names_a_requirement_that_exists`, `tap_cares/tests/test_write_matrix_pending.py::test_every_covers_entry_names_a_requirement_that_exists`. |
| req-grid-service-batch-matrix-5 | The Document Lists Exactly The Corpus | Proposed | `MATRIX.md` has a row for every scenario and for nothing else, and each row's status is `built` or `pending:` with what the scenario waits on. | Rule 14. `tap_grid/tests/test_write_matrix.py::test_the_matrix_document_lists_every_scenario_and_no_other`, `tap_cares/tests/test_write_matrix_pending.py::test_the_matrix_document_lists_every_scenario_and_no_other`. |
| req-grid-service-batch-matrix-6 | Buffered Equals Per Row, Scenario By Scenario | Proposed | Every single-connection area A scenario, run under `per_row` and under `auto` from the same starting grid, reports the same results, lets every connected hook and receiver read the same grid, and leaves the same rows in every table, generated ids and write-time timestamps excepted; a history row is compared in every column but the ids the database and the recorder generate and the recorder's own write time. The `per_row` run reports what the hand-written expectation says and leaves each object as live, retired or absent as the model says. | Rules 6 and 7. `tap_grid/tests/test_write_matrix.py::test_scenario`. |
| req-grid-service-batch-matrix-7 | Each Engine Says Which It Was | Proposed | In every area A scenario, every `write_batch` call of the `per_row` run reports the reason `forced` on its result, and every batch row the run leaves behind records it, whichever caller wrote the batch; a GRIFT import's result has no reason field, and a dry run or a failed batch leaves no row to record on. An `auto` run that nothing kept unbuffered reports and records no reason. With a receiver on the batch-event model the `auto` run reports and records `receiver:<name>`. A scenario that refuses an insert must have had a bulk insert refused under `auto` and none under `per_row`, and a bulk-only refusal must be logged as written singly, so a run that quietly wrote row by row cannot pass as buffered. | Rule 8. `tap_grid/tests/test_write_matrix.py::test_scenario`, `tap_grid/tests/test_write_matrix_concurrency.py::test_scenario`. |
| req-grid-service-batch-matrix-8 | Two Writers | Proposed | Every two-writer scenario, run once per engine on a schedule fixed by a row lock, reports the same results and leaves the same rows under both engines, the `per_row` run reports what the hand-written expectation says, and afterwards no live edge has a retired endpoint. | Rule 9. `tap_grid/tests/test_write_matrix_concurrency.py::test_scenario`. |
| req-grid-service-batch-matrix-9 | Public Surface Only | Proposed | The kit and the tests import `write_batch` and `grift_import`, and nothing from the write buffer or from a private module. | Rule 10. `tap_grid/tests/test_write_matrix.py::test_the_kit_and_the_tests_reach_the_engine_through_the_public_surface_only`. |
| req-grid-service-batch-matrix-10 | Pending Is Verified, Not Assumed | Proposed | An area A scenario carrying `pending` is an expected failure only when its assertions mismatch, and fails as a stale tag when it holds. | Rule 11. `tap_grid/tests/test_write_matrix.py::test_scenario`, through the kit's `judge`. No area A scenario is pending today. |
| req-grid-service-batch-matrix-11 | Unbuilt Areas Are Data That Cannot Be Forgotten | Proposed | An area B or C scenario is either built, and run for real by its family's runner, or names a requirement it waits on. A requirement built in stages lets a waiting scenario name further definitions it needs (`needs`). A waiting scenario is an expected failure while any definition it names is absent from `tap_cares`, and fails as a stale tag once all exist; a test fails a waiting scenario that names nothing still to come. The scan finds a definition that does exist. | Rule 12. `tap_cares/tests/test_write_matrix_pending.py::test_scenario`, `::test_every_scenario_waits_on_a_requirement_the_matrix_knows`, `::test_a_pending_scenario_waits_on_something_that_does_not_exist_yet`, `::test_the_scan_reads_tap_cares`; `tap_cares/tests/test_write_matrix_parallel_import.py::test_scenario`. |
| req-grid-service-batch-matrix-12 | The Awaited Requirements Are Covered | Proposed | Every acceptance criterion of `req-tap-cares-collector-parallel`, `req-tap-cares-cancel-parallel-import` and `req-tap-cares-cancel-threads` is served by a scenario, the ids of each area have no gap, and no file lists a rarer situation before a likelier one. | Rules 2 and 13. `tap_cares/tests/test_write_matrix_pending.py::test_every_acceptance_criterion_of_the_awaited_requirements_has_a_scenario`, `::test_the_ids_are_the_matrix_order_with_no_gap`, `::test_the_most_likely_situations_come_first_in_every_file`. |

#### Non-Goals

- **Statement counts.** How many statements a batch issues is `req-grid-service-batch-setbased-16`'s, held by `tap_grid/tests/test_write_buffer.py`. The matrix asserts outcomes, never how many statements produced them.
- **Spine key maintenance** (rule 18 of `req-grid-service-batch-setbased`). It is a property of the model's bulk calls and is tested at that level.
- **A deadlock between two writers.** Which writer the database stops is not something a lock can fix in advance, so there is no schedule to write down.
- **An edge created while its endpoint is retired.** The batch playground's timing family holds those schedules (`req-grid-batch-corpus-timing`).
- **The set engine.** It is not built. When it is, its differential (`req-grid-service-batch-setbased-7`) can run this corpus with a third engine.

## Status Vocabulary

| Status States |  |
| --- | --- |
| Proposed |  |
| Approved for Development | Requirement is accepted and ready to be implemented |
| In Development |  |
| Implemented |  |
| Verified |  |
| Refactoring |  |
| Deprecating |  |
| Deprecated | Not part of the current architecture and should not be implemented |
