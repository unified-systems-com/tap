# tap-cares Run Convention Specification

## Philosophy

A run is one execution of something that writes to the grid: a scanner pass, an evaluation, a collection, an emission, an action. Every plugin that does this has needed the same few things: a node that says the run happened, a way to find what the run made, a final state that tells the truth even when the worker died, and somebody other than the dead worker to say so. This spec is the one shape for that, so plugins stop inventing their own.

The convention is deliberately thin. It records what happened and closes what was left open. It does not stage writes, hold results back until a run finishes, or decide for a reader which run is "current". A run that wrote half its results and then died has written half its results, and the grid shows them at once; the run node says the run was `abandoned`, and each plugin decides what its readers make of that.

Plugins declare their **own** run node types. There is no single generic run model, because a run's information (what it scanned, how many of which kind it found, which algorithm it ran) is house-specific. What is shared is the shape: a model mixin and a helper that live in `tap_cares`. They do not live under the `tap_plugin` namespace, which is the namespace the boot conformance gate checks as plugin code (`req-tap-plugin-arch-identity` in `tap_plugins/specs/spec-tap-plugin-architecture.md`).

The tap-best-practices skill carries the short form of this rule ("Runs: a run node, plus a run stamp on what the run mints"). This spec is the canon behind it.

## Goals

|    |              |                                                                 |
| :---: | ---       | ---                                                             |
| 1. | One Shape     | Every run node type carries the same lifecycle fields and states, through one mixin and one helper |
| 2. | Findable Results | Every node a run mints (a node of a `RunMinted` type) names that run by a plain, indexed id, with no super-node of edges |
| 3. | Truthful End  | A run ends `complete`, `failed` or `abandoned`, and that state, once written, does not change |
| 4. | Someone Closes It | A run its own process could not close is closed by the existing reaper, from evidence, without new timers |
| 5. | Plugin Decides Meaning | Core records partial runs and does not filter them; each plugin decides what its readers treat as current |
| 6. | One Report, Read Not Inferred | Every run says how it went in one versioned report that the component builds on a core-owned context and core writes; nothing about a run is learned by reading attributes off a live component instance |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-cares-run-node | [Plugin-Declared Run Nodes](#plugin-declared-run-nodes) | Proposed | Each plugin declares its own run node types on the core mixin; minimal shared fields; trigger, actor and code identity reached through the owner job |
| req-tap-cares-run-results-written | [Results Written](#results-written) | In Development | `results_written` counts the rows a run's committed batches created, updated or removed, raised inside each batch's own transaction on every import path; the default recorded effect reads it (owner ruling 2026-12-05, Q78a, Q78b, Q79) |
| req-tap-cares-run-lifecycle | [Lifecycle And States](#lifecycle-and-states) | Proposed | Open (UUIDv7) → any number of GRIFT batches → close; `running`, `complete`, `failed`, `abandoned`; terminal is sticky |
| req-tap-cares-run-id | [The Run Stamp](#the-run-stamp) | Proposed | Nodes a run mints carry `tap_run_id` in their `NATURAL_KEY`, supplied by the core `RunMinted` mixin whose inheritance is the declaration (never a field name); plain indexed UUID, not a foreign key, dimension or edge; re-observed persistent nodes never carry it (owner rulings 2026-12-18, Q231a, Q238) |
| req-tap-cares-run-partial | [Partial Runs Are Visible](#partial-runs-are-visible) | Proposed | No write-ahead log, staging or core completeness gate; reader policy is the plugin's; `latest_complete_runs` offered, not mandated |
| req-tap-cares-run-helper | [The `open_run` Helper](#the-open_run-helper) | Implemented | The one opener of every run, owner jobs included; its handle mints, opens, stamps, counts, classifies and conditionally closes, and registers the type for mop-up |
| req-tap-cares-run-graceful-close | [Close In `finally`, Best-Effort](#close-in-finally-best-effort) | Proposed | The run closes itself on the way out when it can; the steady_queue limitation is named; the reaper is the guarantee |
| req-tap-cares-run-mopup | [Mop-Up By The Reaper](#mop-up-by-the-reaper) | Proposed | Extends `req-tap-cares-collector-job-reaper`: a `running` run whose owner job is terminal or dead is closed `abandoned`, at the scheduler tick and at the next open of its type; no new numbers |
| req-tap-cares-run-abort-cleanup | [Abort Clean-Up Hook](#abort-clean-up-hook) | Proposed | Optional `on_abort(run)` on collectors, emitters and actions, only after a recorded effect and refused if the code changed; dispatched through a pending-row outbox at the tick and at open; a lost dispatch is recovered, a hook that ran is never retried |
| req-tap-cares-run-overlap | [Overlap Per Run Type](#overlap-per-run-type) | Proposed | A run of a collector, emitter or action takes its overlap from the component's declaration; any other run type: allowed by default, may refuse under a transaction-scoped row lock at open |
| req-tap-cares-run-collection-job | [`CollectionJob` Adopts The Convention](#collectionjob-adopts-the-convention) | In Development | `CollectionJob` carries `RunMixin` like `EmissionJob`; one run model for collectors and emitters; READY folds into `running`; a clean cutover, not a dual-read |
| req-tap-cares-run-report | [The Run Report](#the-run-report) | In Development | One versioned JSON document on every run node, built by the component on a core-owned context and sealed and written by core at close; core reads nothing off the component instance |
| req-tap-cares-run-conclusion | [Conclusion And Scopes](#conclusion-and-scopes) | In Development | Typed `conclusion` (`complete`, `partial`, `failed`) beside the lifecycle `status`, with a required reason code; every declared scope ends with its own terminal status, and an unreported scope is a failed scope |
| req-tap-cares-run-diagnostics | [Counts And Diagnostics](#counts-and-diagnostics) | In Development | Authoritative counts by level and message code; diagnostics as the unified message object, kept as a capped sample with a truncation marker; the cap is set from measured runs with the owner's approval |
| req-tap-cares-run-extensions | [Plugin Report Extensions](#plugin-report-extensions) | In Development | A plugin extends the report with namespaced blocks (`<plugin_slug>.<name>`), each with its own `schema_version` and a registered pinned schema; plugins invent no run status fields of their own |
| req-tap-cares-run-report-pointers | [What The Report Points To](#what-the-report-points-to) | In Development | The completeness statement stays on the lifecycle batch, produced batches stay `PRODUCED_BATCH` edges, provenance stays on the owner job; the report points at them and copies none |
| req-tap-cares-run-progress | [Progress In Flight](#progress-in-flight) | In Development | Scope completions and counts are published as they happen to TAP's cache, keyed by run id; advisory, never the report's source, never on the run row, and never able to fail a run |
| req-tap-cares-run-backlog | [Deferred Run Work](#deferred-run-work) | Backlog | Retention of failed and abandoned runs; clean-up across code versions; identity locks across a stamped document (the cooperative stop signal moved to `spec-tap-cares-run-cancel.md`) |

## Plugin-Declared Run Nodes
----
RID: `req-tap-cares-run-node`

Status: `Proposed`

A plugin declares each of its run node types as an ordinary `BaseModel` (via `add-model`) that also inherits `tap_cares.runs.RunMixin`. The mixin contributes the shared fields below; the plugin adds whatever its run needs to say beyond them. A run node is minted per run, so its type is `KEYLESS` with the reason "a run: an act of this grid" (`req-grid-entity-natural-key-5`), and its id is a UUIDv7 minted at open (`req-tap-cares-run-lifecycle`).

| Field | Type | Meaning |
| --- | --- | --- |
| `status` | short text | `running`, `complete`, `failed` or `abandoned` (`req-tap-cares-run-lifecycle`) |
| `started_at` | datetime | Written at open |
| `finished_at` | datetime, nullable | Written by the close, whoever makes it |
| `owner_job_id` | UUID, indexed | The entity id of the tap_cares job executing this run: a `CollectionJob`, an `EmissionJob`, an `ActionJob` or a `ReceptionJob`. A plain id like core's batch pointers, not a foreign key and not an edge |
| `closed_by` | short text, nullable | `run` when the run's own code closed it, `mop_up` when the reaper did; `cancel` and `terminate` are added by `spec-tap-cares-run-cancel.md` |
| `failure_kind` | short text, nullable | An open list. Core uses `error`, `invalid_output`, `abandoned`, `cancelled` and `deadline_exceeded` (`cancelled` here means an interpreter interrupt and is renamed `interrupted` when `req-tap-cares-cancel-vocabulary-2` in `spec-tap-cares-run-cancel.md` is built); a plugin may add its own values and documents them in its spec |
| `failure` | text, nullable | What went wrong, passed through the secrets redaction (`req-tap-cares-secrets-redaction`) before it is stored. No length cap |
| `results_written` | integer | Rows the run's committed batches created, updated or removed (nodes and edges), never one re-observed unchanged. Counted inside each batch's own transaction wherever the run's results are imported (owner ruling 2026-12-05, Q78a, Q79b; see [Results Written](#results-written)) |
| `cleanup_status` | short text, nullable | `pending`, `enqueued`, `succeeded`, `failed` or `refused` once an abort clean-up is involved (`req-tap-cares-run-abort-cleanup`); empty otherwise |
| `cleanup_task_id` | short text, nullable | The task id of the clean-up task the dispatcher enqueued |
| `cleanup_started_at` | datetime, nullable | Written by the clean-up task immediately before it calls the hook; once set, the clean-up is never dispatched again |
| `cleanup_failure` | text, nullable | The redacted failure of a clean-up that failed, or the reason a refused one was refused (`code_changed`). No length cap |
| `conclusion` | short text, nullable | `complete`, `partial` or `failed`; empty while `running`, written in the close (`req-tap-cares-run-conclusion`) |
| `conclusion_reason` | short text, nullable | The machine reason code for the conclusion; required unless the conclusion is `complete` (`req-tap-cares-run-conclusion`) |
| `report` | JSON | The run report, sealed and written by core in the close (`req-tap-cares-run-report`); empty while `running` |
| `declared_scopes` | JSON, nullable | The scopes the component declared, as `{kind, key}` objects, written by core when it declares them (`[]` for `declare_no_scopes`, null before any declaration). The one fact persisted before the close (owner ruling 2026-12-01, Q112a) |

A plugin declares further counts as its own integer fields and names them in the run type's `RUN_COUNTS` tuple; the helper increments them on request and writes them at close.

**What the run node does not copy.** Who or what started the run (the schedule fire, the manual operator, the actor) and which code ran (plugin slug, release, commit, source hash, the capability's authored version) are already on the owner job: a `CollectionJob` carries `req-tap-cares-collector-version`'s fields, and an `EmissionJob` carries the same set (`req-tap-cares-v0-emitter`). A run node reaches them through `owner_job_id` and never holds a second copy that could disagree.

**Owner job.** Every run is executed by exactly one tap_cares job, and the open refuses an `owner_job_id` that does not resolve to an existing `CollectionJob`, `EmissionJob`, `ActionJob` or `ReceptionJob` that is not terminal. **The self-owning bootstrap.** An `EmissionJob` is itself a run under this convention as well as a job (`req-tap-cares-v0-emitter`); its `owner_job_id` is its own entity id. That is the one exception to the rule above, and it is atomic: the `EmissionJob` is created in one write together with its own owner identity, so the owner-must-exist check is satisfied by that same creation rather than by an earlier row. `ActionJob` is granted the same bootstrap (`req-tap-cares-action-job` in `spec-tap-cares-action.md`, `-node-6` below), and so is `ReceptionJob`, the run a receiver opens for a request that writes to the grid (`req-tap-cares-receiver-record` in `spec-tap-cares-receiver.md`, `-node-7` below). No other run type may own itself.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-run-node-1 | Plugin Types On One Mixin | In Development | A plugin run node type is a `BaseModel` that inherits `RunMixin`, is `KEYLESS` with a stated reason, and carries every field in the table; the mixin lives in `tap_cares`, not under `tap_plugin`. | No generic core run model exists. |
| req-tap-cares-run-node-2 | Owner Job Required And Live | Proposed | Opening a run with an `owner_job_id` that resolves to no `CollectionJob`, `EmissionJob`, `ActionJob` or `ReceptionJob`, or to a terminal one, is refused before any write. | `ReceptionJob` added by `req-tap-cares-receiver-amendments` (owner ruling 2026-12-04, Q29a). |
| req-tap-cares-run-node-3 | No Copied Provenance | In Development | The mixin declares no trigger, actor, plugin release, commit, source hash or capability version field; a test reaches each through `owner_job_id`. | One place for each fact. |
| req-tap-cares-run-node-4 | Failure Text Redacted, Uncapped | In Development | `failure` and `cleanup_failure` pass through the secrets redaction before storage and are stored whole; a test stores a failure longer than any existing summary bound and reads it back unchanged. | |
| req-tap-cares-run-node-5 | Self-Owning Bootstrap | In Development | An `EmissionJob` or a `CollectionJob` is created in one write with `owner_job_id` equal to its own entity id, and that creation satisfies the owner check; any run type that is not `SELF_OWNING` naming itself as owner is refused. | The one exception to `-node-2`; extended to `CollectionJob` by `-collection-job-1`. The boundary is the `RunMixin.SELF_OWNING` flag (reworded 2026-12-04, PR #1671 review). The refusal is a `pre_save` check (`tap_cares.runs.refuse_foreign_self_owner`). |
| req-tap-cares-run-node-6 | ActionJob Owns Itself | Proposed | An `ActionJob` is created in one write with `owner_job_id` equal to its own entity id, and that creation satisfies the owner check, as `-node-5` and `req-tap-cares-run-collection-job-1` grant `EmissionJob` and `CollectionJob`; it is the third type excepted from their refusal. | `req-tap-cares-action-job-1` in `spec-tap-cares-action.md`. Stated as its own criterion so the built criteria above keep their text until the action build lands. Changed 2026-12-04: "third and last" became "third" when `-node-7` added receptions. |
| req-tap-cares-run-node-7 | ReceptionJob Owns Itself | Proposed | A `ReceptionJob` is created in one write with `owner_job_id` equal to its own entity id, and that creation satisfies the owner check, as `-node-5`, `-node-6` and `req-tap-cares-run-collection-job-1` grant the other owner jobs; it is the fourth and last type excepted from their refusal. It records no `deadline_at` in this version (the deadline sweep is Backlog), and one left `running` is closed by the reaper's flat-age fallback (`-mopup-8`). | `req-tap-cares-receiver-record` and `req-tap-cares-receiver-limits-3` in `spec-tap-cares-receiver.md` (owner ruling 2026-12-04, Q23d, Q29a). Changed 2026-12-05: "always records a `deadline_at`" removed; `deadline_at` and the deadline sweep are Backlog (owner ruling 2026-12-05, Q70), and the orphan case is the flat-age fallback (owner ruling 2026-12-05, Q84a). |

## Results Written
----
RID: `req-tap-cares-run-results-written`

Status: `In Development`

**What it counts (owner ruling 2026-12-05, Q78a; removals added by Q79b).** `results_written` is the number of rows the run's committed batches created, updated or removed: the nodes and edges a batch created, those it updated, and those it removed (deleted, retired or purged by the document's removal and retirement sections, or swept by a force re-import). A replace the write pipeline reports as a re-observation of an unchanged object (`req-grid-history-reobservation` rule 7) is not a row written, a removal whose target was already gone is a skip and not a removal, and a batch skipped because it was already imported writes nothing. Each GRIFT batch reports these per batch on the import result's batch entry: `nodes_created`, `nodes_updated`, `edges_created`, `edges_updated`, read from the write pipeline's own outcome for each operation; `rows_removed`, the sum of its deleted, retired, purged and swept counts; and `rows_written`, the sum of all of them. Each is zero for a batch that did not commit. Before this ruling the field counted only the run-minted nodes the helper's `submit_grift` created, so a collector's `CollectionJob`, whose batches go through its context and carry no `run_id`, always read 0 (Issue# 1721 - tap). The run-minted nodes are now a subset of what is counted, and are counted once.

**Where it is counted.** Wherever a run's results are imported: the context's `submit_grift`, the context's `submit_grift_batches` (`req-tap-cares-collector-parallel`), and the run helper's `submit_grift` (`req-tap-cares-run-helper` step 4). Each passes `grift_import` a counter (`on_landing`) that the importer calls as the last act inside each batch's own transaction, with the rows that batch wrote. The counter locks the run row, reads it and writes the raised count through the service layer like every other run-row write, so the read and the increment are one atomic step, and the count commits with the batch or not at all: a batch that rolls back adds nothing, and a run killed or abandoned after a batch committed still shows it. A batch is therefore counted exactly once, where it commits, whichever process imports it; a parallel import's fold over its outcomes counts nothing again. A run already closed when a batch commits still has that batch counted, because its rows landed. (A collector's context does not yet refuse a batch once its job was closed from outside, as the helper does under `-helper-5`; that refusal is future work for parallel import slice 3, filed separately by owner ruling Q79c, and is not part of this requirement.) The count is on the run whose results the import writes: a collector's batches through its context raise its `CollectionJob`'s count, and a plugin run node's batches through its handle raise that node's own.

**One write per batch, accepted (owner ruling 2026-12-05, Q79a).** Each counted batch patches the run row once, so the run's history carries one row per counted batch. That cost is accepted. *Backlog:* if it becomes an issue, the counts are queued on the CARES component (accumulated in memory or on the component, per batch) and written out to the run row periodically and at the close, instead of once per batch. Not built.

**What counts as a recorded effect (owner ruling 2026-12-05, Q78b).** The default `RunMixin.recorded_effects(run)` is "a committed batch attributed to this run wrote a row", read as `results_written > 0`. That is exact for every batch the run imports through core, because the count is written inside the batch's own transaction; no other record attributes a batch to a run while it is still running (`PRODUCED_BATCH` edges are written at the close, and a batch's reserved metadata names the configuration revision and the component, not the run). A batch whose every row was re-observed unchanged left nothing a clean-up could undo, so it records no effect; a batch that only removed rows did change the grid, so a run with only removals has recorded an effect (Q79b). An `EmissionJob` keeps its own definition (a send made with a proceeding permit) and an `ActionJob` keeps its own (`effects_recorded > 0`, raised before each mutation): both are about effects outside the rows a batch lands, an emitter's sends and an action's files and announced mutations, and an action announces a GRIFT submission before it is made, so its `effects_recorded > 0` whenever its `results_written > 0`.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-run-results-written-1 | Created Rows Counted | In Development | A collector run whose context lands batches creating N nodes and M edges ends with `results_written = N + M` on its `CollectionJob`. | Issue# 1721 - tap. |
| req-tap-cares-run-results-written-2 | Updates Counted, And An Effect | In Development | A run whose batches only change existing nodes and edges has `results_written` equal to the rows changed, and `recorded_effects()` is true. | Owner ruling Q78b. |
| req-tap-cares-run-results-written-3 | Unchanged Adds Nothing | In Development | A batch whose every row is re-observed unchanged, or that is skipped as already imported, leaves `results_written` where it was. | |
| req-tap-cares-run-results-written-4 | Counted With The Batch | In Development | The count is written inside each batch's own transaction: a batch that rolls back adds nothing, and an abandoned collector run whose batches committed reads `recorded_effects()` true, so the mop-up sets its clean-up pending when its collector overrides `on_abort`. | |
| req-tap-cares-run-results-written-5 | Every Import Path, Once Per Batch | In Development | The context's `submit_grift`, its `submit_grift_batches` and the helper's `submit_grift` each count every landed batch exactly once; a run-minted node is counted once. | |
| req-tap-cares-run-results-written-6 | Emitter And Action Effects Unchanged | In Development | An `EmissionJob`'s recorded effect is still a proceeding send and an `ActionJob`'s is still `effects_recorded > 0`; an `ActionJob`'s `results_written` counts the rows its landed batches wrote. | |
| req-tap-cares-run-results-written-7 | Removals Counted, And An Effect | In Development | A committed batch that deletes, retires or purges nodes and edges adds each one it removed to `rows_written` and to the run's `results_written`, a removal whose target was already gone adds nothing, and a run whose batches only removed rows has `recorded_effects()` true. | Owner ruling 2026-12-05, Q79b. |

## Lifecycle And States
----
RID: `req-tap-cares-run-lifecycle`

Status: `Proposed`

A run has three steps:

1. **Open.** Mint the run node with a UUIDv7 entity id, `status = running`, `started_at = now`, and its `owner_job_id`.
2. **Write.** Perform any number of GRIFT batches. Each node of a run-minted type that the run creates carries its `tap_run_id` (`req-tap-cares-run-id`); a persistent node it creates or updates does not.
3. **Close.** Update the run node to a terminal state with `finished_at`, `closed_by`, its counts, and on failure its `failure_kind` and `failure`.

The states are `running`, `complete`, `failed` and `abandoned`. A fifth, `cancelled`, for a run someone asked to stop, is specified in `spec-tap-cares-run-cancel.md` together with the request fields it adds to the mixin; the criteria below keep their text until that is built (`-lifecycle-5`). `complete` means the run's own code finished without error. `failed` means the run's own code reported or raised a failure. `abandoned` means the run was closed from outside because its own code could no longer close it, or overran a deadline (`req-tap-cares-run-mopup`).

**Terminal is sticky.** The close is a conditional write from `running` only: it re-reads the row under `select_for_update()` inside one transaction and writes only if the status is still `running`, the same lock pattern as `req-tap-cares-collector-job-reaper-6`. A close that finds the row already terminal changes nothing and is logged. This is a deliberate difference from the `CollectionJob` reaper, where the task body's late write lands after a reap and overwrites it: a run closed `abandoned` stays abandoned even if its thread was still alive and later tries to close it `complete`, because the evidence that ended it (a dead owner, an overrun deadline) is itself a fact a reader needs.

Open and close are written under whatever batch scope is bound when they run; for a collector or emitter that is the job's lifecycle batch. The GRIFT batches of step 2 are their own batches, as `req-tap-cares-collector-run-collection-15` already requires for collected data.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-run-lifecycle-1 | UUIDv7 At Open | In Development | The run node's entity id is a UUIDv7 minted at open, and the node is written with `status = running` before any result batch. | |
| req-tap-cares-run-lifecycle-2 | Four States | In Development | `status` takes exactly `running`, `complete`, `failed`, `abandoned`; any other value is refused at write. | |
| req-tap-cares-run-lifecycle-3 | Conditional Close | In Development | A close re-reads the row under a row lock and writes only from `running`; a test closes a run `abandoned`, then attempts a `complete` close and reads `abandoned` back. | Sticky terminal. |
| req-tap-cares-run-lifecycle-4 | Results In Their Own Batches | Proposed | The open and close ride the bound lifecycle scope; each GRIFT batch of results is a separate batch. | |
| req-tap-cares-run-lifecycle-5 | A Fifth State When Cancellation Is Built | Proposed | When `req-tap-cares-cancel-status` is built, `status` takes exactly `running`, `complete`, `failed`, `abandoned` and `cancelled`, the conditional close and sticky terminal rule apply to `cancelled` unchanged, and `-lifecycle-2` is amended in that change. | Stated as its own criterion so the built criterion keeps its text until then. |

## The Run Stamp
----
RID: `req-tap-cares-run-id`

Status: `Proposed`

Every node a run **mints**, that is every node of a run-minted type (one that inherits `RunMinted`, below) that the run creates, carries `tap_run_id`: the run node's entity id, a plain indexed UUID column, written once, and part of that node type's `NATURAL_KEY`. Results are found by `tap_run_id`, never by walking edges.

- It is **not a foreign key**: there are none between typed node tables (`tap_grid/specs/spec-grid-service-delete.md`, "Cascade First"), and like core's batch pointers it is a plain id (`req-grid-entity-batch-pointers`).
- It is **not a dimension**: dimensions gather diverse types from different plugins into one bucket, and a run's output sits in one or a few house tables.
- There are **no edges from a run to its results**: thousands of edges to one run node make a super-node.

**Persistent nodes never carry `tap_run_id`.** A node that many runs re-observe (an asset, a host, a control) is not minted by any one run. Stamping it would either hide earlier runs in history or write a history row every run. Core's `last_observed_batch_id` already says which batch last saw it (`req-grid-history-reobservation`), and "every run that saw X" comes from the per-run nodes keyed on (X, run). A run's whole footprint, the persistent rows it created, changed or removed as well as what it minted, is traced through its `PRODUCED_BATCH` edges (`req-tap-cares-run-report-pointers`) and the `batch_id` on each history row, not through this stamp. One gap is known: a run that dies after a batch commits but before that batch's `PRODUCED_BATCH` claim is recorded leaves a committed batch with no edge. For a self-owning run that `-traceability-7` covers (a `CollectionJob` or an `EmissionJob`, each its own job) the record that closes it is the batch's own `metadata.job.entity_id`, written in the batch's transaction, which is specified and not yet built (`req-tap-cares-runconfig-traceability-7`). For a plugin run node opened under an owner job, that key names the owner job, not the run, so it only narrows the batch to that job's runs until a run-level batch key is specified. Until the key is built, no batch-level record ties such a batch to its run; a batch that minted nodes can still be traced through those nodes' history rows and `tap_run_id`, but that is a lead to the run, not proof of which run submitted the batch: outside a run the stamp is asserted provenance (`-run-id-17`, owner ruling Q254a).

#### The Declaration: The `RunMinted` Mixin

A node type is run-minted because its model **says so**, never because one of its fields happens to have a particular name (owner ruling 2026-12-18, Q231a). The declaration is inheriting `tap_cares.runs.RunMinted`, an abstract core mixin beside `RunMixin`, on a `BaseModel` node type (owner ruling 2026-12-18, Q238a):

```python
class ScanFinding(RunMinted, BaseModel):
    ENTITY_TYPE: ClassVar[str] = "example__scan_finding"
    NATURAL_KEY: ClassVar[tuple[str, ...]] = ("tap_run_id", "finding_ref")
    finding_ref = models.CharField(max_length=255)
```

- **The mixin supplies the field.** `RunMinted` contributes `tap_run_id`, a non-null `UUIDField` with a database index, together with whatever service-schema entry core needs to write it. The plugin declares nothing about TAP's run field except where it sits in its own `NATURAL_KEY`. A plugin never declares a field named `tap_run_id` itself: the `tap_` prefix is core's (`req-grid-node-reserved-prefix` in `tap_grid/specs/spec-grid-node.md`).
- **The plugin lists it in `NATURAL_KEY`.** The key's order and its other fields are the plugin's. Leaving `tap_run_id` out is refused at boot, not filled in, so a type's natural key always reads as what it is.
- **Inheriting the mixin is the whole declaration.** Core decides "is this type run-minted?" by `issubclass(model, RunMinted)` and by nothing else. A field named `run_id`, or any other name, on a type that does not inherit `RunMinted` means only what its plugin says it means: core does not stamp it, refuse it, count it or read it.
- **The field is the mixin's, unchanged.** Django lets a subclass override, or remove with `= None`, a field it inherits from an abstract model. So the boot check compares the concrete model's `tap_run_id` with the mixin's definition (the field class and its `deconstruct()` arguments) and refuses a type where it was overridden or removed. What is enforced is the resulting field, not how it got there: once Django has built the class, a redeclaration identical to the mixin's field cannot be told apart from the inherited one, and it is accepted because its column and its meaning are the mixin's. Authors do not write one (the add-model skill says so); a redeclaration that differs in any argument is refused.
- **Node types only, and never a run node.** An `Edge` subclass that inherits `RunMinted` is refused at boot, because the stamp is written on submitted nodes. A run node type (`RunMixin`) is `KEYLESS` (`req-tap-cares-run-node`), so it has no natural key to list `tap_run_id` in, and a type that inherits both mixins is refused.

**Why `tap_run_id` and not `run_id`.** The plugins already use `run_id` for several different things (see *Rollout* below): a vendor's workflow run number, an id a collector makes up for its own scan, a job id kept as text. Those are their own vocabulary and they keep it. A core-owned name under a core-reserved prefix leaves `run_id` to them and makes TAP's stamp impossible to mistake for theirs. `tap__run_id`, with the double underscore of a qualified type slug, is not available: Django refuses `__` in a field name (system check `fields.E002`) because `__` separates lookups in its query syntax. *Prior Art: Platform-Owned Fields* below says why the prefix is `tap_` and not a leading `_`.

#### What Core Reads It For

`tap_run_id` and the `RunMinted` marker are read in exactly these places, and each one reads the marker, never a field name:

1. **The stamp, on every path that imports a run's results.** The paths are a run handle's `submit_grift` (`req-tap-cares-run-helper`), an action context's `ctx.submit_grift` (`req-tap-cares-action-writes`), a receiver's `submit_grift`, which imports through its `ReceptionJob`'s run handle (`req-tap-cares-receiver-record`), and a collector context's `ctx.submit_grift` and `ctx.submit_grift_batches` (`CollectionContext`, `req-tap-cares-collector-grift-import`, `req-tap-cares-collector-parallel`), whose run is the `CollectionJob`. Each treats every submitted node whose type inherits `RunMinted` the same way, in the order *Order Of Upgrade, Stamp And Identity* below fixes. Steps 1 and 2 run on the upgraded payload, before validation and identity resolution. Step 3 needs the stored row, so it runs during identity resolution, before any write:
   1. A node that leaves `tap_run_id` empty (the key omitted, or an explicit `null`; `-run-id-7`) is filled with the submitting run's id **before** its identity is resolved. Because `tap_run_id` is part of the natural key, a natural-key match can then only find a row of the same run: a resubmission in one run updates its own row, and the same observation in another run creates a new node (`-run-id-1`).
   2. A node whose `tap_run_id` is `""`, any other non-UUID value, or a UUID other than the submitting run's id is refused (whether or not that value is some other run's id), with the whole submission and nothing written.
   3. A node addressed by entity id that resolves to an existing row whose stored `tap_run_id` differs from the submitted or filled one is refused (item 2). The check runs while identity is resolved and before any write. With no concurrent writer, the whole submission is refused and nothing is written (`-run-id-13`); under a concurrent claim, only the batch that meets the conflict is refused.

   A node of any other type passes through unchanged, whatever fields it has. An emitter context imports no GRIFT today (its inherited `ctx.submit_grift_batches` refuses to run, as an action context's does); any import path an emitter or other component context gains stamps and refuses in exactly the same way (owner ruling 2026-12-18, Q244b).
2. **Write once.** After a node of a `RunMinted` type is created, no write changes its `tap_run_id`. A `patch_node`, a `replace_node`, or a GRIFT upsert addressed by entity id that would leave the row with a different value is refused on every write path. Through a stamping path this means run B cannot change or re-attribute run A's result: naming A's id is refused by step 2, and omitting it is filled with B's id and refused by step 3. A write outside any run (a service-layer patch by an operator) may change other fields and may restate the stored `tap_run_id`, but not change it. So a result never moves from the run that minted it to another (`-run-id-10`). Removing a result is not covered by this rule: a removal stays an explicit, named GRIFT `deletes` target or delete verb, as `req-tap-cares-action-writes-3` states.
3. **`cares.run.inspect`** (`req-tap-ai-run-inspect` in `tap_ai/specs/spec-tap-ai-v0.md`). The run-minted types are the registered types that inherit `RunMinted`, and a run's minted nodes are those whose `tap_run_id` equals the run's id. A plugin's own `run_id`, of whatever type, is never compared with a run's id.
4. **Plugin validation.** `validate_plugin`'s auto-payload (`req-tap-plugin-validate-runs`) generates a UUID for `tap_run_id` on a `RunMinted` type, because the mixin's field is a required UUID.

**Outside a run, the stamp is asserted provenance** (owner ruling 2026-12-18, Q254a). A node of a `RunMinted` type created outside any run import path is not refused, because reloads, bundle imports and validator fixtures need to write stamps without a live run. Examples are a service-layer `create_node` and a standalone GRIFT import. Such a node carries whatever well-formed UUID its writer supplied. Core does not check that the UUID names a run, or the run that produced the node. Writers inside the TAP perimeter are trusted, and misbehaviour shows in history (Q150). `cares.run.inspect` reports what is stored: it returns a node under the run its `tap_run_id` names, and it does not claim that run wrote it. Write once (item 2) still applies to such a node once it exists (`-run-id-17`).

Selecting a run's nodes by `tap_run_id`, as item 3 does, is the stamp's purpose. What no core read path does is hide or filter rows by the *status* of the run their `tap_run_id` names (`req-tap-cares-run-partial-2`), and `latest_complete_runs` does not read the stamp.

**Built criteria amended when this is built.** `req-tap-cares-run-helper` (its item 4, `-helper-1` and `-helper-3`), `req-tap-ai-run-inspect` (its "Which types are run-minted" decision and `-run-inspect-2`) and the auto-payload line of `req-tap-plugin-validate-runs` are Implemented and describe today's code, which decides by a field named `run_id`. Their text is amended to the marker and to `tap_run_id` in the same change that builds `-run-id-4` through `-run-id-18`, so a built criterion keeps describing the code that exists until then (the pattern of `-lifecycle-5`). The `build-action` and `add-model` skills, which tell an author how to declare a run-minted type today, change in that same build.

#### Order Of Upgrade, Stamp And Identity

A GRIFT import upgrades before it validates and before it writes anything (`req-grid-entity-model-version` rule 21, `tap_grid/specs/spec-grid-entity.md`). The stamp fits into that order; it never runs on a record still at an older version:

1. **Upgrade records and keys.** Every position that names a versioned type (node and edge records, edge endpoints named by key, removal targets and anchors) is upgraded from the version the document states to the installed one: records by the type's steps (rule 10), natural keys by its key functions (rule 12). A document that still carries a legacy `run_id` for a type that moved onto `RunMinted` reaches the stamp as `tap_run_id`, because that type's link renames the field and converts its key.
2. **Fill or check the stamp on the upgraded payload.** Stamp steps 1 and 2 of item 1 under *What Core Reads It For* run here, on the run import paths. A conflicting representation is refused, with the whole submission (`-run-id-12`):
   - a record whose legacy `run_id`, upgraded to `tap_run_id`, names run A, submitted by run B;
   - a record that carries both a legacy `run_id` and a `tap_run_id` that disagree. The type's step refuses it, as rule 10 allows a step to refuse a record, with the reason stated (rule 13).
3. **Validate** against the installed contracts.
4. **Resolve identity**, now that the natural key holds the stamp. Stamp step 3 runs here, before any write: a node addressed by entity id is checked against its stored row's `tap_run_id`. Key normalization and the final row preparation may reshape plugin-owned key fields, but never the stamp: a hook that changes the `tap_run_id` UUID is refused before lookup, and the prepared row is checked again before it persists (`-run-id-18`).
5. **Execute** the batches.

The stored-value check of item 2 (write once) applies on every write path, CARES or not: a service-layer `patch_node` or `replace_node` outside any run is checked against the stored `tap_run_id` the same way.

**What each moved type declares.** For each recorded type whose field moves from `run_id` to `tap_run_id`, its plugin release raises `MODEL_VERSION` and updates the type's committed fingerprint (`req-grid-entity-model-version` rules 5 and 7), whichever of two things it then does:
- ships a link with an explicit rename step (rules 9 to 11, 13) and a key conversion (rule 12);
- or declares a break with its reason (rule 14), so older documents of that type are refused (rules 17 and 24), and it is covered by the separate declared-break test of `-run-id-12`, not by its four upgrade cases. A declared break also names its current-version reload source (a fresh seed or a re-collection), or states that existing results of that type are not carried forward, because grids are reloaded rather than migrated (Rollout step 3).

No step renames a plugin's vendor `run_id` (a vendor's run number, a scan id): those fields are left alone. The upgrade is tested on an edge whose endpoint is named only by an old key containing `run_id` (`req-grift-edge-identity-surface`), as well as on a node (`-run-id-12`).

#### Rollout

Owner rulings 2026-12-18 (Q238c, and the owner's spec review fixing the release, Issue# 2043 - tap comment 7848040653). This is the one statement of the rollout; the skill and `req-grid-node-reserved-prefix-7` point here and say "the release that first ships `RunMinted`".

1. **Core lands** in the breaking release after 0.9.0 (expected 0.10.0), in one change: `RunMinted`; the reserved prefix and its boot check (`req-grid-node-reserved-prefix`); the stamp, `cares.run.inspect` and the plugin validator moved to the marker; and the in-tree `validation_sample` run-minted types (`sample_greeting`, `sample_reception`) moved onto the mixin. The name rule (`tap_cares.run_lifecycle._mints`, which asks `_meta.get_field("run_id")`, and `RUN_ID_FIELD` in `tap_cares/services/run_inspect.py`) is removed in that change, not kept beside the marker.
2. **The plugins move in one fleet bump the same day,** through the plugin housekeeping epic (Issue# 1760 - tap). Each plugin type that holds a TAP run id adopts `RunMinted` and drops its own field, and its release's minimum TAP version includes the core release. Each plugin `run_id` that means something else keeps its name and its meaning.
3. **Grids are reloaded, not data-migrated.** There are no field deployments, so no migration carries a `run_id` value into `tap_run_id`. Documents at the older type version are upgraded on import (*Order Of Upgrade, Stamp And Identity*).

**The supported upgrade sequence.** The new core with a plugin that has not moved is not a supported combination: core would no longer stamp or find that plugin's run-minted results, and a plugin `tap_` field would abort boot. So:

- **Product boot records advance only with compatible pins.** A boot record moves to the new core in the fleet bump, together with plugin releases whose minimum TAP version includes it, never before them. A plugin release that adopts `RunMinted` cannot be installed on an older core either.
- **Unrelated `tap_` collisions are renamed first.** The pre-release fleet scan of `req-grid-node-reserved-prefix-7` finds every plugin field that starts with `tap_` and is not core's. A rename needs no new core, so each one is renamed in a plugin release that lands before the core release, and the core release does not ship while the scan reports one.

**What the fleet bump audits** (Issue# 1760 - tap), for every moved type:
- model definitions and version links;
- saved Searches and Pages;
- panel bindings that name `run_id`;
- GRIFT bundles;
- boot pins.

The fleet as surveyed for Issue# 2043 - tap, the defect that motivates this change:

| Plugin model | Its `run_id` today | After the bump |
| --- | --- | --- |
| fedramp_20x_vdr `vdr_report` | UUID, indexed: the TAP run that produced the report | Inherits `RunMinted`; `tap_run_id` replaces `run_id` in its fields and its natural key |
| github_core `github_actions_run`, `actions_artifact` | Big integer: GitHub's workflow run number | Unchanged. Not run-minted, and no longer mistaken for it |
| github_core `collection_scope` | Text, 36 characters, may be blank: the collection run | The plugin decides. If the type is a TAP run's result it inherits `RunMinted`; otherwise it keeps its field |
| anchore and qualys `scan_run` | Text, 64 characters: an id the collector makes up | The plugin decides. A type that is a TAP run's result inherits `RunMinted`; a type that is itself a run carries `RunMixin` and no stamp; otherwise the field is the plugin's, and core no longer reads it |
| tenable `scan_run` | Text, 64 characters: the job id as text | The plugin decides, as for anchore and qualys. A TAP run id is not kept as text: it is `tap_run_id` on a `RunMinted` type, or `owner_job_id` on a run node |

Today the name rule treats every row of this table as TAP run output. On an install with github_core, `cares.run.inspect` fails for every job, with a type mismatch between `n.data.run_id` (an integer) and the run's id (Issue# 2043 - tap). The marker ends that class of failure, not just this instance of it.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-run-id-1 | In The Natural Key | Proposed | A run-minted type lists `tap_run_id` in its `NATURAL_KEY`; the same observation in two runs yields two nodes. | Amended 2026-12-18 (owner rulings Q231a, Q238a): was "declares `run_id` as an indexed UUID field". |
| req-tap-cares-run-id-2 | No Run-To-Result Edges | Proposed | The convention declares no edge type from a run node to the nodes it minted, and the helper writes none. | |
| req-tap-cares-run-id-3 | Persistent Nodes Untouched | Proposed | A node of a type that does not inherit `RunMinted` is written by the helper unchanged; a re-observed node gains no `tap_run_id` and its observation is recorded by `last_observed_batch_id`. | Amended 2026-12-18 (owner ruling Q231a): was "a node type without a `run_id` field". |
| req-tap-cares-run-id-4 | The Mixin Supplies The Field | Proposed | `tap_cares.runs.RunMinted` is an abstract model that contributes `tap_run_id`, a non-null `UUIDField` with `db_index=True`. A `BaseModel` node type that inherits it has that field with the mixin's field class and `deconstruct()` arguments. | Owner ruling 2026-12-18, Q238a. A redeclaration identical to the mixin's field is indistinguishable after class creation and is accepted; one that differs is refused by `-run-id-5`. |
| req-tap-cares-run-id-5 | Keyed And Unchanged, Or Refused At Boot | Proposed | Boot refuses, naming the model: a `RunMinted` type whose `NATURAL_KEY` does not list `tap_run_id`; one whose `tap_run_id` was overridden or removed (its field class or `deconstruct()` arguments differ from the mixin's); an `Edge` subclass that inherits `RunMinted`; and a type that inherits both `RunMinted` and `RunMixin`. `validate_plugin` reports the same problems for a plugin's types. | Fails loudly at boot, like `tap_grid.E007` (`req-grid-history-fields-2`). The plugin lists `tap_run_id` itself and core never adds it (owner ruling 2026-12-18, Q244d). |
| req-tap-cares-run-id-6 | The Marker, Never The Name | Proposed | Everywhere core asks whether a type is run-minted (the stamp, `cares.run.inspect`, the plugin validator), the answer is `issubclass(model, RunMinted)`, and no core code tests for a field named `run_id` or `tap_run_id` to decide it. A test registers node types that carry their own `run_id` in each surveyed shape (big integer, text, blank-able text, UUID), each listing `run_id` in its `NATURAL_KEY` as today's inspector selects by, and none inheriting the mixin: the helper writes each unchanged, a value that differs from the run's id is not refused, and `cares.run.inspect` for any run neither returns them nor fails. | Owner ruling 2026-12-18, Q231a. Pins the failure of Issue# 2043 - tap. |
| req-tap-cares-run-id-7 | Stamp And Refusal By The Marker | Proposed | On each stamping path (a run handle's `submit_grift`, an action context's `ctx.submit_grift`, a collector context's `ctx.submit_grift` and `ctx.submit_grift_batches`), each node of a `RunMinted` type whose `tap_run_id` is empty is filled with the submitting run's id before its identity is resolved. Empty means an omitted key or an explicit `null`, both filled alike: the stamp is core's, so the absent-versus-null distinction of `req-grid-node-observation-4` does not apply to it, and the field is never null once stored. The whole submission is refused, writing nothing, when such a node's `tap_run_id` is `""` or any other value that is not a UUID, or a UUID other than the submitting run's id. Two submissions in one run of the same node with no entity id and no `tap_run_id` resolve to one row; the same submission in a second run creates a second node. | Replaces the text of `-helper-3` when built. Amended 2026-12-18 (owner ruling Q244a): was "fills only a node the submission creates", which could not resolve a natural key that contains the stamp. |
| req-tap-cares-run-id-8 | Inspect Reads The Marker | Proposed | `cares.run.inspect` treats as run-minted exactly the registered types that inherit `RunMinted`, and returns for each run the nodes of those types whose `tap_run_id` is the run's id. | Replaces the "Which types are run-minted" decision and the text of `-run-inspect-2` in `tap_ai/specs/spec-tap-ai-v0.md` when built. |
| req-tap-cares-run-id-9 | The Fleet Moves In One Bump | Proposed | On the day of the core release (the breaking release after 0.9.0, expected 0.10.0), in plugin releases whose minimum TAP version includes it, every fleet plugin type whose nodes are a run's results and which holds the TAP run's id as their stamp inherits `RunMinted` and declares no run field of its own; a plugin run node type (`RunMixin`) reaches its owner through `owner_job_id` and inherits no `RunMinted`; every plugin `run_id` that means something else keeps its name. Grids are reloaded; no migration carries a `run_id` value into `tap_run_id`. No committed product boot record advances to the new core without compatible plugin pins, and every unrelated `tap_` collision the fleet scan finds is renamed in a plugin release before the core release. | Owner ruling 2026-12-18, Q238c, through Issue# 1760 - tap; release fixed by Issue# 2043 - tap comment 7848040653. Each plugin's own spec states its side. |
| req-tap-cares-run-id-10 | Written Once | Proposed | A write that would change the `tap_run_id` of an existing node of a `RunMinted` type (by `patch_node`, `replace_node`, or a GRIFT upsert that resolves to the existing node) is refused with nothing written, and the node still carries the id of the run that minted it. Through a stamping path, run B's submission addressed by entity id to run A's result is refused whether it names A's id, names B's, or omits the field (filled with B's id, `-run-id-7`). A write outside any run that restates the stored value and changes other fields is not refused. | Added 2026-12-18 (PR# 2051 - tap review): "written once" was stated without a refusal behind it. Amended the same day (owner ruling Q244a). |
| req-tap-cares-run-id-11 | Every Import Path Stamps | Proposed | A collector context's `ctx.submit_grift` and `ctx.submit_grift_batches` stamp and refuse exactly as `-run-id-7` and `-run-id-10` state, with the `CollectionJob`'s id as the run's id: a `RunMinted` node submitted there with no `tap_run_id` lands carrying the job's id, and one naming any `tap_run_id` other than the job's id is refused with its whole submission (for `submit_grift_batches`, that document's outcome is a refusal and nothing of it is written). Any GRIFT import path an emitter or other component context gains does the same. | Owner ruling 2026-12-18, Q244b. Today these paths import without stamping. |
| req-tap-cares-run-id-12 | Upgrade, Then Stamp, Then Identity | Proposed | On every run import path the order is: upgrade records and keys to the installed version (`req-grid-entity-model-version` rule 21), then fill or check `tap_run_id` on the upgraded payload, then validate, then resolve identity. Four cases are tested, each through a run import path and all four on a fixture type that ships a compatible link:<br>(a) A document at the older version of a moved type, carrying a legacy `run_id` of the submitting run, lands with `tap_run_id` set and resolves to the same row as the current-version form.<br>(b) The same document carrying run A's `run_id`, submitted by run B, is refused with nothing written.<br>(c) A record carrying both a legacy `run_id` and a disagreeing `tap_run_id` is refused by the type's step.<br>(d) An edge whose endpoint is named only by an old natural key containing `run_id` resolves to the upgraded node.<br>A plugin's vendor `run_id` is never renamed or converted.<br>Each moved type raises `MODEL_VERSION` and updates its fingerprint whichever it ships, a conversion link or a declared break. A separate test uses a fixture type that declares a break. The older document is refused at the version check, nothing is written, and the refusal names the break and its reason (rules 14 and 24). The break's declaration names a current-version reload source, or states that existing results of that type are not carried forward. | Owner's spec review, 2026-12-18, items 2 and 7(4); second review item 5; reload source by owner ruling Q265. Rules 5 to 17 of `req-grid-entity-model-version`. |
| req-tap-cares-run-id-13 | The Whole Submission Is Refused | Proposed | With no concurrent writer, a stamp refusal (`-run-id-7`, `-run-id-10`) is decided over the whole submitted document before anything of it is written. Under a concurrent writer the promise is narrower. If another writer claims an entity id that a later batch addresses after the check and before that batch commits, only the batch that meets the conflict is refused. Batches that already committed stand, and the refusal names the batch. A concurrent test pins this. Holding identity locks from the check through the last batch's commit, which would extend the whole-document promise to the concurrent case, is backlog (`req-tap-cares-run-backlog`). Here "before anything is written" means, for the refused document: zero imported mutations, no increase in `results_written`, and no produced-batch claim. Rejection and lifecycle evidence is kept: the refusal itself, the run's report diagnostic, and lifecycle writes such as a receiver opening its `ReceptionJob` on its first submission.<br>A serial document whose batch 1 is valid and whose batch 2 addresses another run's result by entity id, with `tap_run_id` omitted, leaves zero rows imported, `results_written` unchanged and no `PRODUCED_BATCH` claim. This holds under `on_rejection="abort"` (the refusal is raised) and under `on_rejection="return"` (the result carries it).<br>Through `ctx.submit_grift_batches`, documents are independent. Only the offending document is refused, and no document that already landed is rolled back. Under `"abort"`, dispatch stops at the first rejection and in-flight documents keep their outcomes, as `req-tap-cares-collector-parallel` states. One more test covers this: with one worker, a rejected first document is the only one read, and the generator supplying documents is never advanced again.<br>The action path's announcement (`req-tap-cares-action-context`) keeps its own durability contract. The announced effect entry and `effects_recorded` stand for a submission the stamp then refuses, so a refused action submission is not promised zero announced effects; the action ordering is not amended. Rollback for GRIFT errors unrelated to the stamp is unchanged. | Owner's spec review, 2026-12-18, items 3 and 7(4); second review items 3 and 4; concurrency narrowed by owner ruling Q262. |
| req-tap-cares-run-id-14 | Vendor `run_id` Shapes Are Not Run-Minted | Proposed | Two fixtures are registered without `RunMinted`: one shaped like github_core's `github_actions_run`, with an integer `run_id` in its `NATURAL_KEY`, and one shaped like its `actions_artifact`, with an integer `run_id` that is not a key field. Neither is treated as run-minted: the writer neither stamps them nor refuses them for the stamp, and `cares.run.inspect` for any run neither returns nor fails on them. Their rows still count toward the landed writes in `results_written` (`req-tap-cares-run-results-written`); they never qualify as TAP-minted results. | Owner's spec review, 2026-12-18, item 7(1). With `-run-id-6`, pins Issue# 2043 - tap. |
| req-tap-cares-run-id-15 | Vendor `run_id` Beside The Stamp | Proposed | A `RunMinted` fixture carries both a vendor integer `run_id` and `tap_run_id`. Only `tap_run_id` is stamped, indexed, used by `cares.run.inspect` to select results, and immutable; the vendor `run_id` is written as submitted and never compared with a run id. A second submission of the same node in one run finds the same row; the same submission in another run gets a different row. This is tested on the receiver path and on both collector paths (`ctx.submit_grift`, `ctx.submit_grift_batches`). Only `tap_run_id` selects a run's results. The `full` and `extended` return layers return both ids; `lite` returns neither, as it carries no data lane. Any index on the vendor field is the plugin's own. | Owner's spec review, 2026-12-18, item 7(2); second review item 2. |
| req-tap-cares-run-id-16 | The Stamp Joins The Effective Schema, For Every Reader | Proposed | For each type that inherits `RunMinted`, core composes a per-model copy of the effective field declarations (`FIELD_CRUD_SCHEMA` with the mixin's `tap_run_id` entry) and the required lists (`CREATE_REQUIRED`, `REPLACE_REQUIRED`). This happens before any consumer reads them, so the plugin lists the stamp in none of them.<br>A plugin type with its own declarations and a regular plugin UUID field is tested against every reader together:<br>• service-schema synthesis (`SERVICE_CRUD_SCHEMA`);<br>• the GRIFT data-lane builder (`tap_grid/grift/subgraph.py`, `build_data_lane`);<br>• `validate_plugin`'s payload generator;<br>• type discovery (`tap_grid/type_catalog.py`);<br>• Gryphon's UUID type checking on `n.data.tap_run_id`;<br>• model fingerprints (`req-grid-entity-model-version` rule 5);<br>• the live return layers.<br>Each reader sees `tap_run_id` beside the plugin UUID, and the plugin field keeps its own declarations. A second `RunMinted` model proves the composition never changes a sibling's declarations or the mixin's own. | Owner's spec review, 2026-12-18, item 7(3); second review item 2. |
| req-tap-cares-run-id-17 | Asserted Outside A Run | Proposed | A `RunMinted` node created outside any run import path is written with the well-formed `tap_run_id` its writer supplies. Two cases are tested: a service-layer `create_node`, and a standalone GRIFT import. Neither is refused for naming a run that did not produce the node. `cares.run.inspect` returns the node under the run its stored `tap_run_id` names. A later write that would change that value is refused (`-run-id-10`). | Owner ruling 2026-12-18, Q254a (reloads and fixtures; Q150). |
| req-tap-cares-run-id-18 | The Stamp Survives Model Hooks | Proposed | After upgrade and stamping, the `tap_run_id` UUID is invariant through key normalization (`normalized_key_values` in `tap_grid/natural_key.py`, which applies the type's `normalize_natural_key`) and through final row preparation (`prepare_for_write` in `tap_grid/models.py`). Values are compared as UUIDs, so equivalent spellings pass. A hook that returns a different UUID is refused before identity lookup, and the prepared row is checked again before it persists. This follows the rule `req-grid-entity-natural-key` already applies to a dimension entry: the hook must return it unchanged. Three cases are tested: a first insert, an update by reference, and an ordinary normalization of a plugin-owned key field, which must still succeed. A deterministic hook that copies another UUID into `tap_run_id` is refused at both points. | Owner's second spec review, 2026-12-18, item 1: today `normalized_key_values` accepts such a hook. |

## Partial Runs Are Visible
----
RID: `req-tap-cares-run-partial`

Status: `Proposed`

**Partial runs are acceptable and visible immediately.** Each GRIFT batch a run writes is committed and readable when it commits, whatever happens to the run later. Core builds:

- no write-ahead log and no staging area for run results;
- no core completeness gate that hides results until the run closes;
- no core rule that rows from an `abandoned` or `failed` run are unread or filtered;
- no core rule that turns a count mismatch into `failed`.

What a reader treats as "current" is each plugin's decision, stated in that plugin's spec. Core offers one reader helper, `latest_complete_runs(RunType, partition_by=())`, which returns, for each distinct value of the named fields, the most recent run of that type with `status = complete` and `conclusion = complete` (`req-tap-cares-run-conclusion`): a run whose code finished but which concluded `partial` is not a complete run. A plugin may use it, write its own policy, or read every run. It is offered, not mandated.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-run-partial-1 | Visible On Commit | Proposed | A node written by a run's first batch is readable through Search while the run is still `running`, and remains readable after the run is closed `abandoned`. | |
| req-tap-cares-run-partial-2 | No Core Filtering | Proposed | No core read path filters rows by the status of the run named in their `tap_run_id`. | |
| req-tap-cares-run-partial-3 | Reader Helper | Proposed | `latest_complete_runs` returns the most recent run per partition value with `status = complete` and `conclusion = complete`, and ignores `running`, `failed` and `abandoned` runs and runs that concluded `partial`. | Optional for plugins. Conclusion clause added with `req-tap-cares-run-conclusion`. |

## The `open_run` Helper
----
RID: `req-tap-cares-run-helper`

Status: `Implemented`

```python
with open_run(RunType, owner_job_id=job_id, **fields) as run:
    run.submit_grift(document)      # stamps run_id on nodes of run-minted types, counts them
    run.add("findings", n)          # a count declared in RunType.RUN_COUNTS
    run.fail("invalid_output", "…") # optional explicit failure before leaving the block
```

`open_run` is exported from `tap_cares.runs` and is the one opener of every run. Like `open()`, it opens when it is called and returns the run's handle, which is a context manager: the block closes the run on the way out. `**fields` are the run type's own fields; a field the helper writes itself (`status`, `started_at`, `owner_job_id`, the close's fields, `results_written`) is refused. The handle also carries the run's `report` (`req-tap-cares-run-report-8`), sealed at the close.

**Owner jobs open through it too.** A `SELF_OWNING` type (`RunMixin.SELF_OWNING`: `CollectionJob`, `EmissionJob`, and the `ActionJob` and `ReceptionJob` to come) opens with `owner_job_id=SELF`, and the helper writes its own minted id as `owner_job_id` in the one write that creates it (`-node-5`); any other type naming `SELF` is refused, and a `SELF_OWNING` type naming another owner is refused. An owner job's open and its close are in different processes: `run_collection` and `run_emission` call `open_run` in the admission transaction, without `with`, and the task re-creates the handle with `attach_run(RunType, run_id)` (which writes nothing) and closes the run inside its block. A start refused at its concurrency limit never opens: it is one closed record written by the kickoff (`req-tap-cares-runconfig-concurrency-7`). The handle's `close(...)` and `close_sealed(sealed)` are the conditional close itself, for a body that seals its own report (a collector's or an emitter's); once one is called, the block's exit closes nothing further.

It:

1. registers `RunType` for mop-up (idempotent; the mop-up also enumerates every installed model carrying `RunMixin`, so a type is swept after a restart even before its next open);
2. runs the mop-up for `RunType`'s own `running` rows (`req-tap-cares-run-mopup`) and, for a type that refuses overlap, takes its lock (`req-tap-cares-run-overlap`);
3. validates `owner_job_id` (`req-tap-cares-run-node-2`), mints the UUIDv7 id and writes the open;
4. yields a handle whose `submit_grift` fills `run_id` on every node of a type that declares it, refuses a node of such a type that names a different `run_id`, and adds the rows each landed batch wrote to `results_written` ([Results Written](#results-written), owner ruling 2026-12-05 Q78a). Inside the result batch's own transaction it locks the run row and refuses the batch unless the run is still `running`, and it persists the increment to `results_written` (the default recorded effect, or the run type's own effect record) in that same transaction. The mop-up's abandon takes the same row lock, so an abandon and a result batch are serialized: either the batch commits first and its effect is on the row the abandon reads, or the abandon commits first and the batch is refused whole. An abandoned run whose thread is still alive therefore cannot add results after the abandon, and the clean-up decision never misses an effect that committed;
5. on leaving the block, closes the run with the conditional write: `complete` on a normal exit; `failed` when the block raised an `Exception`, with `failure_kind` taken from the exception's `failure_kind` attribute when it has one and `error` otherwise; `failed` with `failure_kind = cancelled` when it raised a `BaseException` that is not an `Exception` (there is no `cancelled` state); or the state `run.fail(...)` set. The exception is re-raised after the close.

The helper never swallows the run's exception and never retries. A run that should be retried is a new run.

`run.add(name, n)` is a committed, checked write: in its own transaction it locks the run row, refuses (`RunNotRunning`, changing nothing) unless the run is still `running`, and persists the count at once, so a count announced before an operation survives a run killed mid-operation; the guarantee holds when `add` is called outside a caller's own transaction. `add` writes the count and nothing else: it takes no other field. A count that core writes a listed column beside (next paragraph) is not raised by `add` at all: raised alone it would run ahead of its list, so the call is refused with `ValueError`.

**Core's own listed write.** One run type needs a second column written in the count's locked step: an action job's `effects`, the list its context appends to as it raises `effects_recorded` (`req-tap-cares-action-context-8`). That is a private path of the handle (`_add_listed`), not an argument of `add`, and core's action context is its one caller. What it may write is declared by core, one branch per run type and count: `effects` beside an `ActionJob`'s `effects_recorded`, and nothing for any other type or count. Any other name is refused with `ValueError` before anything is written: the count itself, and `status`, `closed_by`, `cleanup_status`, `report` and `secret_ref` among them. A run type does not declare its own list and a caller cannot widen it. The listed write must write every column listed for the count, so a count and its list change together or not at all.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-run-helper-1 | Open, Stamp, Count, Close | Implemented | A run that submits two batches through the handle ends `complete` with `results_written` equal to the nodes created, each carrying the run's id. | |
| req-tap-cares-run-helper-2 | Exception Classified And Re-Raised | Implemented | An exception in the block closes the run `failed` with the exception's `failure_kind` (or `error`) and redacted text, and propagates unchanged. | |
| req-tap-cares-run-helper-3 | Foreign run_id Refused | Implemented | A node of a run-minted type submitted with another run's `run_id` is refused and nothing in that batch is written. | |
| req-tap-cares-run-helper-4 | Registered For Mop-Up | Implemented | After a process restart, a `running` row of a type with no new open since is still found by the tick's mop-up. | |
| req-tap-cares-run-helper-5 | Abandon Races A Result Batch | Implemented | With a run's result batch and the mop-up's abandon started concurrently, exactly one order is observed: the batch commits with `results_written` raised and the abandon then sees that effect (and sets clean-up pending), or the abandon commits and the batch is refused with nothing written. A batch never commits onto a run already closed. | Codex review scenario: abandonment racing a GRIFT commit. |
| req-tap-cares-run-helper-6 | Add Writes Only The Count | Implemented | `run.add` accepts no field beside the count. Core's listed write refuses, with nothing written, any column core does not list for the run type and count: every column on a run type with none listed, and on an `ActionJob` the count itself, `status`, `closed_by`, `cleanup_status`, `report` and `secret_ref`; `effects` beside `effects_recorded` is written. `run.add("effects_recorded")` on an `ActionJob`'s handle is refused, and so is a listed write that leaves `effects` out: the count is never raised without its entry. | Added 2026-12-05 (PR# 1736 - tap review); the last sentence in round 4. |

## Close In `finally`, Best-Effort
----
RID: `req-tap-cares-run-graceful-close`

Status: `Proposed`

A run closes itself on the way out whenever its process is still able to run code: the helper's exit path is a `finally`, and it classifies the ending with `failure_kind`. That close is best-effort. The reaper is the guarantee (`req-tap-cares-run-mopup`).

**The steady_queue limitation, named.** On `SIGTERM` the steady_queue supervisor waits its own `shutdown_timeout` and then exits; the worker's pool calls `executor.shutdown(wait=False, cancel_futures=True)`, which cancels queued work but never signals a task thread that is already running. A running run is therefore not told to stop, its `finally` does not run when the process exits under it, and it stays `running` until the mop-up finds its owner job dead: through a `FailedExecution` steady_queue records, or through the claiming process's heartbeat going stale past steady_queue's `process_alive_threshold`. TAP adds no shutdown grace period of its own, because no TAP code could use one: the running thread is never told.

A cooperative stop signal that would let a run close itself on shutdown is Backlog (`req-tap-cares-run-backlog`).

**Timeouts stay the plugin's.** Core adds no bounded-I/O requirement: connect, read and call timeouts are optional and chosen by each plugin, as the emitter section states for emitters.

**Named accepted risk: stuck workers.** A run whose code hangs (a read with no timeout, a wedged library) keeps its worker thread. The mop-up can close it `abandoned` (its owner job's process is still heartbeating, so this happens only through a deadline), but closing the row does not free the thread. The shared default queue has a small fixed thread pool (three threads today, `tap/serving.py` `QUEUE_THREADS`), so a few hung runs can occupy every thread, and anything queued behind them, abort clean-ups included, waits. The documented operational response is to restart the worker; the mop-up then closes what the restart killed, and pending clean-ups are dispatched afresh (`req-tap-cares-run-abort-cleanup`).

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-run-graceful-close-1 | Close On The Way Out | Proposed | A block that raises still writes its terminal state before the exception leaves the helper. | |
| req-tap-cares-run-graceful-close-2 | No TAP Grace Period | In Development | No TAP setting or code path waits on shutdown for a running run; a run killed with its process is closed only by the mop-up. | |
| req-tap-cares-run-graceful-close-3 | Stuck Workers Named | In Development | The spec names hung runs holding worker threads after they are closed `abandoned` as an accepted risk, with restarting the worker as the documented response; core adds no timeout requirement. | Timeouts stay optional and plugin-owned. |

## Mop-Up By The Reaper
----
RID: `req-tap-cares-run-mopup`

Status: `Proposed`

This requirement extends `req-tap-cares-collector-job-reaper` (in `spec-tap-cares-collector.md`) to runs. The reaper's existing rules carry over unchanged: derive from evidence, never guess; lock the row through the re-check and the write; one bad row is logged and skipped and never cancels the sweep or the tick.

**When it runs.** Twice, with no new interval:

- at the scheduler tick, inside the existing reaper call in `evaluate_tick`, after the job sweep and before any schedule's active-run count is read;
- when the next run of a type opens (`req-tap-cares-run-helper`, step 2), for that type's `running` rows only.

**What closes a run.** For each `running` run, in order:

1. Its owner job resolves and is terminal → `abandoned`, `failure_kind = abandoned`, naming the job and its status. This is the cascade: when the reaper reaps a job, the runs it owned are closed in the same tick.
2. The run records a `deadline_at` that has passed → `abandoned`, `failure_kind = deadline_exceeded`. Only run types that declare a deadline record one; an `EmissionJob` always does (`req-tap-cares-v0-emitter`).
3. Its owner job resolves, is not terminal, and the reaper's derive steps find the job dead (a `FailedExecution`, no steady_queue `Job`, a `Job` already finished, a claiming process past `process_alive_threshold`) → the job is reaped as today and the run is closed by step 1. At open time the same derive steps are applied to the owner job, so a run of a dead job does not wait for the next tick.
4. Its owner job does not resolve at all → the reaper's existing flat-age fallback, measured from the run's `started_at`; past it, `abandoned`.
5. Otherwise the run is left alone.

An `EmissionJob`, being its own owner, goes straight to the reaper's derive steps for its own task (step 3 applied to itself), and its deadline (step 2). An `ActionJob` is swept the same way, and always records a deadline (`req-tap-cares-action-deadline` in `spec-tap-cares-action.md`). A `ReceptionJob` has no task to judge. In this version it records no `deadline_at`: the request deadline and the deadline sweep of receptions are Backlog (owner ruling 2026-12-05, Q70; `req-tap-cares-receiver-limits-3`). One a dead web process left `running` is closed by the reaper's existing 30-minute flat-age fallback from `started_at`, the one step 4 applies, with no number of its own (owner ruling 2026-12-05, Q84a); its abandon is written by the shared receiver actor on the bookkeeping path (`req-tap-cares-receiver-actor`).

**The write.** The abandon is the conditional close of `req-tap-cares-run-lifecycle` with `closed_by = mop_up`, `finished_at = now`, and a `failure` beginning `Abandoned:` naming which step fired. It is written under the program actor of the capability that owns the job, on a batch of its own labelled `Run mop-up`.

**Clean-up dispatch rides the same two moments.** At the tick and at open, after closing runs, the mop-up dispatches pending abort clean-ups and recovers lost ones (`req-tap-cares-run-abort-cleanup`).

**No new numbers.** The mop-up uses the reaper's existing 30-minute flat-age fallback and steady_queue's own `process_alive_threshold`, read from steady_queue as the reaper already does. It adds no interval, no timeout and no threshold. There is no resume: an abandoned run stays abandoned, and a retry is a new run. Abandoned and failed rows are kept; their retention is a later decision (`req-tap-cares-run-backlog`).

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-run-mopup-1 | Cascade From A Terminal Job | In Development | A `running` run whose owner job is `SUCCESSFUL` or `FAILED` (or a terminal `EmissionJob`) is closed `abandoned` by the next tick, `closed_by = mop_up`, with a failure naming the job. | Includes a job the reaper reaped in the same tick. |
| req-tap-cares-run-mopup-2 | Checked At Open | In Development | Opening a run of a type sweeps that type's `running` rows first, applying the same steps, so a stale run of a dead job is closed before the new one opens. | |
| req-tap-cares-run-mopup-3 | Live Runs Untouched | In Development | A run whose owner job is claimed by a process heartbeating within `process_alive_threshold`, and whose deadline (if any) has not passed, is left `running`. | |
| req-tap-cares-run-mopup-4 | Deadline Closes The Run | In Development | A `running` run past its `deadline_at` is closed `abandoned` with `failure_kind = deadline_exceeded`, whether or not its thread is alive. A consumer that limits concurrency (the scheduler's overlap count) keeps counting such a run until its owner job's task has finished. | Core cannot stop the thread; owner ruling 2026-11-25 holds the slot. |
| req-tap-cares-run-mopup-5 | Existing Numbers Only | In Development | The mop-up reads the reaper's existing flat-age constant and steady_queue's `process_alive_threshold`; it declares no constant, setting or recurring task of its own. | `req-tap-cares-collector-job-reaper-1` still forbids a second recurring task. |
| req-tap-cares-run-mopup-6 | Locked, Fail-Soft | In Development | Each abandon holds a row lock through re-check and write; an exception on one row is logged with its run id and the sweep continues. | Mirrors `req-tap-cares-collector-job-reaper-6` and `-7`. |
| req-tap-cares-run-mopup-7 | No Resume | In Development | Nothing reopens an `abandoned` or `failed` run; a retry opens a new run with a new id. | |
| req-tap-cares-run-mopup-8 | Orphaned ReceptionJob Swept By Age | Implemented | A `ReceptionJob` left `running` (its web process died mid-request) is closed `abandoned` by the first tick after it is older than the reaper's existing flat-age fallback, measured from `started_at`, written by the shared receiver actor on the bookkeeping path; a younger running one is left alone; a `ReceptionJob` already closed because its handler returned is never abandoned while its response is still being delivered. | `spec-tap-cares-receiver.md`, added 2026-12-04 (PR #1619); delivery case round 7. Changed 2026-12-05: was "Swept By Deadline"; `deadline_at` and the deadline sweep are Backlog (owner ruling 2026-12-05, Q70), so the orphan case is the flat-age fallback (owner ruling 2026-12-05, Q84a). |

## Abort Clean-Up Hook
----
RID: `req-tap-cares-run-abort-cleanup`

Status: `Proposed`

A collector, emitter or action class may supply `on_abort(self, run)`. The default is a no-op. It exists for side effects a run leaves behind that only the plugin understands: a multipart upload to cancel, a lease to release, a half-written remote draft to delete.

**When it runs at all.** Only for a run closed from outside (`closed_by = mop_up`) **that recorded at least one effect**. `spec-tap-cares-run-cancel.md` extends this to a cancelled run (`req-tap-cares-cancel-effects`) and holds the dispatch until the run's task has stopped (`req-tap-cares-cancel-cleanup-timing`). A run type defines what counts as a recorded effect through `RunMixin.recorded_effects(run)`; the default is a committed batch attributed to the run that wrote a row, read as `results_written > 0` (owner ruling 2026-12-05, Q78b; `req-tap-cares-run-results-written`), so a run that only updated rows has recorded an effect, and an emitter's is at least one send record made with a proceeding permit (a non-dry-run `record_send`, `req-tap-cares-v0-emitter`). So the hook never runs after a dry run, nor after a run that was unarmed or `arm_stale` (both are dry runs), because those runs record no effect. For an emitter it fires once, for the `EmissionJob`; the emitter's own run nodes that the same act abandons through the cascade do not fire it again, since the job is the outermost run. For a collector, it fires once for each of its run nodes the mop-up abandons, and once for its `CollectionJob` when the batches the collector landed through its context recorded an effect; those batches are counted on the job and a run node's on the node, so no batch is behind two clean-ups. For an action it fires once, for the `ActionJob`, whose recorded effect is `effects_recorded > 0`, a count its context raises before each mutation, a stored file included (`req-tap-cares-action-context`).

**Dispatch is recoverable (a transactional outbox).** The reaper never runs the hook inline and never enqueues it directly. In the same transaction as the abandon, it sets `cleanup_status = pending`. The pending row is the outbox: it commits with the abandon or not at all, so no clean-up is lost between deciding on it and dispatching it. The scheduler tick, and the next open of the run's type, turn pending rows into tasks: each pending row is locked, a task is enqueued carrying only the run type and run id, its id is written to `cleanup_task_id`, and the row is marked `enqueued`. Dispatch is deduplicated by run id: a row that is not `pending` under the lock is skipped, so one run never has two live clean-up tasks.

**What is recovered and what is not.** The two cases are told apart by `cleanup_started_at`, which the task writes immediately before calling the hook.

**The task claims before it acts.** Dispatch can enqueue a task and then lose the transaction that would have recorded `enqueued` (a rollback, or a death between the two), so the next tick may enqueue a second task for the same run. The task makes that harmless whatever the queue guarantees: in one transaction it locks the run row, and sets `cleanup_started_at` only if it is still empty (after the refusal checks below). A task that finds it already set, or the row already terminal for clean-up, exits without calling the hook. Exactly one task ever calls `on_abort` for a run (owner ruling 2026-11-25, raised in PR# 1372 - tap review).

- *Recovered:* a task that was lost or never started. An `enqueued` row with no `cleanup_started_at` whose task the reaper's existing derive steps find gone or dead (no steady_queue `Job`, a `FailedExecution`, a finished `Job`, a claim past `process_alive_threshold`, or the flat-age fallback for an id steady_queue cannot resolve) is set back to `pending` and dispatched again. Nothing plugin-side has run, so this is safe.
- *Not retried:* a hook that ran. Once `cleanup_started_at` is set the clean-up is never dispatched again. A hook that returned or raised a failure is recorded `failed` with the redacted `cleanup_failure`. A task that died after `cleanup_started_at` was set is recorded `failed` by the sweep, naming the evidence, because the hook may have done part of its work.

**What it receives.** The task's payload is the run type and the run's entity id, nothing else. The task loads the persisted run and its owner job, resolves the capability class from the job's `Collector`, `Emitter` or `Action` node, and constructs it from **the configuration revision the run pinned** (the history row the owner job names, never the configuration as it stands now), with **the credential currently stored** at the `secret_ref` the run recorded (so a rotated credential is used), only after the check below passes. A clean-up therefore acts under the run's own settings or not at all. This is built for actions (`req-tap-cares-action-deadline`). It is owed for collectors and emitters (Issue# 1701 - tap, point 6), whose clean-up still reads the settings from the configuration's live row: an emitter's is refused first when the configuration's latest revision is not the one the run recorded (`req-tap-cares-v0-emitter-23`), which leaves only an edit that commits between that check and the read; a collector's has no such check and is built with the configuration as it stands. Where the clean-up sends is the plugin's own business, as it is for the run. No in-memory state of the dead run is available, by design.

**When it is refused instead.** Before writing `cleanup_started_at`, the task checks that the code has not changed. If it has, it sets `cleanup_status = refused`, puts the reason in `cleanup_failure`, never calls the hook, and never dispatches it again. A person handles a refused clean-up.

- *The code changed* (`code_changed`). The currently registered class's `source_hash` must equal the `source_hash` recorded for the run (on its owner job, `req-tap-cares-collector-version` rule 4; on an `EmissionJob` itself). Otherwise the clean-up would be run by code that did not make the effects. v0 has no compatibility declaration and no way to authorize a clean-up across versions; both are Backlog (`req-tap-cares-run-backlog`). Temporal's worker versioning is the larger form of the same problem: work started under one build has to be finished by a compatible one.

Checks on where a clean-up sends (recorded destinations, a current destination grant) are not in v0; they belong to the security build-out in Issue# 1369 - tap (`req-tap-cares-v0-emitter`, "Deferred to Issue# 1369 - tap").

`refused` is its own value rather than `failed` because the hook never ran: nothing on the other side was touched, and the run's effects are still there for a person to deal with.

**What it must be.** Idempotent, and safe when the run was actually alive: a deadline abandon closes a run whose thread may still be running. The outcome is recorded on the run: `cleanup_status = succeeded`, or `failed` with the redacted `cleanup_failure`.

**In-process failures are the plugin's.** Plugin code that fails in its own process handles its own clean-up there, and may call its own `on_abort` to do so. The reaper does not fire the hook for a run its own code closed.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-run-abort-cleanup-1 | Pending In The Abandon, Dispatched Later | In Development | Abandoning a run whose class overrides `on_abort` and that recorded an effect sets `cleanup_status = pending` in the abandon's own transaction; the reaper calls no plugin code and enqueues nothing; the next tick or open of the type enqueues one task carrying only the run type and id, records `cleanup_task_id`, and marks the row `enqueued`. | Transactional outbox. |
| req-tap-cares-run-abort-cleanup-2 | Outside Endings Only | In Development | A run closed `failed` or `complete` by its own code never gets a clean-up task from the reaper. | |
| req-tap-cares-run-abort-cleanup-3 | Outcome Recorded, Not Retried | In Development | A clean-up whose hook raises or reports failure leaves `cleanup_status = failed` with redacted text and is never dispatched again; one that returns leaves `succeeded`; a task that died after `cleanup_started_at` was set is recorded `failed`, not re-dispatched. | |
| req-tap-cares-run-abort-cleanup-4 | Persisted Record, Pinned Revision, Current Credential | In Development | The hook receives the persisted run. For an action, the task constructs the class from the owner job's `Action` node with the settings of the configuration revision the run pinned and the credential currently stored at the `secret_ref` the run recorded. A test rotates the envelope's credential after the abandon and observes the hook run with the new credential; a test that edits the configuration after the binding check has passed observes the hook built with the pinned revision's settings and the recorded envelope. | Reworded 2026-12-05 (PR# 1736 - tap review): it was titled "Persisted Records, Current Configuration" and required the live configuration, which "What it receives" forbids. The action's tests are `req-tap-cares-action-deadline-6`'s. The collector's and the emitter's half is `-9`. The retargeting scenario (recorded destinations, `destination_no_longer_granted`) moved to Backlog under Issue# 1369 - tap by owner ruling 2026-11-25. |
| req-tap-cares-run-abort-cleanup-5 | Default No-Op | In Development | A class that does not override `on_abort` gets no clean-up task and its run's `cleanup_status` stays empty. | |
| req-tap-cares-run-abort-cleanup-6 | Only After A Recorded Effect | In Development | An abandoned run for which `recorded_effects(run)` is false (for an emitter: a dry run, or an unarmed or `arm_stale` run) gets no clean-up and `cleanup_status` stays empty. | |
| req-tap-cares-run-abort-cleanup-7 | Lost Dispatch Recovered | In Development | An `enqueued` row with no `cleanup_started_at` whose task the reaper's derive steps find gone or dead returns to `pending` and is dispatched once more. The task claims under a lock on the run row by setting `cleanup_started_at` only while it is empty, so when two tasks run for one run (an enqueue whose `enqueued` write was lost), exactly one calls the hook and the other exits without calling it. | Uses only the reaper's existing evidence and numbers; the claim makes a doubled enqueue harmless regardless of queue guarantees. |
| req-tap-cares-run-abort-cleanup-8 | Code Changed, Refused | In Development | A test abandons a run, changes the registered class so its `source_hash` differs from the run's, and observes `cleanup_status = refused` with `code_changed`, the hook never called, and no re-dispatch. | Codex review scenario: clean-up after a code change. |
| req-tap-cares-run-abort-cleanup-9 | Collector And Emitter Clean-Up From The Pinned Revision | Proposed | A collector's and an emitter's clean-up constructs the class with the settings of the configuration revision the run pinned and the credential currently stored at the `secret_ref` the run recorded, as an action's does (`-4`). | Owed, not built (Issue# 1701 - tap, point 6). As built today both read the settings from the configuration's live row and use the credential currently stored: an emitter's only after its latest revision is checked against the one the run recorded (`req-tap-cares-v0-emitter-23`), a collector's with no such check ("What it receives"). No collector or emitter code changes with this criterion. |

## Overlap Per Run Type
----
RID: `req-tap-cares-run-overlap`

Status: `Proposed`

**Runs of a collector or emitter take their overlap from the component's declaration.** A run type whose owner job belongs to a collector, an emitter or an action does not default to overlap: its overlap is the component's `OVERLAP_WITHIN_CONFIGURATION` / `OVERLAP_ACROSS_CONFIGURATIONS` (and any `max_concurrent_runs` on the configuration), decided once when the owner job is admitted (`req-tap-cares-runconfig-concurrency`, owner ruling 2026-11-25), and `ALLOW_OVERLAP` does not apply to it. Under `req-tap-cares-run-node-2` every run's owner job is a `CollectionJob`, an `EmissionJob` or an `ActionJob`, so today that is every run type.

**A declaration there is refused, never honoured or ignored** (owner ruling 2026-12-04, Q53a). A component's job is a `SELF_OWNING` owner job. An owner job type that declares `ALLOW_OVERLAP` in its own class body (or a class between it and `RunMixin`) fails the system check `tap_cares.E002` and is refused when `open_run` registers it; a run type that declares it is refused by `open_run` with `RunOpenRefused`, naming this rule, when its `owner_job_id` resolves to a component's job, before the mop-up or any other write. Inheriting `RunMixin`'s default is not a declaration. `ALLOW_OVERLAP` is never read as one running row per type for a run under a component's job.

**Other run types are left as they were.** For a run type whose owner job belongs to neither, overlap is declared with `ALLOW_OVERLAP`, default `True`: two runs of the same type may execute at once. A type that sets it to `False` refuses overlap at open, as below.

**What counts is what is still executing, not only what is `running`.** A run is executing while its status is `running`, and also while it was closed from outside (`closed_by = mop_up`) but its owner job's task has not finished: the reaper's derive steps still find that task claimed by a live process. A deadline-abandoned run whose thread is still working is the case this covers. This is the same rule the scheduler uses to hold a slot for a deadline-abandoned emission (`req-tap-cares-run-mopup-4`), so `ALLOW_OVERLAP = False` and the scheduler's overlap count agree.

The open takes a transaction-scoped row lock keyed on the run type, runs the mop-up for that type, and refuses the open (`RunOverlapRefused`) if an executing run of the type remains; otherwise it writes the open in the same transaction. The lock is released when that transaction ends and is never held for the run's duration. The lock is a claim through the identity-lock helper (`claim_identity_keys`, `req-grid-entity-identity-lock`) on one namespaced key per run type: a row lock on `tap_identity_lock`, held to the end of the claiming transaction. (Changed 2026-12-04: this said a PostgreSQL advisory lock. Runtime code takes no transaction-scoped advisory lock; the identity lock's row claim replaced them, Issue# 1348 - tap, and `req-grid-entity-identity-lock-1`'s test refuses one.)

The row claim is PostgreSQL-specific (its function and `FOR UPDATE` semantics). A future SQLite shape needs its own serialization here (`tap_grid/specs/spec-grid-sqlite-portability-BACKLOG.md`).

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-run-overlap-1 | Allowed By Default | Proposed | Two concurrent opens of a type that does not set `ALLOW_OVERLAP = False` both succeed. | Applies only to a run type whose owner job is not a collector's, an emitter's or an action's; those follow `req-tap-cares-runconfig-concurrency`. |
| req-tap-cares-run-overlap-2 | Refused Under The Lock | Proposed | For a type with `ALLOW_OVERLAP = False`, of two concurrent opens exactly one succeeds and the other raises `RunOverlapRefused`; a stale `running` row of a dead job is mopped up first and does not block the open; a deadline-abandoned run whose owner task is still claimed by a live process does block it. | Matches the scheduler's slot hold. |
| req-tap-cares-run-overlap-3 | Declaration Refused Under A Component | Implemented | An owner job type (`SELF_OWNING`) that declares `ALLOW_OVERLAP` fails system check `tap_cares.E002` and its `open_run` is refused; a run type that declares `ALLOW_OVERLAP` and is opened with an `owner_job_id` of a component's job is refused with `RunOpenRefused` naming the rule, and nothing is written; a type that only inherits the default opens. | Owner ruling 2026-12-04, Q53a. |

## `CollectionJob` Adopts The Convention
----
RID: `req-tap-cares-run-collection-job`

Status: `In Development`

`CollectionJob` carries `RunMixin`, exactly as `EmissionJob` does (`req-tap-cares-v0-emitter`): its fields, its four states, the conditional close from `running`, and the mop-up. Its `owner_job_id` is its own entity id, under the same atomic self-owning bootstrap `req-tap-cares-run-node-5` grants `EmissionJob`, which this requirement extends to `CollectionJob` and to no other type. After it there is one run model for collectors and emitters, and one home for the run report.

**States.** `READY`, `RUNNING`, `SUCCESSFUL` and `FAILED` are replaced by `running`, `complete`, `failed` and `abandoned`. `running` covers the job from kickoff until it closes, queued or executing, as it does for `EmissionJob`; "queued but not started" stays readable as `running` with `task_started_at` empty. The reaper's job sweep (`req-tap-cares-collector-job-reaper`) and the run mop-up become one sweep, since a `CollectionJob` is now a run.

**One delivery starts the run.** The queue can hand one task to a second worker. The task's start is claimed under the job's row lock, and only while `task_started_at` is empty: the first claim wins, as it does for an emission and an action (`req-tap-cares-action-execution-7`). A delivery that finds `task_started_at` set is turned away and says so in a warning that names the job and the time it started (`[0c4f]`). It writes nothing: no `task_started_at`, no pinned revision or code identity, no status, no close; and the collector's code does not run. That holds for whatever the delivery found on its way to the claim: a configuration it could not read or a count of import workers it would not fit are that delivery's findings, not the run's, and are dropped with it. The start writes nothing before the row lock: what a delivery found is acted on only in the transaction that holds the job's row lock and has read the run `running` and `task_started_at` empty, so the close of a run that is misconfigured, failed to start or was refused its import workers is made by the delivery that would have started it, and by no other (Codex on PR# 1752 - tap). The claim does not ask whether the execution that claimed first is still alive. A run whose task died is abandoned by the mop-up, by age, so liveness has one judge (owner ruling, hard-things Q84a; Issue# 1747 - tap). A delivery retried before any delivery claimed (`task_started_at` still empty) starts the run as a first delivery does.

**What stays collector-specific.** `self_test`, `manual_run` and `manual_run_source`, the version fields of `req-tap-cares-collector-version`, `task_result_id` and the lifecycle timestamps stay on `CollectionJob` as typed fields. `summary` and `results` move into the report (`req-tap-cares-run-report`, `req-tap-cares-run-diagnostics`).

**A clean cutover.** There are no field deployments (owner ruling 2026-11-13: reload over backfill), so the migration replaces the states and fields and drops the old ones; there is no dual-read period and no compatibility shim.

**What an upgraded install loses (owner rulings 2026-12-01 Q112e, 2026-12-02 Q121a).** An install upgraded by `migrate` from v0.6.3 or earlier keeps every run, with its state folded (`READY` and `RUNNING` to `running`, `SUCCESSFUL` to `complete`, `FAILED` to `failed`; `tap_cares` `0003_collection_job_run_states`) and a conclusion derived from it (`0005_run_report_conclusions`). It loses each old run's `summary` text and `results` lists: `0004_run_report` drops both columns, on `CollectionJob` and its history, and does not carry them into the report, which stays empty for such a run because nothing those fields held fits its scopes, counts and diagnostics. The drop is declared (`Drop`, `req-boot-upgrade-parity-8`), so the upgrade lane checks it rather than failing it. If an upgraded install shows old runs with a conclusion but an empty report and no summary, that is this, not a lost write. Anyone who needs the old text reads it before upgrading. Each migration that rewrites rows is separate from the one that changes the schema, because PostgreSQL otherwise refuses the index build (`req-boot-upgrade-parity-9`). Every reader of the old status values moves in the same build change: the Administrivia run list and run detail, the boot gate's collector checks (`spec-dev-boot-collectors.md`), the scheduler's active-run count and previous-run lookup (`spec-tap-cares-scheduler.md`, `req-tap-cares-runconfig-series`), the watermark's "only successful jobs" rule (`req-tap-cares-progressive-watermark-8`), and the reconcile previous-run lookup (`req-grid-reconcile-previous-run`). Each of those specs is amended in that change to name `status = complete` and, where it meant "a good run", `conclusion = complete`.

**The core change and the plugin cutovers ship together.** `run(self, ctx)` and the scope declaration rule break every collector that has not cut over: under explicit-over-silent, a collector that never declares scopes fails every run. So the core release that carries them is a compatibility break, handled the way the run-configuration cutover was. Plugins cut over against its release candidate before it is tagged, and the release is not tagged while any plugin pinned by a shipped boot profile still calls `run(self)` or never declares its scopes. There is no period in which core accepts both shapes.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-run-collection-job-1 | One Mixin For Both Jobs | Implemented | `CollectionJob` inherits `RunMixin`, carries every field in the run node table, and is created in one write with `owner_job_id` equal to its own entity id; a run type that is not `SELF_OWNING` naming itself as owner is refused. | Extends `req-tap-cares-run-node-5`. The boundary is the `RunMixin.SELF_OWNING` flag, not a list of class names: `ActionJob` and `ReceptionJob` set it too (`-node-6`, `-node-7`); reworded 2026-12-04 (PR #1671 review). |
| req-tap-cares-run-collection-job-2 | Old States Gone | Implemented | `CollectionJob.status` accepts exactly `running`, `complete`, `failed`, `abandoned`; a write of `READY`, `RUNNING`, `SUCCESSFUL` or `FAILED` is refused, and no code path or template compares against the old values. | Clean cutover. |
| req-tap-cares-run-collection-job-3 | One Sweep | Implemented | A `CollectionJob` whose task died is closed `abandoned` by the run mop-up with `closed_by = mop_up`, through the same derive steps the reaper uses today, and the reaper keeps no separate job-status write. | |
| req-tap-cares-run-collection-job-5 | One Delivery Starts The Run | Implemented | Of two deliveries of one collection task, the first claims the start and runs. The second, whether it reads the job after the first claimed or reaches the row lock after it, is turned away with a warning naming the job: `task_started_at`, the pinned revision, the status and the import workers the run is counted at are unchanged, and the collector's code is not entered; that holds when the second delivery met a configuration it could not read, a start failure or a refusal of its import workers on the way. A close made by a start is written while the job's row lock is held and the start is unclaimed. A delivery of a task no delivery has claimed starts the run. | "One delivery starts the run". Issue# 1747 - tap. |
| req-tap-cares-run-collection-job-4 | Readers Moved Together | Implemented | The build change that lands `-2` amends every spec named above and passes their tests against the new states in the same pull request. | |

## The Run Report
----
RID: `req-tap-cares-run-report`

Status: `In Development`

**The problem it replaces.** Before this requirement, core learned how a collector run went by reading attributes off the live collector instance after `run()` returned or raised: `summary`, `results`, `_surfaces`, `_surfaces_declared`, `_produced_batches` and `_account_identity`, in about fifteen `getattr` reads in `tap_cares/tasks.py`. Success or failure was decided only by whether `run()` raised, so a run that read half of what it was asked to read and said so in a warning was recorded `SUCCESSFUL`. Emitters already reported through a core-owned `EmissionContext`, but into fields of their own, so the two components described a run in two different shapes, and plugins with run nodes of their own (qualys's `QualysScanRun`) invented a third.

**The report.** Every run node carries one JSON document, `report`, that says how the run went. It is written once, by core, in the close: the conditional write of `req-tap-cares-run-lifecycle` writes `status`, `conclusion`, `conclusion_reason` and `report` in the same row update. The report is never written mid-run and never updated after the close, with one exception, bounded below: late delivery evidence on an `EmissionJob` (`req-tap-cares-v0-emitter`, "Late evidence") may amend its destination scope ("Late delivery evidence"). One fact is persisted before the close: the component's scope declaration. When it calls `declare_scopes` or `declare_no_scopes`, core writes the declared list (or `[]`) to the run's `declared_scopes` field, under the row lock and only while the run is `running`. Nothing else of the report is written then (owner ruling 2026-12-01, Q112a).

**Built on a context, sealed by core.** The component does not return a report and core does not read one off the instance. Core constructs a `RunContext` for each run and hands it in: `emit(self, ctx)` already receives one (`EmissionContext` becomes a `RunContext` with its emitter calls), and `run(self, ctx)` receives one for collectors, replacing the no-argument `run(self)` of `req-tap-cares-collector-module-class-4`. The component builds its report through `ctx.report`:

```python
def run(self, ctx: CollectionContext) -> None:
    ctx.report.declare_scopes([Scope("account", acct) for acct in accounts])
    ...
    ctx.report.warn(site="a8f3", message_code="PAGE_SKIPPED", message="…", message_data={...})
    ctx.report.scope_done(Scope("account", acct), "partial", reason="pagination_truncated")
    ctx.report.set_summary("Imported 4,210 findings from 3 of 4 accounts")
    ctx.report.extension("qualys.scan", schema_version="1", data={...})
    ctx.report.conclude("partial", reason="scope_partial")   # optional; see the conclusion rule
```

The context is core's object and lives in core's frame, not on the instance, so a run that raises still leaves core holding everything it recorded before the raise. The completeness surfaces (`record_surface`, `declare_no_surfaces`), the produced-batch accounting of `submit_grift`, and `confirm_account` move onto the context in the same change, so no fact core needs is left on the instance. `CollectorBase.record_info`, `record_warn`, `record_error` and the instance `summary` are removed when the fleet has cut over; during the cutover they are not kept as delegates, because a delegate is the same introspection under another name.

**Sealing.** At close core seals the report, in this order:

1. it stamps `schema_version` and computes the counts (`req-tap-cares-run-diagnostics`);
2. it sanitizes every string anywhere in the document, at any depth, including `message_data` and extension `data`. Two passes run (`req-tap-cares-secrets-redaction`): key-name redaction, which masks the value under a sensitive key, and known-value masking through the process masker (`tap.secret_masker.mask`), which masks every value the masker holds wherever it appears, under whatever key. That covers the string leaves of every envelope (`register_secret_data`, called wherever an envelope is built) and every credential a component mints or receives at run time, such as a session token or an API-returned key, which the component must register with `mask_value` the moment it holds it (owner ruling 2026-11-28, cares-config Q15f). A runtime secret the component never registered is the component's defect, and the report gives it no special path. Sanitizing is generic and reads no domain meaning, so it does not breach `req-tap-cares-run-extensions-3`;
3. it applies the conclusion rule (`req-tap-cares-run-conclusion`);
4. it validates the **sanitized** document, the bytes that will be stored, against the pinned schema `tap_cares/schemas/run_report.schema.json`, and each extension block against its own (`req-tap-cares-run-extensions`);
5. it writes it.

Validation runs after sanitizing, because masking can change a value a schema constrains. A block that only fails because masking changed it is invalid like any other: a component that echoes its credential into a constrained field has a defect, and the safe fallback is the one below, which stores none of the component's report. A report that fails validation is not written as given: the run closes `failed` with `failure_kind = invalid_output` and `conclusion_reason = invalid_report`, and core writes a report holding only what it produced itself, with a core diagnostic `RUN_REPORT_INVALID` naming the failing path (never the offending value).

**Reconciliation waits on the conclusion.** Destructive reconciliation (`req-grid-reconcile-verb`: retiring what a complete walk did not see) runs only for a run whose report sealed valid with `status = complete` and `conclusion = complete`. It stays inside the one transaction that also writes the terminal row (today's boundary in `run_collector`: a tombstone never survives a run that could not record itself). The seal and the conclusion are therefore decided **before** the reconcile phase, never after it. A run that concludes `partial` or `failed`, or whose report is invalid, retires nothing. Its collected upserts stay visible (`req-tap-cares-run-partial`), and its terminal write commits without any retirement. A partial run's evidence licenses no reconciliation in v0. Narrowing that to the scopes that did complete is a later decision, and it would need the completeness statement's per-surface evidence to line up with scopes. It is backlogged as tap#1457.

**Runs closed from outside.** The mop-up writes the report of a run it abandons: `conclusion = failed`, `conclusion_reason` equal to the `failure_kind` (`abandoned`, `deadline_exceeded`), every scope in the run's persisted `declared_scopes` marked `failed` with reason `run_abandoned`, and no component diagnostics, since the context died with the process. It says so: a core diagnostic `RUN_ABANDONED_NO_REPORT` records that the component's own report was lost, and `scopes_declared = lost` (below) keeps that ending apart from a run that declared no scopes. Losing the in-memory diagnostics of a run whose worker died is accepted for v0.

**Endings core writes alone.** Some runs close without the component's code doing any work. Core writes their whole report, and the declaration rule of `req-tap-cares-run-conclusion` does not apply to them, because no component code ran that could have declared anything:

| Ending | `status` / `conclusion` / `conclusion_reason` | Report |
| --- | --- | --- |
| A `self_test_only` run whose self-test passed | `complete` / `complete` / empty | One core scope `self_test:readiness`, `complete`; `summary` says no collection or delivery was performed; `scopes_declared = core` |
| A self-test that found the component not runnable | `failed` / `failed` / `not_ready` | The self-test summary; scope `self_test:readiness` `failed` / `not_ready`; `scopes_declared = core` |
| A run configuration, envelope or component class that does not resolve or validate before the component is constructed | `failed` / `failed` / `misconfigured`, the code core already uses for these exits (`tap_cares/tasks.py`, `tap_cares/emission.py`) | Core diagnostics only, keeping the existing codes such as `RUN_CONFIGURATION_INVALID`; `scopes_declared = core` |

The self-test detail itself stays in the job's typed `self_test` field. The run mode stays a typed field on the job too, so a reader never infers "collected nothing" from a `complete` conclusion; it reads the mode.

**Which ending names the reason.** When more than one ending applies, the first in this order sets `conclusion_reason`, and the later ones are kept as core diagnostics:

1. an ending core wrote alone (the table above);
2. a run closed from outside (`abandoned`, `deadline_exceeded`);
3. the component's code raised (`error`, or the exception's `failure_kind`): a run that raises before declaring scopes is `error`, not `scopes_undeclared`, and records `scopes_declared = undeclared`;
4. an invalid report (`invalid_report`);
5. scopes never declared (`scopes_undeclared`);
6. the scope-derived or stated conclusion.

**`scopes_declared`.** The report records how its scope list came to be: `declared` (the component listed scopes), `none` (the component declared it has none), `undeclared` (the component never said), `lost` (the run was abandoned and its context died), or `core` (a core-only ending). Each case reads differently, and none is inferred from an empty list.

**Late delivery evidence.** When `record_outcome` or `conclude_delivery` adds evidence to an `EmissionJob` that has already closed (`req-tap-cares-v0-emitter`, "Late evidence"), the report amendment is narrow. Under the same job-row lock `record_outcome` already takes, core re-reads the **persisted** report, never the surviving worker's context. It may change only the destination scope's `status`, `reason` and `message`, re-derived from the new `outcome` by the agreement table in `req-tap-cares-run-conclusion`, and it stamps that scope's `amended_at`. `status`, `conclusion`, `conclusion_reason`, every diagnostic (including `RUN_ABANDONED_NO_REPORT`), the counts, `scopes_declared`, the pointers and every extension stay exactly as sealed. The amended document is sanitized and validated as at the seal; if it fails, the amendment is not written, and the evidence still lands on `sends` as it does today.

**Every run node, not only jobs.** `report` is a `RunMixin` field, so a run node a plugin opens with `open_run` under a job carries one too. The `open_run` handle exposes the same `report` builder, and the helper seals it at its own close. A plugin run node's report describes that run; the owner job's report describes the component's run as a whole.

**Version.** The document carries `schema_version`, a string that changes when the schema changes in a way an older reader would misread. The component's identity is not copied into the report: it is on the owner job (`req-tap-cares-run-node-3`), and a report is always read with its run node. This is a deliberate difference from OpenLineage, whose events travel without their run record and so carry a `_producer` each.

**Top-level shape** (the pinned schema is canonical; every field is described there):

| Key | Contents |
| --- | --- |
| `schema_version` | The report schema version |
| `scopes_declared` | How the scope list came to be: `declared`, `none`, `undeclared`, `lost` or `core` (`req-tap-cares-run-report`, "`scopes_declared`") |
| `summary` | The human one-liner for the run, success or failure; the bound `CollectionJob.summary` had (2048 characters) carries over unchanged, and is not a new limit |
| `scopes` | The declared scopes and each one's terminal status (`req-tap-cares-run-conclusion`) |
| `counts` | Authoritative counts by level and message code, and the component's own named counts (`req-tap-cares-run-diagnostics`) |
| `diagnostics` | The capped sample of message objects, by level, with the truncation marker (`req-tap-cares-run-diagnostics`) |
| `pointers` | Where the facts the report does not copy live (`req-tap-cares-run-report-pointers`) |
| `extensions` | Namespaced plugin blocks (`req-tap-cares-run-extensions`) |

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-run-report-1 | Written In The Close, Once | Implemented | `report`, `conclusion` and `conclusion_reason` are written in the same conditional row update as the terminal `status`; no code path writes `report` while the run is `running` or after it closes, except the emitter's late-evidence re-seal of its delivery section. | |
| req-tap-cares-run-report-2 | No Instance Introspection | Implemented | The collector and emitter task bodies read nothing from the component instance after construction: a guard test fails any `getattr`, `vars`, `__dict__` or attribute read on the instance in `tap_cares/tasks.py` and the emitter task other than calling `run` / `emit`. | Retires the ~15 `getattr` reads. |
| req-tap-cares-run-report-3 | Survives A Raise | Implemented | A collector that records two warnings, finishes one scope and then raises leaves a report holding both warnings and the finished scope, with `status = failed` and `conclusion = failed`. | The context is core's, not the instance's. |
| req-tap-cares-run-report-4 | Invalid Report Fails The Run | Implemented | A report that fails the pinned schema closes the run `failed` / `invalid_output` / `invalid_report`; the stored report holds core's `RUN_REPORT_INVALID` diagnostic naming the failing path and none of the offending value. | Explicit over silent. |
| req-tap-cares-run-report-5 | Abandoned Runs Get A Report | Implemented | A run the mop-up abandons has a report with `conclusion = failed`, every visible declared scope `failed` / `run_abandoned`, and the `RUN_ABANDONED_NO_REPORT` diagnostic. | |
| req-tap-cares-run-report-6 | Sanitized At Every Depth, Then Validated | Implemented | Every string in the report, at any depth, including `message_data` and extension `data`, passes key-name redaction and known-value masking before validation, and validation runs on the sanitized document. A mapping key is such a string: a credential used as a key is masked, whether a key is sensitive is judged on the key as written, and keys that come out of masking as the same text all stay, the later ones numbered (` #2`, ` #3`) in the order they came. The scope declaration a run persists when it is made (`declared_scopes`) is sanitized the same way before it is written. A test echoes the run's credential under an innocuous nested key in `message_data` and in an extension's `data`, and reads back the masked form. A second test registers a runtime-minted token with `mask_value`, places it under an innocuous key in `message_data`, and reads back the masked form. A third test uses an extension whose schema constrains that field's pattern, and observes the run closed `failed` / `invalid_report` with none of the component's report stored. A fourth test uses the run's credential as a key in `message_data` and reads back the masked key with its value. A fifth declares a scope whose key is a registered credential and finds it in neither `declared_scopes`, its history nor the report. | |
| req-tap-cares-run-report-9 | No Retirement Without A Complete Conclusion | In Development | For each of: a report invalid only because of one extension; a stated `failed` conclusion; a scope-derived `partial` conclusion. A run with would-be retirement targets closes with those targets live and unretired, and with its upserts committed and visible. A run concluding `complete` retires in the same transaction as its terminal write, and a forced failure of that write leaves no tombstone. | |
| req-tap-cares-run-report-10 | Core-Only Endings | Implemented | A passing `self_test_only` run closes `complete` / `complete` with the `self_test:readiness` scope and `scopes_declared = core`; a non-runnable self-test, an invalid run configuration and an unloadable component class each close `failed`: the first with `not_ready`, the others with `misconfigured`, never `scopes_undeclared`. | |
| req-tap-cares-run-report-11 | Reason Precedence | Implemented | A component that raises before declaring scopes closes `failed` / `error` with `scopes_declared = undeclared`; an abandoned run records `scopes_declared = lost`, distinct from a run that declared `none`. | |
| req-tap-cares-run-report-12 | Late Evidence Amends One Scope | Implemented | A deadline-abandoned `EmissionJob` receives a late `delivered` answer. Its destination scope becomes `complete` with `amended_at` set. `status`, `conclusion`, `conclusion_reason`, the diagnostics including `RUN_ABANDONED_NO_REPORT`, the counts and the extensions are byte-identical to the sealed report. The amendment reads the persisted report under the job-row lock. | |
| req-tap-cares-run-report-7 | Pinned And Versioned | Implemented | `tap_cares/schemas/run_report.schema.json` exists with every field described and `additionalProperties: false` outside `extensions`; every stored report carries `schema_version`. | |
| req-tap-cares-run-report-8 | Plugin Run Nodes Too | Proposed | A run opened with `open_run` closes with a sealed report built through its handle, under the same schema. | |

## Conclusion And Scopes
----
RID: `req-tap-cares-run-conclusion`

Status: `In Development`

**Two fields, two questions.** `status` answers "did the run's own code finish" (`req-tap-cares-run-lifecycle`, unchanged). `conclusion` answers "did the run do what it was asked to do": `complete`, `partial` or `failed`. The set is closed and small on purpose. The Kubernetes API conventions steer new status away from phase-style enums and toward conditions, because each added phase value breaks clients that switch on it (kubernetes#7856; Pod `phase` itself remains). GitHub's Checks API keeps `status` and `conclusion` apart for the same reason. Nuance goes in `conclusion_reason`, a machine code from an open list (core's codes below; a component documents its own in its spec), never in a new conclusion value.

| `status` | Allowed `conclusion` |
| --- | --- |
| `complete` | `complete`, `partial` or `failed` |
| `failed` | `failed` |
| `abandoned` | `failed` |

`conclusion_reason` is required for `partial` and `failed` and empty for `complete`. Core's reason codes: `scope_partial`, `scope_failed`, `scope_unreported`, `scopes_undeclared`, `invalid_report`, `not_ready` (a self-test found the component not runnable), `misconfigured` (core's existing code for a configuration, envelope or class that does not resolve), `error` (the code raised), and the run's `failure_kind` values for a run closed from outside.

**Scopes.** A scope is one unit of work a run declares it will do: an account, a surface, a stream, a destination. Its kind is an open list with TAP conventions (`account`, `surface`, `stream`, `destination`), never a bound vocabulary; its key is the component's identifier for it. Early in the run the component either declares its scopes (`ctx.report.declare_scopes([...])`) or declares that it has none (`ctx.report.declare_no_scopes()`), the same distinction `declare_no_surfaces` keeps between "read nothing" and "said nothing". Each declared scope then ends with one terminal status: `complete`, `partial`, `failed` or `not_attempted`, with a reason code for every status but `complete` and an optional redacted message.

**Silence is failure.** This is the owner's explicit-over-silent rule applied to runs, and the lesson Airbyte learned when syncs reported success with streams missing:

- A run that declared neither scopes nor no scopes concludes `failed` / `scopes_undeclared`, and its `status` is `failed` with `failure_kind = invalid_output`.
- A declared scope with no terminal status at close is recorded `failed` / `scope_unreported` by core.
- A scope reported that was never declared is refused when reported (`ScopeUndeclared` raised into the component), not silently added.

**The conclusion rule.** Core derives the conclusion from the scopes, and the component may state one with `ctx.report.conclude(...)`:

- every scope `complete` (or no scopes declared, explicitly) → `complete`;
- at least one scope `complete` or `partial` and at least one not `complete` → `partial` / `scope_partial`;
- no scope `complete` or `partial` → `failed` / `scope_failed`.

A component's stated conclusion may be **worse** than the derived one (a collector that read every account but found the data unusable may conclude `failed`), never better; a stated conclusion better than the derived one is an invalid report (`req-tap-cares-run-report`, sealing). A run whose code raised is `failed` / `error` whatever its scopes say, and its scopes are kept as recorded.

**Emitters.** An emitter's scopes are its destinations; v0 sends to one (`req-tap-cares-v0-emitter`).

*Its close rule changes.* Today a normal return whose outcome is anything but `delivered` closes the job lifecycle `failed` with `failure_kind` set to the outcome (`req-tap-cares-v0-emitter`, the close rule after "Late evidence"). That contradicts the split above, so it is replaced in the same build change: a normal return closes `status = complete`, and the delivery result goes in the conclusion. A destination that accepted 50 records and rejected 50 closes `status = complete`, `conclusion = partial`, `outcome = partial`. Only an exception, or a core refusal such as `confirm_account`'s `misconfigured`, closes lifecycle `failed`. The emitter spec is amended to match in that change. After this, `status = complete` on an `EmissionJob` means only that the emitter's code finished. It never means "delivered": a reader asking whether data arrived reads `outcome` and `conclusion`.

*Every emitter reader moves in the same change.* Today three code paths treat `EmissionJob.status = complete` as a good run, and each moves with the close rule:
- the previous-run lookup for account identity (`tap_cares/emission.py`, `req-tap-cares-runconfig-credential-5`) adds `conclusion = complete`;
- the lifecycle-batch seal (`tap_cares/emission.py`), which closes the batch on `complete` and fails it otherwise, keys on the conclusion, so a refused delivery still fails its batch;
- the run-configuration status summary's success set (`tap_cares/run_configuration_status.py`) counts `conclusion = complete` as success, and `partial` and `failed` as not.

The build adds a guard test that fails any comparison of an `EmissionJob` or `CollectionJob` `status` to `complete` that does not also read `conclusion`, except in the lifecycle code that writes it.

Its delivery `outcome` stays its own typed field, and the destination scope's status must agree with it: `delivered`, or `not_sent` in a dry run, may be `complete`; `partial` is `partial`; `refused` and `unknown` are `failed` with the outcome as the reason; `not_sent` outside a dry run (the emitter returned without a proceeding attempt) is `failed` / `not_sent` (owner ruling 2026-12-01, Q112b). A disagreeing scope status is an invalid report. An emitter that declared no scopes has no destination scope to check. `delivery_conclusion` keeps its meaning; it sets `outcome`, and `outcome` constrains the scope.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-run-conclusion-1 | Closed Conclusion Set | Implemented | `conclusion` accepts exactly `complete`, `partial`, `failed`, and only the combinations in the table with `status`; `conclusion_reason` is required for `partial` and `failed` and refused for `complete`. | |
| req-tap-cares-run-conclusion-2 | Undeclared Scopes Fail | Implemented | A run that calls neither `declare_scopes` nor `declare_no_scopes` closes `failed` / `invalid_output` with `conclusion = failed` / `scopes_undeclared`, even when its code returned normally. | Explicit over silent. |
| req-tap-cares-run-conclusion-3 | Unreported Scope Fails | Implemented | A run declaring scopes A and B that reports only A `complete` concludes `partial`, with B recorded `failed` / `scope_unreported`. | Airbyte's per-stream terminal status. |
| req-tap-cares-run-conclusion-4 | Undeclared Scope Refused | Implemented | Reporting a terminal status for a scope that was not declared raises `ScopeUndeclared` into the component and records nothing for that scope. | |
| req-tap-cares-run-conclusion-5 | Worse, Never Better | Implemented | A component may conclude worse than the derived conclusion and the stored conclusion is its own; concluding better (`complete` with a `partial` scope) closes the run `failed` / `invalid_report`. | |
| req-tap-cares-run-conclusion-6 | Warnings Alone Do Not Make Partial | Implemented | A run whose scopes are all `complete` concludes `complete` however many warnings it recorded; partiality is stated by a scope, not inferred from a diagnostic. | Today's "SUCCESSFUL with warnings" becomes either `complete` or a stated `partial`, never a guess. |
| req-tap-cares-run-conclusion-8 | Emitter Normal Return Is Lifecycle Complete | Implemented | An emitter returns normally with outcome `partial` (50 accepted, 50 rejected), and the job closes `status = complete`, `conclusion = partial`, `outcome = partial`, with `failure_kind` empty. An emitter that raises closes `failed`. | Replaces the v0 close rule. |
| req-tap-cares-run-conclusion-9 | No Reader Takes Complete As Delivered | Implemented | For an emitter that returns normally with outcome `refused`: the job's lifecycle batch is failed, not closed; the configuration status summary does not count the run as a success; and the account-identity previous-run lookup skips it. A guard test fails any `status == complete` reader of a job that does not also read `conclusion`. | |
| req-tap-cares-run-conclusion-7 | Emitter Scope Agrees With Outcome | Implemented | An emitter whose delivery `outcome` is `refused` and whose destination scope is reported `complete` closes `failed` / `invalid_report`. | |

## Counts And Diagnostics
----
RID: `req-tap-cares-run-diagnostics`

Status: `In Development`

**Diagnostics are the unified message object.** A diagnostic is the message object of `req-tap-logging-message-object` (`site`, `message_code`, `message`, `message_data`), unchanged from the `CollectionJob.results` entries of `req-tap-cares-collector-job-model-11`, kept in the same three level buckets (`info`, `warn`, `error`). Codes are what consumers key on, as Kubernetes requires a `reason` and SARIF a notification descriptor id; `message` is for people.

**Counts are authoritative; the list is a sample.** Core keeps `counts.diagnostics`: for each level, the number of diagnostics recorded per `message_code`, and the total. Counts are exact whatever happens to the list. The list itself is capped: once a level holds the cap's number of entries, further entries of that level are counted and not stored, and the level carries a truncation marker `{"truncated": true, "dropped": <n>}`. Every system in the prior art caps it (GitHub accepts 50 annotations per Checks call; Step Functions fails a run at 25,000 history events), because an unbounded array on a row is the commonest way this shape fails. The first entries are kept, not the last, so the earliest occurrence of each problem survives; a component that wants one example per code says so by recording one.

**The whole report is bounded too.** The diagnostics cap bounds only the diagnostics list. Extension `data`, scope messages and component counts are open content. So core also bounds the whole report: its serialized size, checked before the sanitizer walks it and again before the write. A report over the bound is an invalid report, and core's fallback report stores none of the component's content. A registered extension schema may set tighter limits of its own, but the core bound does not depend on any plugin's schema.

**The cap is not chosen here.** Its value is set from measured runs of the existing collectors and emitters (the largest `results` arrays recorded by qualys and aws_core runs on the session stacks), brought to the owner with the failure it causes when exceeded, and written into this requirement before the build lands (the owner's no-arbitrary-limits rule). The whole-report bound is set the same way, from the largest reports the cut-over plugins produce on the session stacks. Until then `req-tap-cares-run-diagnostics-3` stays Proposed and the build ships neither number.

**Component counts.** A component's own tallies (findings written, pages fetched, records skipped) go in `counts.component`, a mapping of label to non-negative integer the component names, as `record_outcome(counts=...)` already does for emitters. Core stores them and decides nothing from them. A count a reader filters on belongs in a typed field on the plugin's own run node instead (`RUN_COUNTS`, `req-tap-cares-run-node`), so it can be indexed.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-run-diagnostics-1 | Message Object, Three Buckets | Implemented | Every stored diagnostic has exactly `site`, `message_code`, `message`, `message_data`, in the `info`, `warn` or `error` bucket, validated when recorded; a malformed entry raises into the component. | Same shape as `CollectionJob.results` today. |
| req-tap-cares-run-diagnostics-2 | Counts Exact Past The Cap | Implemented | A run that records more warnings than the cap stores exactly the cap's number of warnings, the first ones recorded, a marker with `dropped` equal to the rest, and `counts.diagnostics.warn` equal to every warning recorded, per code. | |
| req-tap-cares-run-diagnostics-3 | Cap Set From Measurement | Proposed | The cap's value is written here with the measurement behind it and the owner's approval before the build that enforces it merges. | No-arbitrary-limits rule. |
| req-tap-cares-run-diagnostics-5 | Whole Report Bounded | Proposed | A report whose serialized size exceeds the core bound is refused before sanitizing and validating. The run closes `failed` / `invalid_report`, and the stored fallback holds none of the component's content. The bound's value, like the cap's, is written here with its measurement and the owner's approval before the build merges. | No-arbitrary-limits rule. |
| req-tap-cares-run-diagnostics-4 | Component Counts Opaque | Implemented | `counts.component` stores the component's labelled non-negative integers as given; no core code path reads a label from it. | |

## Plugin Report Extensions
----
RID: `req-tap-cares-run-extensions`

Status: `In Development`

A plugin that has more to say about a run than the core report holds adds an extension block, not fields of its own. A block lives under `report.extensions` at a key `<plugin_slug>.<name>` (`qualys.scan`, `aws_core.org_walk`); the slug part must be the plugin that owns the component, so one plugin never writes into another's namespace. Each block carries its own `schema_version` and a `data` object.

The plugin registers each block's pinned JSON Schema at `ready()` (`register_report_extension("qualys.scan", schema_path, versions=("1",))`), from a file in its own package. Core validates each block against the registered schema for its version when it seals the report; an unregistered key, a version the plugin did not register, or a block that fails its schema makes the report invalid (`req-tap-cares-run-report`, sealing). Core never interprets anything inside `data` or uses it for any decision; the only core code that walks it is generic sanitizing, validation and the size bound (`req-tap-cares-run-report`, sealing). This follows OpenLineage's facets: a namespaced key, a schema per facet, open content.

**What this replaces.** A plugin run node keeps its domain data, the things a reader filters or joins on (`QualysScanRun`'s scan reference and its typed `RUN_COUNTS`). Run status JSON a plugin invented for itself (counters, warning lists, phase strings) moves into an extension block, or into the core report where core already has the concept (a warning is a diagnostic, an incomplete account is a scope). Each plugin's own spec names its blocks.

Core holds no list of extensions and records nothing about them in core code: each is registered by its plugin at `ready()` and stored on that plugin's own run (owner rulings: core records nothing about plugins, Q96; nothing is written from plugins into core).

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-run-extensions-1 | Namespaced By Owner | Implemented | A component of plugin `p` adding a block under any key not beginning `p.` makes the report invalid. | |
| req-tap-cares-run-extensions-2 | Registered Schema Per Version | Implemented | A block whose key or `schema_version` was not registered by its plugin, or whose `data` fails the registered schema, makes the report invalid; a valid block is stored as given. | |
| req-tap-cares-run-extensions-3 | Core Interprets No Extension | Implemented | No core code path interprets a value inside `report.extensions[*].data` or uses one for any run decision. The only core code that touches it is generic: the sanitizer, which masks every string without regard to meaning (`req-tap-cares-run-report-6`), the schema validation, and the size bound. | |
| req-tap-cares-run-extensions-4 | No Invented Status Fields | Proposed | `tap-best-practices` and `build-collector` direct a plugin to an extension block or the core report for run status, and the conformance audit flags a run node field holding warnings, counters-as-JSON or a phase string. | |

## What The Report Points To
----
RID: `req-tap-cares-run-report-pointers`

Status: `In Development`

The report copies no fact that already has a home. It points:

| Fact | Its home, unchanged | What the report holds |
| --- | --- | --- |
| The completeness statement per surface | The run's lifecycle `Batch`, `metadata["completeness"]` (`req-grid-reconcile-evidence`) | `pointers.lifecycle_batch_id`, and `pointers.completeness` = `recorded`, `not_recorded` (with the refusal's error code) or `no_surfaces` |
| The reconcile candidate record | The lifecycle `Batch`, `metadata["candidates"]` (`req-grid-reconcile-candidates`) | `pointers.candidates` = `recorded` or `not_recorded` (with the code) |
| The batches the run produced | `PRODUCED_BATCH` edges with `disposition` (`req-grid-edge-produced-batch`) | Nothing; the edges are read |
| Who started the run and which code ran | The owner job (`req-tap-cares-run-node-3`) | Nothing |
| An emitter's attempts | `EmissionJob.sends` (`req-tap-cares-v0-emitter`) | Nothing beyond the destination scope |

`COMPLETENESS_NOT_RECORDED` and `CANDIDATES_NOT_RECORDED`, which today are entries in `CollectionJob.results`, become these pointer values; the grid's reader keeps reading the batch, so there is one copy of each statement and nothing to drift.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-run-report-pointers-1 | Completeness Not Copied | Implemented | No report field holds any of the six completeness attributes; `pointers.completeness` is `recorded` exactly when `completeness_of(lifecycle batch)` returns a statement. | |
| req-tap-cares-run-report-pointers-2 | Refusal Visible | Implemented | A run whose completeness statement is refused closes with `pointers.completeness = not_recorded` and the refusal's error code, and the refusal still never fails the run. | Keeps the best-effort rule of `req-grid-reconcile-evidence`. |

## Progress In Flight

RID: `req-tap-cares-run-progress`

Status: `In Development`

A run reports through its context while it runs (`req-tap-cares-run-report-2`): it declares its scopes, gives each one a terminal status, and sets counts. The report is written once, at the seal. Until then a page sees `running` and the declared scopes (`req-tap-cares-run-report-5`), and nothing else. This requirement publishes the rest of the run's progress as it happens, so a page can say how far a running run has got. Promoted from `req-tap-cares-run-backlog` by owner rulings 2026-12-02 (cares-config Q54, tap#1504).

What is published. `RunReport` takes an `on_progress` hook beside `on_declare`. On every `declare_scopes`, `declare_no_scopes`, `scope_done` and `count` call it hands the hook one snapshot of the report as it stands:

| Field | Meaning |
| --- | --- |
| `declared` | The number of declared scopes; `0` for a run that declared none; `null` before any declaration |
| `done` | Terminal scopes so far, by status (`complete`, `partial`, `failed`, `not_attempted`) |
| `counts` | The component's own counts so far (`req-tap-cares-run-diagnostics-4`) |
| `updated_at` | When the snapshot was taken (UTC) |

The snapshot is sanitized as the report is at the seal (`req-tap-cares-run-report-6`), with the same extra values: an emission's progress is masked with its envelope data, as its seal is. Diagnostics are not published: the sealed report carries them.

Where it goes. Core wires the hook for every collector run and every emission to `tap_cares.run_progress`, which stores the snapshot in TAP's default cache (Django's DatabaseCache, table `tap_cache`), keyed by run id (Q54b: no migration). It publishes on every call, with no batching interval (Q54c); any rate is chosen only after measuring the largest real run, and is an owner decision.

What it is not.

- **Never the record.** Progress is never the report's source and is never written to the run row: heartbeat-style writes would contend with the close's conditional write (Kubernetes moved node heartbeats off `NodeStatus` updates to separate `Lease` objects for exactly this load, KEP-589). A reader that wants to know how a run went reads the sealed report.
- **Never a failure.** A hook or cache error is logged and swallowed. It never reaches the component and never changes the run's status, conclusion or report.
- **No expiry of its own.** The entry is stored without a timeout and cleared when the run closes, by the run or by the mop-up. A reader shows progress only while the run's row is `running`, so an entry that outlives its run is never shown; the cache's own cull removes it.

Plugins change nothing: every collector and emitter already calls `scope_done` and `count` as it works. Progress finer than a scope (for example "page 40 of an unknown number") would need a new report call that plugins adopt, and is out of scope.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-run-progress-1 | Published As It Happens | Implemented | Each `declare_scopes`, `declare_no_scopes`, `scope_done` and `count` call hands `on_progress` a snapshot with `declared`, `done` by status, `counts` and `updated_at`, sanitized with the same extra values the seal masks (an emitter's envelope data). Building a snapshot does not rescan reported scopes. | |
| req-tap-cares-run-progress-2 | Wired For Every Run | Implemented | Collector runs and emissions pass `run_progress.publisher(<run id>)` as the hook, so the snapshot lands in the default cache under the run id. | |
| req-tap-cares-run-progress-3 | Never Fails A Run | Implemented | A hook that raises, or a cache that refuses a write, read or delete, is logged and never reaches the component or the run's outcome. | |
| req-tap-cares-run-progress-4 | Never Contradicts The Report | Implemented | For a run that closes itself with a valid report, including one whose code raised mid-way, every scope the last snapshot built counted as done carries that same status in the sealed report, and that snapshot's `counts` equal the report's component counts. Scopes the run never reported are not in it; the seal gives them `failed`/`scope_unreported`. The stored snapshot can be older than the last one built, because a write may fail (-3). Two endings replace the component's report and so carry none of its progress: a report that fails validation is replaced by core's fallback, holding only what core produced (`invalid_report`, `req-tap-cares-run-report-4`), and a run the mop-up abandons gets the mop-up's report (`scopes_declared: lost`, `req-tap-cares-run-report-5`). The report never reads progress. | Qualified after the tap#1541 review, rounds 2 and 3. |
| req-tap-cares-run-progress-5 | Cleared At The Close | Implemented | The entry is deleted, best-effort, when the run's conditional close writes, whether by the run or by the mop-up, and is stored with no timeout of its own. Deletion can fail and a worker can publish after a mop-up, so what keeps a stale snapshot off a page is the reader's check that the run is `running` (-6), not the delete. | |
| req-tap-cares-run-progress-6 | Shown Only While Running | Planned | A reader shows progress only for a run whose row is `running`, and falls back to `running` alone when there is no entry. | The Administrivia run pages; a plugin change. |

## Deferred Run Work
----
RID: `req-tap-cares-run-backlog`

Status: `Backlog`

- **A cooperative stop signal** is no longer deferred: it is specified in `spec-tap-cares-run-cancel.md` (`req-tap-cares-cancel-shutdown`).
- **Identity locks across a stamped document.** Hold the identity locks (`req-grid-entity-identity-lock`) of every entity-id-addressed `RunMinted` target from the stamp check through the last batch's commit. That would make `req-tap-cares-run-id-13`'s whole-document refusal hold under a concurrent writer too. Until then, a concurrent conflict refuses only the batch that meets it (owner ruling 2026-12-18, Q262).
- **Retention** of `failed` and `abandoned` runs and their partial results. Until it is decided, every row is kept.
- **A compatibility declaration for clean-up across code versions**, and any authorization for a newer build to clean up after an older one. Until then a code change refuses the clean-up (`req-tap-cares-run-abort-cleanup`). Temporal worker versioning is the reference for the larger problem.

`CollectionJob` adopting the convention moved out of this list into its own requirement (`req-tap-cares-run-collection-job`) by owner ruling 2026-11-30 (Q101b).

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-run-backlog-1 | Deferred Work Named | Backlog | Each item lands as its own requirement when a consumer needs it. | |

## Prior Art

Surveyed from public documentation; no code copied.

- **Prefect** separates `Failed` (the code raised) from `Crashed` (the infrastructure died under it). That split is `failed` versus `abandoned` here, and why `closed_by` records who wrote the ending.
- **OpenLineage** run events end in exactly one terminal event (`COMPLETE`, `FAIL`, `ABORT`), and a run with no terminal event is incomplete, not successful. That is why a run left `running` is mopped up rather than read as done.
- **Airflow** detects "zombie" task instances from missed heartbeats and fails them from the scheduler side, not from the dead worker (zombie detection; apache/airflow PR #6284). The mop-up rides our scheduler tick the same way, and reuses steady_queue's heartbeat rather than adding one.
- **Hadoop's output committer** calls `abortJob` to clean up after a job that will not commit. That is the `on_abort` hook: a plugin-supplied clean-up called by the framework after the fact.
- **Apache Iceberg** warns that removing orphan files can delete the files of a write still in progress if the age threshold is too short. That is why the clean-up must be safe when the run was actually alive.
- **Temporal** keeps the workflow record authoritative and has a separate party time out an activity whose worker stopped heartbeating; retries are new attempts with their own records. Here a retry is a new run, never a resumed one.

For the run report (`req-tap-cares-run-report` through `req-tap-cares-run-report-pointers`, owner ruling 2026-11-30, Q101a–f):

- **Kubernetes** keeps status as a document on the object, with `conditions` carrying a required machine `reason` and a human `message`. Its API conventions discourage new phase-style enums in favour of conditions because each added value breaks clients (kubernetes#7856; Pod `phase` remains), and it moved node heartbeats to `Lease` objects to cut status write load (KEP-589; `lastHeartbeatTime` remains). That is why `conclusion` is a small closed set with an open reason code, and why no progress is written to the row.
- **GitHub Checks** splits `status` (queued, in progress, completed) from `conclusion`, and caps annotations per request. That is the `status` / `conclusion` split and the capped diagnostics list.
- **SARIF** records a run's `invocations` with `toolExecutionNotifications` keyed by descriptor ids, and says a run that did not succeed must not be taken as complete. Codes on diagnostics come from here.
- **Airbyte** requires every stream to send a terminal status and treats a stream that sent none as failed, after users kept seeing successful syncs with streams missing; its trace messages carry a `failure_type`. That is the per-scope terminal status and "silence is failure". Its move away from the opaque `LEGACY` state, inherited from Singer's free-form state blob, is why the report has a pinned schema rather than open JSON.
- **OpenLineage facets** are namespaced, each with its own immutable schema URL, open content and a `_producer`. Extension blocks follow them, minus the producer, which a TAP report reaches through its run node.
- **Temporal and AWS Step Functions** keep an append-only event history instead of a document, and pay for it with hard caps (Step Functions fails an execution at 25,000 events) and with every reader replaying events. That is why the report is a document written once at close, not an event stream.

### Prior Art: Platform-Owned Fields

For the run stamp (`req-tap-cares-run-id`) and the reserved prefix (`req-grid-node-reserved-prefix`), owner rulings 2026-12-18, Q231a and Q238. Read from each project's own documentation on 2026-12-18; no code copied. The question asked of each: what does the platform put into the user's namespace, how does it mark it, and what happens when a user's own name collides with it.

| System | What it reserves | On a clash | Marker |
| --- | --- | --- | --- |
| Airbyte destinations | Metadata columns `_airbyte_raw_id`, `_airbyte_extracted_at`, `_airbyte_loaded_at`, `_airbyte_generation_id`, `_airbyte_meta` on every destination table ([metadata fields](https://docs.airbyte.com/platform/understanding-airbyte/airbyte-metadata-fields)) | Not documented | Leading `_` plus the platform's name |
| Fivetran | System columns `_fivetran_synced`, `_fivetran_deleted`, `_fivetran_id`, `_fivetran_index`, and history-mode `_fivetran_active`, `_fivetran_start`, `_fivetran_end` ([system columns](https://fivetran.com/docs/core-concepts/system-columns-and-tables)) | Not documented | Leading `_` plus the platform's name |
| Stitch (Singer) | `_sdc_*` columns: `_sdc_extracted_at`, `_sdc_batched_at`, `_sdc_sequence`, `_sdc_table_version` and others, one generated key spelled `__sdc_primary_key` ([system tables and columns](https://www.stitchdata.com/docs/replication/loading/system-tables-columns)) | Not documented; the page warns only that "removing or blocking access to system columns will cause replication issues" | Leading `_` plus a short platform code |
| dbt snapshots | `dbt_valid_from`, `dbt_valid_to`, `dbt_scd_id`, `dbt_updated_at`, `dbt_is_deleted` ([snapshots](https://docs.getdbt.com/docs/build/snapshots)) | Not documented; since dbt 1.9 every name can be changed with `snapshot_meta_column_names` ([config](https://docs.getdbt.com/reference/resource-configs/snapshot_meta_column_names)) | Platform-name prefix, no leading `_` |
| django-simple-history | `history_id`, `history_date`, `history_type`, `history_user`, `instance`, `next_record`, `prev_record`, `revert_url` and others on every historical model ([common issues](https://django-simple-history.readthedocs.io/en/latest/common_issues.html)) | **Silently dropped**: a clashing field "will not be on the historical model" | Mostly a `history_` prefix; several bare names |
| Django models | `pk` (`fields.E003`); no `__` in a name (`fields.E002`), no trailing `_` (`fields.E001`), not `check` ([system checks](https://docs.djangoproject.com/en/5.2/ref/checks/), [field name restrictions](https://docs.djangoproject.com/en/5.2/topics/db/models/)) | **Refused** by a system check, or `FieldError` when a field hides one inherited from a concrete parent. A field inherited from an *abstract* parent may be overridden or removed | None; a fixed list |
| Rails Active Record | `id`, `created_at`, `updated_at`, `lock_version`, `type` and others are "reserved by Active Record"; `type` drives single-table inheritance ([basics](https://guides.rubyonrails.org/active_record_basics.html)) | Guidance for columns; `DangerousAttributeError` is **raised** for an attribute whose name Active Record already defines as a method ([API](https://api.rubyonrails.org/classes/ActiveRecord/DangerousAttributeError.html)) | None; a fixed list |
| Kubernetes labels and annotations | The `kubernetes.io/` and `k8s.io/` key prefixes, "reserved for Kubernetes core components"; an unprefixed key is "presumed to be private to the user", and automation that labels user objects "must specify a prefix" ([labels](https://kubernetes.io/docs/concepts/overview/working-with-objects/labels/)) | Convention in general; the `NodeRestriction` admission plugin **refuses** a kubelet's writes to `node-restriction.kubernetes.io/` and `node-role.kubernetes.io/` labels and generally disallows its others under the reserved prefixes ([admission controllers](https://kubernetes.io/docs/reference/access-authn-authz/admission-controllers/)) | Owner's DNS name and `/` |
| OpenTelemetry semantic conventions | Attribute names starting `otel.` are "reserved to be defined by OpenTelemetry specification"; custom names should carry a reverse-domain or application prefix and avoid existing convention namespaces ([naming](https://opentelemetry.io/docs/specs/semconv/general/naming/)) | `MUST` for the reservation; registry ownership is enforced only inside the conventions repository; user guidance is advisory | Owner's name and `.` |
| Pydantic | Field names in `protected_namespaces`, which collide with the model's own methods. The default was `('model_',)` and was narrowed in v2.10 to `('model_validate', 'model_dump')` "to allow for fields like `model_id`, `model_name` to be used" ([config](https://pydantic.dev/docs/validation/latest/api/pydantic/config/)) | Warned at class definition | A prefix that was a generic noun, then narrowed to the method names |

The survey supports a design choice; it does not show a universal rule. What we take from it:

- **Several of these systems mark added fields with their own name, and several do not.** The ELT loaders and dbt prefix with the platform's name; Kubernetes and OpenTelemetry use the owner's domain or name. Django (`pk`), Rails (`id`, `type`) and simple-history (`instance`, `next_record`) reserve bare names. The bare names are where users get hurt. TAP already guards one of them (`req-grid-history-fields`), added after a field named `instance` was lost from history. A prefix naming the platform is one well-trodden shape, and it is the one TAP chooses: `tap_`.
- **Reserve the platform's name, not a generic noun.** Pydantic reserved `model_`, a word users reach for (`model_id`, `model_name`), and had to narrow it. `tap_` names TAP itself, so no plugin's domain vocabulary needs it. This is also why core does not reserve `run_id`: a plugin's vendor `run_id` is ordinary domain language.
- **None of the ELT loaders we read, nor dbt, documents what happens on a clash.** The ones that do define it either refuse (Django's checks, Rails, Kubernetes' admission plugin) or drop silently (simple-history). TAP refuses, at boot, by the rule "explicit over silent": a plugin field that collides with a core field is a defect to fix, not data to lose.
- **Reserve a prefix, not a list.** Lists drift (simple-history's grew; Rails' is in prose). Kubernetes and OpenTelemetry reserve a namespace, so the platform can add a field later without breaking anyone who followed the rule. `req-grid-node-reserved-prefix` reserves `tap_` so that the next core-supplied field needs no fleet audit.
- **Membership in a mixin, not a name, says what a field means.** dbt lets every meta column be renamed, which only works because dbt knows its columns by configuration, not by spelling. TAP knows a run-minted type by its `RunMinted` inheritance and reads `tap_run_id` because the mixin put it there.

**Leading `_` or `tap_`.** The warehouse loaders use a leading underscore because their columns share a SQL table with arbitrary source columns, where `_` sorts system columns together and rarely collides with a source name. TAP's fields are Python attributes on Django models first, and there the leading underscore costs more than it buys:

- Django forbids `__` (`fields.E002`) and a trailing `_` (`fields.E001`), but allows a leading `_`, so `_tap_run_id` and `_run_id` are possible names. `tap__run_id` is not.
- In Python a leading `_` means private. Ruff's `SLF001` (`private-member-access`, [rule](https://docs.astral.sh/ruff/rules/private-member-access/)) flags `node._tap_run_id` from outside the class as "a misuse of the class", yet the stamp is a public, queried key that plugins, Gryphon queries and agents read.
- Django already uses the leading-underscore space for its own instance machinery (`_state`, `_meta`, `_is_pk_set()`, [model instances](https://docs.djangoproject.com/en/5.2/ref/models/instances/)), so a TAP field there would share a namespace with the framework rather than own one.
- `tap_` matches the names TAP already owns: its `tap_*` apps and the `tap.` dimension namespace (the grid-owned `tap.time` dimension, add-model skill).

So the stamp is `tap_run_id`, and the prefix TAP reserves is `tap_`.
