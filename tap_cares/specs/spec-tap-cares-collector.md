# tap-cares Collector Specification

## Philosophy

Collectors are tap-cares capabilities that gather data from a source and prepare it for TAP-owned processing. The collector system rests on three foundations:

- an on-grid `Collector` node that represents the capability TAP can inspect, schedule, and manage — declared as a dual-existence capability per `tap_grid/specs/spec-grid-dual-existence.md`
- a `collector_registry` that maps the collector node's stable registry key to trusted Python code registered at startup
- a public entry point `run_collection(collector)` that owns the entire execution path: CollectionJob creation, HAS_COLLECTION_JOB linking, task enqueueing, and lifecycle bookkeeping

`run_collection` is the only legal way to start a collection. The scheduler subsystem — now implemented, specified in `tap_cares/specs/spec-tap-cares-scheduler.md` — is the steady-state caller: it decides *when* a collection runs and invokes `run_collection`. The scheduler does not reach behind `run_collection` to create CollectionJobs, manipulate Django Tasks, or coordinate Collector identity. This is the **scheduler boundary**: scheduling is trigger; collection is everything from trigger onward. The scheduler's internals stay in its own spec.

The Administrivia HTMX handler is a permitted direct caller of `run_collection` for human-triggered manual runs, alongside the scheduler's automated invocations. `run_collection`'s contract is identical for both callers.

Status messages and richer event records remain backlog (`req-tap-cares-collector-job-logs`). This spec slice defines the collector model-to-module mapping, the dual-existence registration mechanism, the public `run_collection` entry point, collector self-tests/readiness, the Django Task execution boundary, the approved GRIFT import path for collection results, and the on-grid `CollectionJob` execution record.

## Goals

|    |              |                                                                 |
| :---: | ---       | ---                                                             |
| 1. | On-Grid      | Represent collector capabilities as TAP-managed grid nodes       |
| 2. | Registered   | Resolve executable collector code through a scoped registry      |
| 3. | Deterministic | Require fully qualified registry keys for persisted collectors  |
| 4. | Safe Shape   | Prevent grid data from becoming an arbitrary code loading path   |
| 5. | Conventional | Follow standard TAP `BaseModel` conventions and model-building skill guidance |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-cares-collector-model | [Collector Model](#collector-model) | Refactoring | On-grid dual-existence capability node; INTERNAL_ONLY |
| req-tap-cares-collector-registry | [Collector Registry](#collector-registry) | Implemented | Scoped registry mapping collector keys to registered runner code |
| req-tap-cares-collector-registration | [Collector Registration](#collector-registration) | Proposed | `register_collector(...)` registers the runner read-only at `ready()`; `reconcile_collector_nodes()` materializes the on-grid Collector node under a bound actor |
| req-tap-cares-collector-concurrency | [Collector Concurrency Policy](#collector-concurrency-policy) | Deprecated | Superseded by `req-tap-cares-runconfig-concurrency`: declared overlap, a tighten-only per-configuration cap |
| req-tap-cares-collector-module-class | [Collector Module Class](#collector-module-class) | Implemented | Registered collector classes instantiated by tap-cares; `run(self, ctx)` reports through the core-owned `CollectionContext` (`req-tap-cares-run-report`) |
| req-tap-cares-collector-packaging | [Collector Packaging](#collector-packaging) | Refactoring | Each collector is a self-contained `collectors/<name>_collector/` package |
| req-tap-cares-collector-config | [CollectorConfig](#collectorconfig) | Implemented | JSON-safe collector configuration object |
| req-tap-cares-collector-self-test | [Collector Self-Test And Readiness](#collector-self-test-and-readiness) | Approved for Development | Synchronous readiness diagnostic run as collection phase 1; result stored on `CollectionJob.self_test`; `full` vs `self_test_only` run modes; failed self-test = standard failure mode |
| req-tap-cares-collector-run-collection | [Run Collection Entry Point](#run-collection-entry-point) | Proposed | Public callable `run_collection(collector)` owns CollectionJob creation, HAS_COLLECTION_JOB linking, and task enqueueing |
| req-tap-cares-collector-task-execution | [Collector Task Execution](#collector-task-execution) | Refactoring | Django Tasks worker-process execution boundary; tasks fire only via `run_collection` |
| req-tap-cares-collector-read-boundary | [Collector Read Boundary](#collector-read-boundary) | Refactoring | Collector modules read through approved search/read surfaces and only submit result mutations through GRIFT import |
| req-tap-cares-collector-grift-import | [Collector GRIFT Import Surface](#collector-grift-import-surface) | Refactoring | Collector result grid mutations route through the GRIFT importer; batch tracking accumulates on the collector instance |
| req-tap-cares-collector-parallel | [Parallel Work In A Run](#parallel-work-in-a-run) | Approved for Development | Fetch on the component's own threads, never touching the grid; import through `ctx.submit_grift_batches`, one phase of independent documents on core-owned worker processes, one outcome per document in input order; `import_workers` declared, admission counts it |
| req-tap-cares-collector-job-model | [CollectionJob Model](#collectionjob-model) | Refactoring | INTERNAL_ONLY execution record carrying `RunMixin` (`req-tap-cares-run-collection-job`) and its sealed run report (`req-tap-cares-run-report`); `self_test` kept typed; produced batches via `PRODUCED_BATCH` edges; `summary` and `results` moved into the report |
| req-tap-cares-collector-job-sole-writer | [CollectionJob Sole-Writer Invariant](#collectionjob-sole-writer-invariant) | Proposed | Only `run_collection`, the task body and the run mop-up's abandon write to CollectionJob; helpers accumulate in-memory |
| req-tap-cares-collector-job-reaper | [CollectionJob Stale-Run Reaper](#collectionjob-stale-run-reaper) | Implemented | The derive steps that say a running job's task is dead, so a dead worker cannot block a schedule forever. Since `req-tap-cares-run-collection-job-3` the run mop-up (`req-tap-cares-run-mopup`) is the one sweep that closes the job `abandoned`; the reaper writes nothing of its own |
| req-tap-cares-collector-job-edge | [Collector HAS_COLLECTION_JOB Edge](#collector-has_job-edge) | Implemented | Graph relationship from Collector root node to its CollectionJob nodes |
| req-tap-cares-collector-job-lifecycle | [CollectionJob Lifecycle Status](#collectionjob-lifecycle-status) | Implemented | Job status is the run convention's four states, `running`, `complete`, `failed`, `abandoned` (`req-tap-cares-run-collection-job`); the Django Tasks states are gone |
| req-tap-cares-collector-version | [Collector Version On The Run](#collector-version-on-the-run) | Proposed | Each run records the installed build and the collector's own `COLLECTOR_VERSION`, a source hash and optional source versions; each batch it imports, and its lifecycle batch, carries a copy in `metadata.collector` |
| req-tap-cares-collector-failure-mode | [Collector Failure Mode](#collector-failure-mode) | Proposed | Framework convention for how a collector signals failure; KSI and other collectors follow this protocol rather than re-specifying it; the run report adds a stated conclusion and per-scope status beside the raise (`req-tap-cares-run-conclusion`) |
| req-tap-cares-collector-job-logs | [Collection Job Status Messages And Logs](#collection-job-status-messages-and-logs) | Backlog | Deferred richer in-process status/log/event stream; the open question is answered: the run report is the record, and progress in flight is advisory (`req-tap-cares-run-progress`) |
| req-tap-cares-collector-strict-isolation | [Strict Collector Isolation](#strict-collector-isolation) | Backlog | Future stronger isolation for untrusted or high-risk collector execution |
| req-tap-cares-collector-runtime-helpers | [Shared Collector Runtime Helpers](#shared-collector-runtime-helpers) | Backlog | Standard helper modules (git, http, archive, …) collectors can compose from |

## Collector Model
----
RID: `req-tap-cares-collector-model`

Status: `Refactoring`

`Collector` is the grid-side representation of a tap-cares collector capability and is the canonical first consumer of the dual-existence pattern (see `tap_grid/specs/spec-grid-dual-existence.md`).

`Collector` must be implemented as a standard TAP-managed `BaseModel` node using the model-building skill at `tap_grid/skills/add-model/SKILL.md`. The model should follow ordinary TAP model conventions rather than re-specifying boilerplate in this requirement. Those conventions include entity-spine backing, `ENTITY_TYPE`, display metadata, `FIELD_CRUD_SCHEMA`, `FIELD_VALIDATION_SCHEMA`, `CREATE_REQUIRED`, `get_name()`, history behavior, and tests for creation, validation, display projection, and dimensions.

`Collector` declares `INTERNAL_ONLY: ClassVar[bool] = True` per `req-grid-entity-internal`. The generic service-layer CRUD verbs and the GRIFT importer cannot create, patch, replace, or delete `Collector` rows. The sole legal creation path is `reconcile_collector_nodes()` (see [Collector Registration](#collector-registration)), which writes through `write_batch(..., _internal_only_bypass=True)` from `tap_grid.services` (the trusted-internal escape hatch over the same pipeline `_create_node_internal` wraps; see `req-grid-service-write-internal-create` in `spec-grid-service-write.md`) to materialize the node while preserving the full write pipeline. `register_collector(...)` itself writes no grid node.

The collector node must not store arbitrary filesystem paths, dynamic import paths, or executable code. It stores a fully qualified registry key. The registry is the controlled intermediary between grid data and executable code.

Collector-specific model requirements:

- `Collector` has a human-readable `name`.
- `Collector` has a plain-text `description`.
- `Collector` has a top-level `collector_registry` field.
- `collector_registry` stores the fully qualified registry key used to resolve the collector's registered runner.
- Persisted `collector_registry` values must use `scope:key` format.
- Persisted collector nodes must not use short keys.
- Persisted `collector_registry` values are unique per grid in v0; two Collector nodes may not share the same registry key. Per-run settings do not need a second node: a configurable collector has any number of `RunConfiguration` nodes, a not-configurable one exactly the one its plugin seeds (`spec-tap-cares-run-configuration.md`).
- The on-grid `entity_id` for a Collector is derived today: `entity_id = uuid5(NAMESPACE_COLLECTOR, collector_registry)`, `NAMESPACE_COLLECTOR` a module-level constant in `tap_cares/registry.py`. **This is the recorded, temporary exception to `req-grid-entity-natural-key-1`** (entity ids are assigned, never derived — superseding this clause 2026-09-17). It survives because five plugin schedule bundles (git_serious, zizmor, fedramp_20x_ksi, samsite ×2) hardcode the derived id as a `SCHEDULED_TARGET` target and zizmor re-derives it at runtime; it retires in phase 3 of the identity plan together with those bundles. **Run configurations retire the bundle reason** (owner ruling 2026-11-25, `spec-tap-cares-run-configuration.md`): `Collector` declares `NATURAL_KEY = (collector_registry,)` in place of `KEYLESS`, a schedule bundle targets a configuration by its own author-minted uuid, and a seed names its collector through GRIFT's natural-key endpoint (`to_key`, `req-grid-import-grift-edge-endpoints`), so no bundle hardcodes a derived id. The declaration change is a migration (`req-grid-entity-natural-key-8`) of core's tables only. Two uses of the derived id remain, read 2026-11-25 and not changed by that ruling: `reconcile_collector_nodes()` still mints each node's id as `uuid5(NAMESPACE_COLLECTOR, collector_registry)` and finds existing nodes by it (`tap_cares/registry.py`), and the zizmor collector re-derives github_core's collector id at runtime to find its jobs (zizmor-tap `collectors/zizmor_collector/collector.py`, `_upstream_job_ids`). Until those move to the natural key, the derivation itself stays.
- v0 ships only `name`, `description`, and `collector_registry`. Run settings live on `RunConfiguration` nodes that `CONFIGURES` the collector (`req-tap-cares-runconfig-model`), never on the `Collector` node.
- The v0 default dimension is `{"tap.cares": "collector"}` (the key was `tap_cares` until unified-systems-com/tap#1659).
- Instance-derived collector dimensions are deferred until TAP's dimension conventions are revisited.

The scheduler will use `Collector` nodes to determine which collector capability to execute. The scheduler relationship and execution behavior are out of scope for this requirement; see [Run Collection Entry Point](#run-collection-entry-point) for the public callable the scheduler invokes.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-model-1 | Standard BaseModel | Implemented | `Collector` is specified as a normal TAP-managed `BaseModel` node implemented through the model-building skill conventions. | |
| req-tap-cares-collector-model-2 | Registry Field | Implemented | `Collector` has a top-level `collector_registry` field that stores the registered collector runner key. | |
| req-tap-cares-collector-model-3 | Fully Qualified Key | Implemented | `collector_registry` values persisted on Collector nodes must use `scope:key` format. | |
| req-tap-cares-collector-model-4 | No Short Keys | Implemented | Persisted Collector nodes reject short, unscoped registry keys. | |
| req-tap-cares-collector-model-5 | Default Dimension | Implemented | New Collector nodes use the v0 default dimension `{"tap.cares": "collector"}`. | |
| req-tap-cares-collector-model-6 | Dynamic Dimensions Deferred | Implemented | Instance-derived collector dimension values are explicitly deferred. | |
| req-tap-cares-collector-model-7 | Unique Registry Key | Implemented | v0 `collector_registry` values are unique within a grid. Attempts to persist a second Collector with an existing `collector_registry` value fail validation. | Enforced via DB-level `unique=True`. Several configurations of one collector are `RunConfiguration` nodes, not further `Collector` rows (`req-tap-cares-runconfig-edge`). |
| req-tap-cares-collector-model-8 | v0 Field Set | Implemented | `Collector` exposes `name`, `description`, `collector_registry`, and the reconcile verb's run configuration: `reconcile_authority` (boolean, default false — a run stays additive-only until an operator turns it on for this collector) and `reconcile_budget` (nullable integer; null means the collector class's `RECONCILE_BUDGET_DEFAULT`). Run settings are `RunConfiguration` nodes (`req-tap-cares-runconfig-model`), not `Collector` fields. | Reconcile fields added by Issue# 652 - tap (`req-grid-reconcile-verb-2`, `-3`); migration `0002_collector_reconcile_authority`. |
| req-tap-cares-collector-model-9 | INTERNAL_ONLY | Implemented | `Collector.INTERNAL_ONLY = True`. Generic `create_node` / `patch_node` / `replace_node` / `delete_node` and GRIFT import all reject the `collector` entity type. |  `_impl.py` refuses generic create/patch/replace/delete on INTERNAL_ONLY types; `test_collector_model.py::TestInternalOnlyGuardsTheArmingSwitch` pins that the reconcile authority switch is not reachable through `patch_node` (Issue# 652 - tap). The one sanctioned writer of the switch is `-12`. |
| req-tap-cares-collector-model-12 | Operator arming switch | Implemented | The reconcile authority and budget are set only through `tap_cares.services.arm_reconcile`, gated by `cares.arm_reconcile` (an operator act, distinct from `grid.reconcile` and `cares.run_collectors`; no program actor holds it); the write is made as the collector program actor through the trusted-internal patch on a batch of its own whose metadata is the audit record (operator, the shell's OS user, collector, before, after, when), the read-modify-write on a locked Collector row and the batch's close in one transaction; the next run's lifecycle batch carries the new configuration; a call with no actor is refused before any read; an actor without the capability is refused and nothing changes; off stays the default. `manage.py arm_reconcile <collector_registry> --on|--off [--budget N] --as <username>` is the operator command; an Administrivia control is a plugin follow-up. | Issue# 655 - tap. `tap_cares/tests/test_arm_reconcile.py`: armed → fields set, audit batch closed with the record, `_reconcile_config` carries it into the next lifecycle batch; a `grid.read` actor is refused; a bad budget is refused before any write; the command arms and disarms, and refuses a user without the capability. Log `[9bac]`. |
| req-tap-cares-collector-model-10 | Deterministic Entity ID | Deprecated | A Collector's `entity_id` is `uuid5(NAMESPACE_COLLECTOR, collector_registry)`. The same `scope:key` always yields the same `entity_id` across reloads and across grids. `scope` is a REQUIRED explicit argument to `register_collector` (conventionally the plugin slug), never inferred from `cls.__module__`: the id is a durable, cross-referenced grid key (the reconcile key for the on-grid Collector node and a hardcoded `SCHEDULED_TARGET` target in schedule grift bundles), so a Python module rename must not silently change it. The package-mode migration proved the module path is mutable; the slug is the stable identity. | **Superseded 2026-09-17 by `req-grid-entity-natural-key-1`; retained as the recorded exception until phase 3.** `NAMESPACE_COLLECTOR` is a module-level UUID constant in `tap_cares/registry.py`. Guarded by `tap_cares/tests/test_schedule_grift_targets_resolve.py` (every grift `SCHEDULED_TARGET` resolves to a registered collector's derived id) — the guard that names the blast radius. Under run configurations the `schedule-grift-targets` guard checks configuration uuids and natural-key endpoints instead (`req-tap-cares-runconfig-seed-guard`), and no bundle relies on the derived id; this exception then survives only for reconcile and zizmor's runtime lookup (see the model bullets). |
| req-tap-cares-collector-model-13 | Natural Key On The Registry Key | Proposed | `Collector` declares `NATURAL_KEY = (collector_registry,)`; a GRIFT edge endpoint `{"entity_type": "collector", "key": {"collector_registry": "<scope:key>"}}` resolves to that collector; the change lands as a core migration and touches no plugin table. | Owner ruling 2026-11-25; `req-grid-entity-natural-key-8`; consumer `req-tap-cares-runconfig-not-configurable`. |
| req-tap-cares-collector-model-11 | Reconcile Is Sole Creator | Proposed | The only legal path that creates a `Collector` row is `reconcile_collector_nodes()` (see [Collector Registration](#collector-registration)), which writes through `write_batch(..., _internal_only_bypass=True)` from `tap_grid.services`; `register_collector(...)` writes no grid node. | |

## Collector Registry
----
RID: `req-tap-cares-collector-registry`

Status: `Implemented`

The collector registry is the controlled mapping from on-grid collector definitions to executable collector code.

The registry should be named `collector_registry` and modeled on the search system's module-runner registry. It should use TAP's standard `ScopedRegistry` pattern so independently authored apps and plugins can register collector runners under local names without colliding.

Registry key format:

```text
scope:key
```

Example:

```text
plugins.fedramp_20x_ksi.collectors:ksi-catalog
```

The scope identifies where the runner was registered from, typically the module path of the registering callable. The key identifies the runner within that scope.

Collector runners are registered by trusted app or plugin code at startup. A `Collector` node never causes TAP to import a module, read a filesystem path, evaluate code, or otherwise load code dynamically from grid data. At execution time, TAP resolves the persisted `collector_registry` value by looking it up in `collector_registry`.

The collector registry is separate from `search_runner_registry`. Search runners and collector runners have different contracts and should not share a registry, even if both use the same underlying `ScopedRegistry` abstraction.

The registry instance and its public helpers live in `tap_cares/registry.py`, mirroring the search precedent in `tap_grid/registry.py`:

```python
collector_registry: ScopedRegistry[type[CollectorBase]] = ScopedRegistry(
    "collector",
    validate_key=_validate_collector_key,
    validate_scope=_validate_collector_key,
)

def register_collector(
    key: str, cls: type[CollectorBase], *, name: str, description: str, scope: str | None = None
) -> None: ...
def reconcile_collector_nodes() -> dict[str, int]: ...
def get_collector(collector_key: str) -> type[CollectorBase]: ...
```

`register_collector` and `get_collector` are the public plugin surface; `reconcile_collector_nodes()` is the public materialization surface (called by boot, not plugins). Plugin code should call the helpers rather than the registry instance directly so the type narrowing and `CollectorBase` subclass check ([req-tap-cares-collector-module-class](#collector-module-class)) stay enforced.

The collector registry uses the `validate_key` / `validate_scope` callbacks introduced by `req-grid-registry-scope-validators` (see `tap_grid/specs/spec-grid-registry.md`). That registry requirement is an implementation dependency for the collector registry. Both halves of the `scope:key` pair must match the format:

```text
^[A-Za-z0-9][A-Za-z0-9_.\-]*$
```

Validation runs on both `register()` and `get()`, so malformed runner registrations fail loud at startup and malformed persisted `Collector.collector_registry` values fail loud at execution-time lookup. The same validation helper is reused by `Collector.validate()` so the model and the registry cannot drift.

**Future seam — resilient runner resolution (process/registration drift).** `req-tap-cares-collector-registry-3` (Startup Registration) assumes the process that *executes* a collector ran the same trusted-startup `AppConfig.ready()` registration that the enqueuing process did. The Steady Queue topology breaks that assumption: the supervisor is long-lived and forks workers from its boot-time image without hot-reload (`req-tap-cares-task-backend-deployment-3`), so a collector registered after the supervisor booted resolves fine from a fresh `manage.py`/web process but is absent from every worker — surfacing as a confusing, *late*, mid-job `RUNNER_UNAVAILABLE` rather than an early, honest refusal. The hardening must stay inside `req-tap-cares-collector-registry-6` (No Dynamic Code Loading): resolution is **never** "import the runner from the node's persisted dotted path" — that is forbidden and the seam does not relax it. The in-bounds option space: (a) **enqueue-time preflight** — `run_collection` resolves `get_collector` in the (fresh-code) enqueuing process and refuses to create the `CollectionJob` if the runner is unregistered, converting a late confusing worker failure into an immediate, correct, actionable caller error; (b) a **loud self-diagnosing failure message** at the resolution point naming the stale-supervisor cause and the `scripts/dc restart web` fix — *shipped 2026-05-19* in `tap_cares/services.py` as the minimum interim; (c) an optional **registration-generation stamp** so a stale worker can detect "my registration generation < the node's" and fail fast with that diagnosis. This seam pairs with the **collector hot-reload** seam (`req-tap-cares-task-backend-backlog-3`, `spec-tap-cares-task-backend.md`): hot-reload makes a new registration *current* in the executing process; resilient resolution makes its *absence* fail honestly and early until it is. Beyond the shipped interim (b), build on a demand signal.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-registry-1 | Scoped Registry | Implemented | Collector runners are registered in a dedicated `collector_registry` backed by TAP's `ScopedRegistry` pattern. | |
| req-tap-cares-collector-registry-2 | Separate From Search | Implemented | Collector runners do not share `search_runner_registry`. | |
| req-tap-cares-collector-registry-3 | Startup Registration | Implemented | Apps and plugins register collector runners at startup before collector execution. | |
| req-tap-cares-collector-registry-4 | Fully Qualified Lookup | Implemented | Runtime lookup uses the persisted fully qualified `scope:key` value from the Collector node. | |
| req-tap-cares-collector-registry-5 | Duplicate Guard | Implemented | Duplicate registration of the same `(scope, key)` pair is a configuration error. | |
| req-tap-cares-collector-registry-6 | No Dynamic Code Loading | Implemented | Collector execution never imports modules, reads filesystem paths, or evaluates code based on Collector node data. | |
| req-tap-cares-collector-registry-7 | Provenance By Scope | Implemented | Fully qualified keys preserve the runner's registration provenance through the scope portion of `scope:key`. | |
| req-tap-cares-collector-registry-8 | Public Helpers | Implemented | `tap_cares/registry.py` exposes `register_collector(key, cls, *, name, description, scope=None)`, `reconcile_collector_nodes()`, and `get_collector(collector_key)` as the public registration, materialization, and lookup surface, mirroring `tap_grid.registry.register_search_runner` / `get_search_runner`. | |
| req-tap-cares-collector-registry-9 | Resilient Runner Resolution Seam Named | Backlog | The process/registration-drift hardening seam is named here, constrained to stay inside `req-tap-cares-collector-registry-6` (no grid-data code loading). Shipped interim: the loud self-diagnosing `RUNNER_UNAVAILABLE` message (`tap_cares/services.py`). Deferred (demand-signal-gated): enqueue-time preflight in `run_collection`, optional registration-generation stamp. Pairs with `req-tap-cares-task-backend-backlog-3`. | Discovered 2026-05-19: a 28h-stale Steady Queue supervisor surfaced a correctly-registered collector as a confusing mid-job failure on a collector that ran fine from a fresh `manage.py` process. |
| req-tap-cares-collector-registry-9 | Format Validators | Implemented | `collector_registry` is constructed with `validate_key` and `validate_scope` callbacks (per `req-grid-registry-scope-validators`) that enforce `^[A-Za-z0-9][A-Za-z0-9_.\-]*$` on each half of `scope:key`. | |
| req-tap-cares-collector-registry-10 | Shared Validator Helper | Implemented | The same validator function used by the registry is reused by `Collector.validate()` so format rules cannot drift between model-side and registry-side enforcement. | Validator helper now defined; Collector.validate() call site lands with the model in Phase 3. |

## Collector Registration
----
RID: `req-tap-cares-collector-registration`

Status: `Proposed`

Collector dual-existence registration is **split across two phases** so that app `ready()` stays read-only with respect to graph state (`req-tap-plugin-load-v0-ready-readonly`):

- **`register_collector(...)`** runs at app `ready()` and performs **no graph write**. It registers the runner class in `collector_registry` and records the on-grid node descriptor (`name` / `description`) in memory, keyed by `scope:key`, for later materialization.
- **`reconcile_collector_nodes()`** is the deferred grid-side half — the **sole legal path that creates or updates an on-grid `Collector` node**. It runs under whatever actor its caller has bound (the boot orchestrator today) and materializes every registered collector's node in one `write_batch`.

A `Collector` row is therefore never written at `ready()`, and never by generic `create_node`, GRIFT seeds, or direct ORM — all closed by `Collector.INTERNAL_ONLY = True`. The only writer is `reconcile_collector_nodes()`, via the trusted-internal batch path.

Splitting the two halves is what lets `ready()` avoid writing the grid before a named actor exists: a fresh standup that wrote at `ready()` would either fail closed (no actor) or be silently masked, leaving an empty Collector inventory.

#### Signatures

```python
def register_collector(
    key: str,
    cls: type[CollectorBase],
    *,
    scope: str,
    name: str,
    description: str,
) -> None:
    """Register a collector capability — the read-only half of dual existence.

    Runs at app `ready()` and performs NO graph write:
    1. Registers `cls` in `collector_registry` under `scope:key`. `scope` is
       REQUIRED and must be the plugin's stable slug — it is deliberately NOT
       inferred from `cls.__module__`, because the collector's derived entity id
       is a durable, cross-referenced grid key that a module rename must never
       silently change (req-tap-cares-collector-model-10).
    2. Records the on-grid node descriptor (`name` / `description`) in
       `_COLLECTOR_NODE_METADATA`, keyed by `scope:key`, for later
       materialization by `reconcile_collector_nodes()`.
    """


def reconcile_collector_nodes() -> dict[str, int]:
    """Materialize the on-grid Collector node for every registered collector.

    The deferred grid-side half. Under the caller-bound actor, in one
    `write_batch`: creates missing nodes, patches drifted name/description,
    no-ops the rest. Returns {created, updated, unchanged} counts. For each:
      - entity_id = uuid5(NAMESPACE_COLLECTOR, f"{scope}:{key}")
      - collector_registry = f"{scope}:{key}"

    A collector registered with no recorded descriptor is an internal-
    consistency violation and raises ImproperlyConfigured (never a silent
    skip) — boot relies on this reconcile to create Collector nodes.
    """
```

`name` and `description` are required keyword arguments. Plugin authors must provide human-readable identity for the on-grid node; collectors that ship to a TAP installation become visible in Administrivia surfaces and must carry display metadata appropriate for that visibility. There is no v0 default value or implicit fallback.

#### Plugin-side usage

```python
# plugins/<slug>/apps.py
class <Plugin>Config(TapPluginConfig):
    def ready(self) -> None:
        from tap_cares.registry import register_collector
        from plugins.<slug>.collectors.<module> import <Class>

        register_collector(
            key="<short-key>",
            cls=<Class>,
            name="Human-Readable Name",
            description="One-line description of what this collector does.",
        )
```

`register_collector` at `ready()` only records the runner and its descriptor — it writes nothing to the grid. The on-grid `Collector` node is created (and thereafter converged) by `reconcile_collector_nodes()`, which the boot orchestrator runs under a bound actor after `ready()`. Identity stays stable across reconciles because the node is found by its unique `collector_registry` (today also because `entity_id` is derived — the recorded exception, see `req-tap-cares-collector-model-10`); `name` and `description` converge to whatever the plugin currently declares.

#### Identity derivation

**Superseded 2026-09-17** (`req-grid-entity-natural-key-1`; `req-grid-dual-existence-identity` is deprecated). Retained as the recorded exception until phase 3. Per the deprecated rule, the on-grid `entity_id` is today:

```python
entity_id = uuid.uuid5(NAMESPACE_COLLECTOR, f"{scope}:{key}")
```

`NAMESPACE_COLLECTOR` is a module-level UUID constant in `tap_cares/registry.py`. Once set, it is immutable — changing it would re-identify every Collector node on every grid.

#### Materialization

`reconcile_collector_nodes()` is the public materialization surface — it lives alongside `register_collector` in `tap_cares/registry.py` and is the function the boot orchestrator calls under a bound actor. It writes through `write_batch(..., _internal_only_bypass=True)` (the trusted-internal escape hatch that `Collector.INTERNAL_ONLY` otherwise closes), so the full write pipeline runs for every collector node in one batch.

When the dual-existence pattern lands a second concrete consumer (Emitter, Action, or Receiver), this materialization step is a candidate for consolidation into a shared registration mechanism per `req-grid-dual-existence-consolidation` in `spec-grid-dual-existence.md`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-registration-1 | Split Registration Surface | Proposed | `register_collector(key, cls, *, name, description, scope=None)` registers the runner read-only at `ready()`; `reconcile_collector_nodes()` is the sole legal path that creates an on-grid `Collector` row. | |
| req-tap-cares-collector-registration-2 | Read-Only Registration | Proposed | `register_collector` performs no graph write: it registers the runner class in `collector_registry` and records the on-grid node descriptor in memory for later materialization (`req-tap-plugin-load-v0-ready-readonly`). | |
| req-tap-cares-collector-registration-3 | Required Display Metadata | Proposed | `name` and `description` are required keyword arguments. No default values or implicit fallbacks. | |
| req-tap-cares-collector-registration-4 | Deterministic Identity | Deprecated | The on-grid `entity_id` is `uuid5(NAMESPACE_COLLECTOR, f"{scope}:{key}")`. | Superseded by `req-grid-entity-natural-key-1`; the recorded exception until phase 3. |
| req-tap-cares-collector-registration-5 | Idempotent Reconcile | Proposed | Repeated `reconcile_collector_nodes()` calls converge: create missing nodes, patch drifted `name`/`description`, no-op the rest; identity stays stable. | |
| req-tap-cares-collector-registration-6 | Trusted-Internal Batch Write | Proposed | `reconcile_collector_nodes()` materializes nodes via `write_batch(..., _internal_only_bypass=True)` from `tap_grid.services` so the full write pipeline runs. | See `req-grid-service-write-internal-create`. |
| req-tap-cares-collector-registration-7 | Materialization Colocation | Proposed | `reconcile_collector_nodes()` lives in `tap_cares/registry.py` alongside `register_collector` as the public materialization surface. | Migration candidate for the shared mechanism in `req-grid-dual-existence-consolidation`. |
| req-tap-cares-collector-registration-8 | Namespace UUID Stable | Deprecated | `NAMESPACE_COLLECTOR` in `tap_cares/registry.py` is a module-level constant; changing it is a grid-wide identity break and not permitted. | Superseded with `-4`; still true of the code until phase 3 retires the derivation. |
| req-tap-cares-collector-registration-9 | Missing Descriptor Fails Loud | Proposed | `reconcile_collector_nodes()` raises `ImproperlyConfigured` if a registered collector has no recorded descriptor; it never partially reconciles by skipping the node. | Boot depends on this reconcile to create Collector nodes. |

## Collector Concurrency Policy
----
RID: `req-tap-cares-collector-concurrency`

Status: `Deprecated`

**Superseded by `req-tap-cares-runconfig-concurrency`** (`spec-tap-cares-run-configuration.md`, owner ruling 2026-11-25). There is no `max_concurrent_runs` field on `Collector` and no default of 1. Every collector and emitter declares `OVERLAP_WITHIN_CONFIGURATION` and `OVERLAP_ACROSS_CONFIGURATIONS` in code, with no default; a configuration may add an optional, tighten-only `max_concurrent_runs`; admission is atomic in `run_collection` / `run_emission` under the configuration and component row locks; and a run at a limit is refused and recorded naming the blocking run, never queued. The criteria below are kept to show where each moved.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-concurrency-1 | Field Declared | Deprecated | `Collector` declares a positive integer `max_concurrent_runs` field with default `1`. | Moved: the declaration and the optional per-configuration cap, `req-tap-cares-runconfig-concurrency-1`, `-4`. |
| req-tap-cares-collector-concurrency-2 | Positive Value Required | Deprecated | `max_concurrent_runs` must be greater than or equal to `1`; `0` is invalid. | Moved: `req-tap-cares-runconfig-concurrency-4` (an integer of 1 or more, tighten-only). |
| req-tap-cares-collector-concurrency-3 | Service-Layer Guard | Deprecated | `run_collection()` refuses to create/enqueue a new job when linked `RUNNING` jobs meet or exceed the collector limit. | Moved: `req-tap-cares-runconfig-concurrency-2`, `-3`, `-5`, `-7`. |
| req-tap-cares-collector-concurrency-4 | UI Reflects Policy | Deprecated | Administrivia surfaces disable, guard, or explain manual Run actions when the concurrency limit is already reached. | Moved: `req-tap-cares-runconfig-concurrency-8`, `req-tap-cares-runconfig-web`. |
| req-tap-cares-collector-concurrency-5 | KSI Singleton | Proposed | The FedRAMP 20x KSI collector declares `OVERLAP_WITHIN_CONFIGURATION = False` and `OVERLAP_ACROSS_CONFIGURATIONS = False`. | Now the KSI collector's declaration (`req-tap-cares-runconfig-concurrency`); there is no useful reason to refresh one catalog source twice at once. |
| req-tap-cares-collector-concurrency-6 | Future Shared Runner Scope Deferred | Deprecated | Any runner-level or shared-key concurrency across multiple Collector nodes is deferred until per-instance collector configuration exists. | Moved: `OVERLAP_ACROSS_CONFIGURATIONS`, `req-tap-cares-runconfig-concurrency-3`. |

## Collector Module Class
----
RID: `req-tap-cares-collector-module-class`

Status: `Implemented`

The `collector_registry` registers collector classes that inherit from `CollectorBase`.

A collector class is the Python implementation of a collector capability. tap-cares resolves the `Collector.collector_registry` key, retrieves the registered class, builds a `CollectorConfig`, instantiates the class with that config, and invokes its `run()` method.

`CollectorBase` is an abstract base class defined in `tap_cares` that fixes the constructor signature and declares `run()` as an abstract method:

```python
from abc import ABC, abstractmethod

class CollectorBase(ABC):
    def __init__(self, config: CollectorConfig) -> None:
        self.config = config

    @abstractmethod
    def run(self, ctx: CollectionContext) -> None: ...
```

Collector class shape (`req-tap-cares-run-report`):

```python
class ExampleCollector(CollectorBase):
    def run(self, ctx: CollectionContext) -> None:
        ctx.report.declare_no_scopes()  # or declare_scopes([...]) and scope_done(...) per scope
        ...
```

`register_collector` checks `issubclass(cls, CollectorBase)` and rejects anything else — factory functions, lambdas, plain classes that happen to define `run()`, or already-instantiated objects all fail at registration time.

The class constructor receives the `CollectorConfig`. `run(ctx)` receives the core-owned `CollectionContext` (`req-tap-cares-run-report`, which superseded the no-argument `run()` of v0): every fact core needs about the run is recorded on the context, never on the instance. Per-run information is carried in `CollectorConfig`.

The module class contract intentionally avoids factory functions in v0. Registered classes are simpler to inspect, simpler to document, and easier for future skills to scaffold consistently. Reusable behavior belongs in tap-cares collector runtime helpers and shared base classes, not in plugin-specific factory setup.

Collector classes should be written as thread/process-compatible units of work:

- no reliance on request-local state
- no reliance on shared mutable module globals
- no assumption that execution occurs in the web process
- no arbitrary grid mutation below the approved GRIFT import surface
- no dependency on receiving live Django model instances in the public collector API

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-module-class-1 | Registry Stores Classes | Implemented | `collector_registry` entries resolve to collector classes rather than filesystem paths, import strings, or factory functions. | |
| req-tap-cares-collector-module-class-2 | Constructor Receives Config | Implemented | tap-cares instantiates collector classes with a `CollectorConfig` object. | |
| req-tap-cares-collector-module-class-3 | Run Method | Implemented | Collector classes expose `run(self)` as the v0 execution method. | |
| req-tap-cares-collector-module-class-4 | No Run Arguments | Superseded | v0 `run()` receives no direct arguments; per-run data flows through `CollectorConfig`. | Superseded by `req-tap-cares-run-report` (tap#1447 step 3): `run(self, ctx)` receives the core-owned `CollectionContext`. |
| req-tap-cares-collector-module-class-5 | Process-Compatible Shape | Implemented | Collector classes are specified so they can later execute outside the web process without changing the public class contract. | |
| req-tap-cares-collector-module-class-6 | CollectorBase Subclass | Implemented | Registered collector classes must inherit from `tap_cares`'s `CollectorBase` abstract base. `register_collector` rejects non-subclasses at registration time. | |
| req-tap-cares-collector-module-class-7 | Abstract Run | Implemented | `CollectorBase.run` is declared `@abstractmethod`, so concrete subclasses must override it before instantiation succeeds. | |

## Collector Call Ceiling
----
RID: `req-tap-cares-collector-call-ceiling`

Status: `Implemented`

A collector's own `timeout=` on a blocking call (a socket read, most client libraries' own
timeout parameter) bounds *inactivity*, not the whole attempt — DNS resolution and a
slow-trickle response that keeps resetting the inactivity clock can both outlive it. Neither
Django Tasks nor `steady_queue` (the scheduled-task machinery above a collector's `run()`) puts a
wall-clock ceiling on a running task, so an unbounded blocking call inside `run()` can hang the
task at `RUNNING` indefinitely (`unified-systems-com/tap#750`).

`tap_cares.collectors.run_with_ceiling(fn, ceiling)` gives any collector a wall-clock bound on one
blocking call. `fn` is a zero-argument callable; the call runs on a **daemon** thread and the
caller rejoins it with `threading.Thread.join(timeout=ceiling)`. If the thread finishes first,
its result or exception is returned/raised on the caller's thread. If it is still alive at the
ceiling, `CeilingExceeded` (a `TimeoutError` subclass) is raised and the thread is abandoned — not
killed. CPython cannot interrupt or kill a running thread, so this is a deliberate, surveyed
choice, not an interim one: `signal.alarm`/`SIGALRM` only fires on a process's main thread, which a
`steady_queue` worker thread is not, and a 2026-09-21 survey of Celery, Dramatiq, RQ, pebble and
huey found no thread-pool-based system with a stronger guarantee than this — every one either has
no hard timeout at all, or degrades to exactly this shape. A true kill needs a process-pool worker
architecture, which `steady_queue` does not provide.

**The contract this places on `fn`.** An abandoned attempt keeps running until its blocking call
eventually returns or errors on its own thread; anything it wrote to shared state after the
ceiling passed (a shared client, a pagination cursor, a cache) lands *after* the caller has already
moved on. `fn` must not mutate anything the caller still owns — return a value instead.

**`CeilingExceeded` bounds the caller's wait, not the remote effect.** An abandoned attempt is not
cancelled — its request can still complete on the far end after the caller has moved on. Safe to
ignore for a read (the only calls wrapped here as of 2026-09-22: `github_core`'s `GET`s and GraphQL
queries). Not safe by default for a write: a caller that retries on `CeilingExceeded` after wrapping
a non-idempotent mutation (`POST`/`PATCH`/`DELETE`) can duplicate or reorder the remote effect. Wrap
a mutation here only when it is genuinely idempotent or the caller supplies its own idempotency key
/ reconciliation strategy for the retry.

Lifted from `tap-plugin-github-core`'s `github_call.py::_under_ceiling` (2026-09-21). That
module's retry budget, backoff policy and GitHub-specific failure classification stay
plugin-specific; only the thread-ceiling mechanism itself was generic enough to live here.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-call-ceiling-1 | Ceiling Helper Available | Implemented | `tap_cares.collectors.run_with_ceiling` wraps a zero-argument callable with a wall-clock deadline, exported from `tap_cares.collectors`. | |
| req-tap-cares-collector-call-ceiling-2 | Daemon, Not Killed | Implemented | The wrapped call runs on a `daemon=True` thread; an attempt past its ceiling is abandoned, never killed — CPython offers no other option. | |
| req-tap-cares-collector-call-ceiling-3 | CeilingExceeded On Timeout | Implemented | A ceiling exceeded before the wrapped call returns raises `CeilingExceeded` (`TimeoutError` subclass) rather than hanging the caller. | |
| req-tap-cares-collector-call-ceiling-4 | No Mutation After Abandonment | Implemented | The wrapped callable's contract forbids mutating caller-owned (in-process) state; it must return its result instead, so an abandoned attempt cannot corrupt state the caller has already moved past. | Convention, enforced by review — not machine-checked. |
| req-tap-cares-collector-call-ceiling-5 | Remote Effect Not Cancelled | Implemented | The contract states plainly that `CeilingExceeded` does not cancel the wrapped call's remote effect — only idempotent or reconciliation-backed mutations may be wrapped, named with the current caller (github_core, reads only) as the worked example. | Convention, enforced by review — not machine-checked. Found by AI review on `unified-systems-com/tap#753` (Codex + Grok, 2026-09-22). |

## Collector Packaging
----
RID: `req-tap-cares-collector-packaging`

Status: `Refactoring`

A collector is a self-contained subpackage so a plugin with more than one collector stays unambiguous.

Layout:

- Each collector lives in `<plugin>/collectors/<name>_collector/` — a Python package (`__init__.py`) that owns the collector's `CollectorBase` subclass and **all** of its assets (manifest + schema, pinned reference data, safety denylists, fixtures, …). Assets are namespaced inside the collector package, never as siblings directly under `<plugin>/collectors/`.
- `<plugin>/collectors/__init__.py` is a namespace marker only; it holds no collector implementation or shared collector assets.
- Collectors register with tap-cares in `<plugin>/apps.py` via `register_collector` ([req-tap-cares-collector-registration](#collector-registration)).

Rationale: the moment a plugin has two collectors, flat modules plus shared sibling asset directories under `collectors/` become ambiguous ("whose `pinned/`?"). A self-contained per-collector package keeps ownership of code and assets unambiguous, mirrors how plugins themselves are self-contained, and gives a future build-collector skill one fixed shape to scaffold.

Current conformance (honest record per the no-messy-specs discipline): the boto3 `aws_core` collector (`plugins/aws_core/collectors/boto3_collector/`) conforms. The `fedramp_20x_ksi` KSI collector predates this clarification — it is a flat `collectors/ksi_catalog.py` module with sibling `collectors/pinned/` and `collectors/safety/` asset directories. KSI is the working reference collector; bringing it into conformance (move into a `collectors/ksi_*_collector/` package; update the `apps.py` import path, the in-module `pinned/`/`safety/` path resolution, and tests) is a tracked, gated follow-up, deliberately deferred until the boto3 make-it-work pass is complete so the reference collector is not destabilized mid-build.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-packaging-1 | Self-Contained Package | Refactoring | Each collector is a `<plugin>/collectors/<name>_collector/` package owning its `CollectorBase` subclass and all its assets. | boto3 conforms. |
| req-tap-cares-collector-packaging-2 | Namespace-Only Collectors Init | Refactoring | `<plugin>/collectors/__init__.py` is a namespace marker; no collector implementation or shared collector assets live directly under `collectors/`. | |
| req-tap-cares-collector-packaging-3 | Registration In apps.py | Implemented | Collectors register via `register_collector` in `<plugin>/apps.py`. | Already true for KSI and the boto3 collector. |
| req-tap-cares-collector-packaging-4 | KSI Conformance Pending | Refactoring | The KSI reference collector predates this convention; conformance is a tracked, gated follow-up (post-boto3-make-it-work). | Honest record of current non-conformance. |

## CollectorConfig
----
RID: `req-tap-cares-collector-config`

Status: `Implemented`

`CollectorConfig` is the configuration object tap-cares passes to a collector class at construction time.

`CollectorConfig` is built by tap-cares, not by plugin code. As built, it is derived only from the `Collector` node and the collection job being executed. `spec-tap-cares-run-configuration.md` (`req-tap-cares-runconfig-delivery`, Proposed) adds the run configuration's id, revision, settings and secret ref, read fresh at run start; the two-ID shape below is what exists until that is built.

The detailed contents of `CollectorConfig` will be refined as the first concrete collector is implemented. v0 should keep the shape deliberately small for the FedRAMP 20x KSI collector, where most behavior can be hard-coded in the registered collector class.

v0 shape — a frozen dataclass carrying exactly two identifiers:

```python
from dataclasses import dataclass
from uuid import UUID

@dataclass(frozen=True, slots=True)
class CollectorConfig:
    collector_entity_id: UUID
    collection_job_entity_id: UUID
```

These two IDs match the JSON-safe task arguments listed in [Collector Task Execution](#collector-task-execution); the task worker reconstructs the `CollectorConfig` from them after dequeuing. Still true under run configurations: no `params` dict and no scheduler-supplied or launch-time overrides; settings come only from a stored configuration revision (`req-tap-cares-runconfig-selection`).

Design constraints (forward-looking):

- `CollectorConfig` must be JSON-serializable or reducible to a JSON-serializable payload.
- `CollectorConfig` should carry identifiers and configuration data, not live Django model instances.
- `CollectorConfig` should be suitable for transmission to a worker process.
- future collector-specific configuration should be modeled as JSON data, not Python objects.

This shape keeps collector modules compatible with future stricter process isolation.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-config-1 | Built By tap-cares | Implemented | tap-cares builds `CollectorConfig` before instantiating a collector class. | Construction site lands with the task runtime in Phase 5; the type is callable from anywhere now. |
| req-tap-cares-collector-config-2 | Constructor Input | Implemented | `CollectorConfig` is passed to the collector class constructor. | |
| req-tap-cares-collector-config-3 | JSON-Safe Shape | Implemented | `CollectorConfig` is JSON-serializable or reducible to JSON-safe data. | |
| req-tap-cares-collector-config-4 | No Live Model Requirement | Implemented | The public collector module contract does not require live Django model instances inside `CollectorConfig`. | |
| req-tap-cares-collector-config-5 | Future Isolation Ready | Implemented | The config shape can be passed across a process boundary without changing the collector class contract. | |
| req-tap-cares-collector-config-6 | Two IDs And The Configuration | In Development | `CollectorConfig` is a frozen dataclass of `collector_entity_id` and `collection_job_entity_id` (UUIDs) and the run configuration the task body read at start: `run_configuration_entity_id`, `run_configuration_history_id`, `run_configuration_version`, `settings` and `secret_ref` (`req-tap-cares-runconfig-delivery-1`). No scheduler or caller overrides. | Amended by `req-tap-cares-runconfig-delivery-1` (cares-config P2). |

## Collector Self-Test And Readiness
----
RID: `req-tap-cares-collector-self-test`

Status: `Approved for Development`

Every collector runner exposes a self-test that answers an operator-facing question before execution:

> "Does this collector currently appear ready to run, and if not, what should I fix?"

The self-test is **synchronous** and **runtime-evaluated**: readiness is computed on demand from registered runner code, locally discovered configuration/secrets, local runtime dependencies, and read-only external checks the collector owns. It does **not** run as a Django Task — it is timeout-bounded (see [Bounded Latency](#bounded-latency)) and fits inside a synchronous request and inside the run-task precondition gate. There is no async self-test path and no task-result polling. (The task backend has no return-value fetch; an async self-test would need a polled result store and buys nothing over a bounded synchronous call.)

Self-test is **phase 1 of a collection run**, not a separate subsystem. Every run is two phases: **phase 1 — self-test**, **phase 2 — execute**. A `CollectionJob` carries a **run mode**: a *full run* does phase 1 then, if runnable, phase 2; a *self-test-only run* does phase 1 and stops. A one-off readiness check (the Administrivia Self-test button, an agent probe) is simply a self-test-only `CollectionJob` — same vehicle, same async path, same failure surfacing, no separate readiness subsystem.

The structured self-test result IS persisted, on the `CollectionJob` itself in a dedicated `self_test` field (see [Self-Test As Run Phase 1](#self-test-as-run-phase-1)) — not in a separate readiness entity, and never as a mutable field on the immutable `Collector` node. "It worked for me at *&lt;time&gt;*" is answered from `CollectionJob` history: the latest job's `self_test` is current best-known readiness; the first job whose phase 1 failed is when it broke. One unified run+readiness history, not two parallel stores.

Persistence and logs are complementary, not redundant. The **log line** is the per-invocation narrative (ordered, cross-component, ephemeral; site-ID convention). The **`CollectionJob`** is the queryable point-in-time state (`self_test` result + `checked_at` + run outcome). The log answers *what happened*; the job record answers *what was true, when, and is it still*. Neither is reconstructed from the other; both are redaction-safe.

The self-test serves both humans and future agents: Administrivia renders status and gates run buttons; the run task uses it as a default precondition (see [Run Gating](#run-gating)); checks may carry references to canonical plugin documentation (doc-ref *resolution* is deferred — `req-tap-cares-collector-self-test-5`).

### Status Vocabulary

Self-test status is deliberately separate from `CollectionJob.status`. A `CollectionJob` says what happened to one run. Collector readiness says whether a run should be attempted now.

Allowed readiness statuses:

| Status | Meaning |
| --- | --- |
| `ready` | All required self-test checks passed. The collector can be run. |
| `warning` | Required checks passed, but one or more non-blocking checks found a degraded or advisory condition. The collector can be run. |
| `unconfigured` | Required user/operator configuration is absent. Example: a collector target/config object has not been provided. The collector must not be run from the UI. |
| `misconfigured` | Configuration exists but is invalid, incomplete, internally inconsistent, or references missing local material such as an unloaded secret file. The collector must not be run from the UI. |
| `error` | The self-test could not complete because runner code is unavailable, a diagnostic crashed, or a required runtime/external dependency failed in a way that is not simply missing or malformed configuration. The collector must not be run from the UI. |

There are intentionally no separate `blocked` or `unavailable` readiness statuses in v0. Those cases collapse into `error` with specific check codes and messages:

- Missing runner code: `error` with a `RUNNER_UNAVAILABLE` check.
- Missing binary or local runtime dependency: `error` with a dependency-specific check.
- External endpoint unreachable during a read-only connectivity test: `error` with an upstream-specific check.

`blocked` is **not** a status — neither a readiness status nor a `CollectionJob` status. A failed phase-1 self-test is surfaced through the **standard collector failure mode** (`req-tap-cares-collector-failure-mode`): the `CollectionJob` closes `failed` (`failure_kind = not_ready`), the self-test summary becomes the failure reason, and the structured result lands in `CollectionJob.self_test`. A passing self-test-only run closes `complete` ("self-test passed; no collection performed"). No new lifecycle status is introduced.

### Result Shape

tap-cares provides small frozen value objects for self-test results. The field set below is the contract; the live implementation is `tap_cares/collectors/readiness.py`.

```python
class CollectorReadinessStatus(StrEnum):
    READY = "ready"
    WARNING = "warning"
    UNCONFIGURED = "unconfigured"
    MISCONFIGURED = "misconfigured"
    ERROR = "error"

class CollectorSelfTestCheckStatus(StrEnum):
    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"
    SKIP = "skip"

@dataclass(frozen=True, slots=True)
class CollectorDocRef:
    plugin: str
    doc: str
    section: str = ""
    label: str = ""

@dataclass(frozen=True, slots=True)
class CollectorSelfTestCheck:
    code: str
    status: CollectorSelfTestCheckStatus
    message: str
    readiness_status: CollectorReadinessStatus | None = None
    context: Mapping[str, Any] = field(default_factory=dict)
    docs: tuple[CollectorDocRef, ...] = ()

@dataclass(frozen=True, slots=True)
class CollectorSelfTestResult:
    status: CollectorReadinessStatus
    summary: str
    checked_at: datetime
    checks: tuple[CollectorSelfTestCheck, ...] = ()
    collector_registry: str = ""
    docs: tuple[CollectorDocRef, ...] = ()
    context: Mapping[str, Any] = field(default_factory=dict)
```

Contract semantics:

- `status` is the headline readiness value for tables, badges, the stored `CollectionJob.self_test`, API responses, and the phase-1 gate.
- `summary` is a short operator-facing explanation.
- `checked_at` is the UTC instant the result was produced. It is **mandatory**: the stored `CollectionJob.self_test` and the "it worked at *&lt;time&gt;*" answer depend on it. (The earlier draft made this optional and mis-ordered it after defaulted fields — an invalid dataclass; it is now required and ordered before defaulted fields.)
- `checks` is the accumulated list of every diagnostic the collector could evaluate in one pass.
- `collector_registry` is stamped by the service entry point so a detached result is self-describing.
- `docs` on the result points to broad setup/operation docs; `docs` on a check points to the most specific section. This subsystem is only the *emitter* (`req-tap-cares-collector-self-test-5`); refs are emitted now. *Resolution* (ref → canonical doc target) is the docs-system concern `specs/spec-docs.md` `req-docs-ref-resolution`; *rendering* (resolved target → navigable link) is the web concern `tap_web/specs/spec-web-rendering.md` `req-web-rendering-docref`. Both deferred (Backlog).
- `context` is JSON-safe and **redaction-safe**: secret material must never appear, in the result or any check, in memory, the log line, or the stored `CollectionJob.self_test`.
- The `CollectorDocRef` field names (`plugin`, `doc`, `section`, `label`) are the contract, reconciled with the implementation so the spec stays canonical.

### Accumulation

Self-tests must accumulate diagnostics instead of bailing at the first failure whenever it is practical and safe to continue.

Example AWS first-run shape (a zero-config, secret-discovered AWS collector
— illustrative and collector-agnostic):

| Check | Status | Notes |
| --- | --- | --- |
| `AWS_SECRET_PRESENT` | `fail` | No `aws_static_access_key` secret found at the well-known `SecretRef`. Readiness `unconfigured`. |
| `SECRET_VALID` | `skip` | No secret loaded, so its credential schema cannot be validated. |
| `TOOL_AVAILABLE` | `pass` or `fail` | A local dependency/tool check runs independently of the secret. |
| `AWS_IDENTITY` | `skip` | No credentials, so read-only STS identity cannot run. |

The goal is the fullest useful "here is everything known right now" picture so users are not walked through one error at a time.

**Skip semantics (pinned).** A `skip` records that a check could not run because an input it depends on was absent. It is *informational, not a failure, and does not by itself escalate readiness*. Top-level status derives only from checks that actually failed (`fail`) or raised a genuine advisory (`warn`):

- any `fail` → the most specific non-runnable status among the failures (`unconfigured` / `misconfigured` / `error`, as each failing check assigns).
- no `fail`, ≥1 `warn` → `warning`.
- no `fail`, no `warn` (only `pass`/`skip`) → `ready`.

A skip-only result is `ready`: the collector is ready for everything it could test, and what it could not test was gated by an input that is not itself a failure. This pins a previously unspecified case; the implementation's `check_skip` / `_derive_status` must align (a `skip` must not set `readiness_status=WARNING` or force top-level `warning`).

### Live Check Boundary

Self-tests may be semi-live. A collector should test as far toward real execution as it can go without mutating the grid or causing external side effects.

Allowed:

- read-only HTTP reachability checks
- read-only credential validation
- local binary/dependency checks
- read-only cloud identity calls such as AWS STS `GetCallerIdentity`
- lightweight source endpoint reachability checks

Not allowed:

- grid mutation
- GRIFT import
- writing to external systems
- creating schedules, jobs, or action records
- broad inventory collection disguised as readiness

Concrete scoping examples:

- The FedRAMP KSI self-test only confirms the collector can reach its pinned upstream URL (read-only HEAD, GET fallback). It must not validate the full upstream catalog, compute a diff, or test FedRAMP content health; those belong to a collection run.
- A zero-config, secret-discovered AWS collector's self-test resolves the single well-known `SecretRef` (no operator config object), validates the AWS credential schema, checks its local tool/dependency availability, and performs a read-only STS `GetCallerIdentity` matched against the secret's `metadata.account_id`. It stops short of inventory collection and GRIFT authoring.

### Bounded Latency

Self-test runs on a synchronous request path and inside the run-task gate, so it MUST be bounded:

- Every live check (HTTP reachability, STS identity, subprocess probe) carries an explicit timeout. The v0 *default* budget is ≤ 5s per live check. A collector that depends on an external tool with unavoidable cold-start (e.g. one that shells out to an external CLI or service whose process or embedded service cold-starts on each invocation) MAY declare a larger **per-collector** budget via the `CollectorBase.SELF_TEST_LIVE_CHECK_TIMEOUT_SECONDS` / `SELF_TEST_AGGREGATE_DEADLINE_SECONDS` class attributes, but MUST document the justification at the override site. Controlled slowness is acceptable; an unbounded or hand-tuned-magic timeout is not.
- The aggregate self-test target is a few seconds; the default hard ceiling is ~15s total, scaled by the same per-collector override when a larger live-check budget is declared. A check that would exceed its (default or declared) timeout records an explicit non-pass result — `fail`/`error`, or `skip` when "could not determine in time" is more honest than "broken" — rather than hanging the request or a worker thread.
- A timed-out dependency check is never a silent pass: it is an explicit non-pass check with its own code, so the operator sees "could not verify in time", not a false green.

### Runner Contract

`CollectorBase` exposes a synchronous self-test hook with a default implementation:

```python
class CollectorBase(ABC):
    @classmethod
    def self_test(cls) -> CollectorSelfTestResult:
        ...
```

The default implementation returns `ready` with a single `RUNNER_REGISTERED` pass-level check ("a runner exists; no collector-specific self-test is defined"). This is **safe by construction** under the default-on run gate (see [Run Gating](#run-gating)): a collector that declares no meaningful self-test also has nothing to gate on, so default `ready` → run proceeds → behavior is unchanged for trivial collectors. Overriding `self_test()` is exactly how a collector opts into real readiness gating. The earlier `SELF_TEST_NOT_IMPLEMENTED`-warning alternative is rejected: with the gate default-on, a base `warning` would needlessly degrade every collector that has no readiness concept.

**v0 single ambient target (as built).** Run configurations replace this: every collector implements `self_test(config)` and is tested per configuration, a not-configurable one against its seeded configuration, and core checks the configuration itself first (`req-tap-cares-runconfig-self-test`); the no-argument form described here is dropped. `self_test()` takes no arguments and is a `classmethod`. It evaluates against a single ambient target the collector discovers itself — for AWS, the single well-known `SecretRef`; for KSI, the pinned URL constant. There is intentionally no per-`Collector`-node configuration in v0, so two `Collector` rows backed by the same runner class self-test identically. Per-target configuration (`self_test(config=...)` or a configured target model) is deferred; the contract leaves space for it without forcing the durable model before a second concrete configured collector proves the shape.

`self_test()` itself is **pure**: it computes and returns a `CollectorSelfTestResult` and performs no grid mutation, GRIFT, job/schedule creation, or external writes (`req-tap-cares-collector-self-test-6`). Registry resolution, exception trapping, logging, and persistence are the *service entry point's* responsibility, not the check code's.

### Service Entry Point

`tap_cares.services.self_test_collector(collector: Collector) -> CollectorSelfTestResult` is the single entry point every caller uses (Administrivia button/detail, the run-task gate). It owns the cross-cutting concerns the pure hook deliberately excludes:

1. **Registry resolution.** Resolve the runner via `get_collector(collector.collector_registry)`. If unregistered, synthesize `error` with a `RUNNER_UNAVAILABLE` check — this is the canonical producer of the `RUNNER_UNAVAILABLE` code named in the status vocabulary.
2. **Exception trapping.** If the runner's `self_test()` raises, trap it into `error` with a `SELF_TEST_EXCEPTION` check (exception type only — no secret-bearing detail) and log at `exception` level. A crashing diagnostic is itself a non-runnable readiness signal, never a 500.
3. **Stamping.** Stamp `collector_registry` and `checked_at` so the returned result is self-describing.
4. **Log.** Emit the site-ID backend summary (see [Logging](#logging)).
5. **Return, do not persist.** The entry point returns the result synchronously; it does not write the grid. The run-task body records the result onto `CollectionJob.self_test` and, on a non-runnable result, fails the job via the standard failure mode (see [Self-Test As Run Phase 1](#self-test-as-run-phase-1)). This preserves the sole-writer invariant: only the run-task body writes the `CollectionJob`.

The result is returned to the caller synchronously regardless of which branch produced it. The Administrivia Self-test button calls this same entry point as phase 1 of a `self_test_only` `CollectionJob`.

### Self-Test As Run Phase 1

Self-test is the first phase of a `CollectionJob`, not a separate persisted entity.

- **Run mode.** `CollectionJob` carries a run-mode discriminator: `full` (phase 1 → if runnable, phase 2 collect) or `self_test_only` (phase 1 → stop). Manual Run and scheduler create `full` jobs; the Administrivia Self-test button and agent/one-off readiness probes create `self_test_only` jobs. Both are ordinary `CollectionJob`s on the standard async path.
- **Phase 1.** The run-task body calls `self_test_collector(collector)` (see [Service Entry Point](#service-entry-point)) before any external collection work or GRIFT.
- **Storage.** The full structured `CollectorSelfTestResult` is written to a dedicated `CollectionJob.self_test` field by the run-task body — consistent with the `CollectionJob` sole-writer invariant (`req-tap-cares-collector-job-sole-writer`). It is kept distinct from the `results` phase-2 accumulator and the `PRODUCED_BATCH` edges so readiness stays queryable on its own: "latest readiness for collector X" = the most recent `CollectionJob.self_test`; readiness-over-time = that field across the collector's `CollectionJob` history.
- **Non-runnable ⇒ standard failure mode.** If phase-1 readiness is not runnable (`unconfigured` / `misconfigured` / `error`), the collector bails before phase 2 via the standard collector failure mode (`req-tap-cares-collector-failure-mode`): `CollectionJob` ends `FAILED`, `summary` from the self-test summary, full detail in `self_test`, no phase-2 work, no GRIFT, no partial writes. Not hidden — an ordinary, visible way a collector fails within its thread.
- **Runnable.** A `full` job proceeds to phase 2. A `self_test_only` job closes `complete` with summary "self-test passed; no collection performed" and `self_test` populated.
- **Redaction-safe.** `self_test` is a place secret-ish material could leak (e.g. an AWS error string carrying an ARN); it carries the same redaction contract as logs and `context`.

There is no separate readiness entity, no transition-append store, and no `blocked` status in v0. The `CollectionJob` history is the unified run+readiness record.

### Logging

Every self-test invocation (via the service entry point) emits one backend log summary — INFO when runnable, WARNING when not — using the repository's stable site-ID convention, including:

- collector registry key
- top-level readiness status
- count of pass/warn/fail/skip checks
- summary

Per-check detail may be logged at DEBUG. The log is the per-invocation **narrative**; `CollectionJob.self_test` is the queryable **state**. Neither is reconstructed from the other; both are redaction-safe.

### Run Gating

Two gates, different authority:

1. **UI courtesy gate.** Administrivia disables the manual Run button (and renders status) from the latest `CollectionJob.self_test` for that collector — a cheap field read, no live check on the table poll. It stops an operator clicking a doomed run; convenience, not enforcement.
2. **Authoritative phase-1 gate (default-on).** Every `CollectionJob` runs phase-1 self-test in the run-task body before any external work or GRIFT (see [Self-Test As Run Phase 1](#self-test-as-run-phase-1)). Non-runnable ⇒ the job closes `failed` via the standard failure mode; runnable ⇒ a `full` job proceeds to phase 2, a `self_test_only` job closes `complete`. This is the authoritative answer to what `req-tap-cares-collector-self-test-10` previously deferred.

The phase-1 gate is **default-on for every collector** and safe by construction: a collector with no meaningful `self_test()` returns the default `ready` and proceeds unchanged. It is uniform across the manual path and the now-implemented scheduler (`tap_cares/specs/spec-tap-cares-scheduler.md`): the scheduler creates a `full` `CollectionJob` like any other caller, and the phase-1 gate protects scheduled runs where no human is watching a Status column. A misconfigured collector on a schedule therefore produces visible `FAILED` jobs with a clear phase-1 reason — deliberately surfaced, not suppressed. It is a fast-fail filter, **not** a correctness guarantee: a self-test passing then phase 2 failing (e.g. a secret rotated in the intervening seconds) is still possible, so collectors must remain robust in phase 2; a green self-test is not "the run cannot fail".

Whether a high-frequency scheduled fire reuses a recent `CollectionJob.self_test` within a freshness window instead of re-running phase 1 is an explicit scheduler-policy decision, deferred to `spec-tap-cares-scheduler.md`. A per-collector opt-out of the default phase-1 gate is likewise deferred; v0 is default-on with no override.

### Future

- **Tiered self-tests.** A self-test currently means "this collector with this configuration". A future split into tiers — checks that run *before* configuration is resolved (binary present, plugin importable) versus *after* (this configuration's secret valid, this account reachable) — lets the UI distinguish "collector is fundamentally broken" from "this target is misconfigured". Backlog.
- **Per-configuration self-test.** Now specified: `req-tap-cares-runconfig-self-test` in `spec-tap-cares-run-configuration.md`.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-self-test-1 | Synchronous Self-Test Hook | In Development | `CollectorBase` exposes a synchronous no-arg `self_test()` classmethod returning `CollectorSelfTestResult`; concrete collectors override it. Never a Django Task. | Every collector takes `self_test(config)` instead once run configurations are built (`req-tap-cares-runconfig-self-test-1`). |
| req-tap-cares-collector-self-test-2 | Result Stored On CollectionJob | Proposed | The full structured result is written to a dedicated `CollectionJob.self_test` field by the run-task body (sole-writer), distinct from the `results` accumulator and the `PRODUCED_BATCH` edges. No separate readiness entity; `CollectionJob` history is the unified run+readiness store. **Deliberate reversal** of the original "never persisted" position. | |
| req-tap-cares-collector-self-test-3 | Status Vocabulary | In Development | Readiness is one of `ready` / `warning` / `unconfigured` / `misconfigured` / `error`. `blocked` / `unavailable` are not statuses at all; a failed self-test uses the standard failure mode. | |
| req-tap-cares-collector-self-test-4 | Accumulated Checks | In Development | Self-tests accumulate pass/warn/fail/skip instead of bailing at first failure. | |
| req-tap-cares-collector-self-test-5 | Docs References (resolution deferred) | Proposed | Results/checks may carry `CollectorDocRef`s; this is the *emitter* only — refs are emitted now. | Resolution: `specs/spec-docs.md` `req-docs-ref-resolution`; rendering: `tap_web` `req-web-rendering-docref`; both Backlog. |
| req-tap-cares-collector-self-test-6 | Pure Hook, No Side Effects | In Development | `self_test()` itself performs no grid mutation, GRIFT, job/schedule creation, or external writes. Persistence/logging belong to the service entry point. | Read-only external reads allowed. |
| req-tap-cares-collector-self-test-7 | Semi-Live, Bounded | Proposed | Read-only live checks (upstream reachability, STS identity) are allowed and MUST be timeout-bounded per Bounded Latency. | |
| req-tap-cares-collector-self-test-8 | Backend Log Summary | Proposed | Each invocation emits one redaction-safe site-ID log summary (key, status, check counts, summary). | |
| req-tap-cares-collector-self-test-9 | UI Courtesy Gate | Proposed | Administrivia disables manual Run for `unconfigured` / `misconfigured` / `error`; `ready` / `warning` runnable. | Cross-ref `spec-tap-cares-administrivia.md`. |
| req-tap-cares-collector-self-test-10 | Default-On Phase-1 Gate | Proposed | Every `CollectionJob` runs phase-1 self-test before external work/GRIFT; non-runnable ⇒ job ends `FAILED` via the standard failure mode (no `blocked` status), no partial work. Default-on for all collectors; resolves the previously-deferred service guard. | Per-collector opt-out and scheduler per-fire freshness policy deferred to `spec-tap-cares-scheduler.md`. |
| req-tap-cares-collector-self-test-11 | Service Entry Point | Proposed | `tap_cares.services.self_test_collector(collector)` owns registry resolution (`RUNNER_UNAVAILABLE`), exception trapping (`SELF_TEST_EXCEPTION`), stamping, and logging, then returns the result. It does NOT write the grid; the run-task body persists to `CollectionJob.self_test`. Single caller-facing entry point. | |
| req-tap-cares-collector-self-test-12 | Bounded Latency | Proposed | Per-collector declared budget: default ≤ 5s per live check / ~15s aggregate; a collector with unavoidable external-tool cold-start MAY raise it via `CollectorBase.SELF_TEST_{LIVE_CHECK_TIMEOUT,AGGREGATE_DEADLINE}_SECONDS` with documented justification. Timeouts still record explicit non-pass checks, never hang or false-green. | Per-collector budget added 2026-05-17 to support collectors with unavoidable external-tool cold-start. |
| req-tap-cares-collector-self-test-13 | Redaction-Safe Everywhere | Proposed | No secret material in result, checks, `context`, log line, or `CollectionJob.self_test`. | Cross-ref `spec-tap-cares-secrets.md` redaction. |
| req-tap-cares-collector-self-test-14 | Skip Does Not Escalate | Proposed | A `skip` is informational; status derives only from `fail` / `warn`. Skip-only ⇒ `ready`. Implementation `check_skip` / `_derive_status` must align. | |
| req-tap-cares-collector-self-test-15 | v0 Single Ambient Configuration | Deprecated | A self-test means "this collector with this configuration"; v0 has one ambient configuration the collector discovers itself (AWS = the one well-known secret). Per-configuration and tiered (pre-/post-config) self-tests are Backlog. | Superseded by `req-tap-cares-runconfig-self-test`: the configuration is a `RunConfiguration` passed to `self_test(config)`. Tiered self-tests stay Backlog. |
| req-tap-cares-collector-self-test-16 | Run Mode | Proposed | `CollectionJob` carries a run mode: `full` (phase 1 → phase 2 if runnable) or `self_test_only` (phase 1 → stop). A one-off readiness check is a `self_test_only` job; passing ⇒ `complete` ("no collection performed"). | Subsumes the Administrivia Self-test button. |

## Run Collection Entry Point
----
RID: `req-tap-cares-collector-run-collection`

Status: `Proposed`

`run_collection(collector)` is the public callable that the collection system exposes for starting a collection. It is the **scheduler boundary**: callers (the Administrivia HTMX handler for manual runs; the now-implemented scheduler for automated runs) invoke `run_collection` and the collection system owns everything from that point — CollectionJob creation, HAS_COLLECTION_JOB linking, Django Task enqueueing, CollectorConfig assembly, and lifecycle bookkeeping.

#### Signature

```python
def run_collection(
    collector: Collector,
    *,
    run_configuration: RunConfiguration | None = None,  # req-tap-cares-runconfig-selection (Proposed)
    caller_context: CallerContext | None = None,
    manual_run: bool = False,
    manual_run_source: str = "",
) -> CollectionJob:
    """Start a collection run for the given Collector.

    Performs, in order:
    0. Open the one batch that carries this run's own lifecycle writes
       (req-tap-cares-collector-run-collection-10); a caller-supplied batch
       scope is not inherited for them.
    1. Enforce concurrency policy (req-tap-cares-runconfig-concurrency, Proposed).
    2. Create a CollectionJob node via _create_node_internal
       (since CollectionJob is INTERNAL_ONLY), persisting `manual_run` and
       `manual_run_source` on the row.
    3. Create a HAS_COLLECTION_JOB edge from collector.entity to the new job
       via the service-layer create_edge.
    4. Build a CollectorConfig from the collector and job entity IDs.
    5. Enqueue the run_collector Django Task with the JSON-safe IDs —
       collector, job, and the lifecycle batch, which the worker binds so its
       status writes join the batch the kickoff opened.
    6. Return the CollectionJob in its post-enqueue state.

    With ImmediateBackend (v0 default), the returned job will already
    reflect the terminal task outcome. With a worker backend, the job
    will be `running`, with or without `task_started_at`, depending on worker pickup latency.
    """
```

#### Manual run provenance

`caller_context` and manual-run metadata answer different questions:

- `caller_context` captures who or what authority initiated the request (user, system actor, etc.).
- `manual_run` is a boolean that records whether a human explicitly pushed a Run button or otherwise invoked a manual-execution path.
- `manual_run_source` is a short string identifier of the manual surface — e.g. `administrivia.run_button`, `administrivia.collector_detail`, `shell`. Empty when `manual_run` is `false`.

Manual runs (Administrivia run button today; future manual surfaces) call `run_collection(...)` with `manual_run=True` and an appropriate `manual_run_source`. Scheduler-triggered runs leave both at defaults — the scheduler-trigger relationship is the inbound `ScheduleFire --TRIGGERED_JOB--> CollectionJob` edge, which is the canonical scheduler-trigger record. A future API trigger source would extend the same pattern (e.g. an `api_run` flag or an analogous edge from an API trigger node).

Both fields are durable on `CollectionJob`. They are not passed as transient task arguments.

#### Responsibilities and boundaries

`run_collection` owns:

- Opening the run's lifecycle batch, and threading its id to the worker.
- CollectionJob node creation (via `_create_node_internal` since `CollectionJob.INTERNAL_ONLY = True`).
- Persisting `manual_run` / `manual_run_source` on the CollectionJob.
- HAS_COLLECTION_JOB edge creation (via `tap_grid.services.create_edge`).
- Django Task enqueueing.
- Returning the job in its post-enqueue state.

`run_collection` does **not** own:

- Deciding *when* to run — that's the scheduler's job (or the human pressing a Run button).
- Picking which collector — the caller passes a `Collector` instance, and the run configuration when the collector has more than one (`req-tap-cares-runconfig-selection`).
- Anything that happens during `cls(config).run()` execution — that's the task body's job.

#### v0 callers

The intended steady-state caller is the future scheduler subsystem. Until that subsystem exists, the only permitted v0 caller is the Administrivia HTMX panel handler (per `spec-tap-cares-administrivia.md` → `req-tap-cares-administrivia-manual-run`). Direct calls from arbitrary plugin code are not permitted; the path is "create a scheduler trigger" (future) or "use the Administrivia handler" (v0).

**Current Deviation (v0).** The eventual flow is: scheduler creates a `ScheduledCollection` (or run-now trigger) → scheduler calls `run_collection`. The scheduler subsystem is not yet specced or built. In its absence the Administrivia HTMX panel handler calls `run_collection` directly. This deviation is intentional and temporary: the run_collection contract (signature, side effects, sole-writer invariant) does not change when the scheduler lands; only the upstream caller does. Tracked here so future readers see the gap explicitly rather than discovering it by surprise.

#### One run, one lifecycle batch

A collection run's own bookkeeping is one logical unit of work made of several writes: the `CollectionJob` node, its `HAS_COLLECTION_JOB` edge, the enqueue-side `task_result_id` patch, the task-start write, the close, and the `PRODUCED_BATCH` correlation edges. Until this landed, every one of them arrived with no batch of its own, so the service layer minted one per write — **four auto-created batches per run, none of them ever closed** (unified-systems-com/tap#473). At one collector on a ten-minute schedule that is on the order of 210,000 permanently-`open` batches a year, each with a backing `Entity` on the spine, and it destroys the meaning of `status = 'open'`: a batch that says "in flight" about a run that finished months ago.

`run_collection` therefore opens **one** batch before its first grid write and every lifecycle write rides it. This is the collector instance of the same fix `req-tap-cares-scheduler-trigger-provenance-5` made for the scheduler; what is different here is the **task boundary**. Half of the lifecycle writes happen in a Steady Queue worker, in another process, after `run_collection` has returned — so the batch cannot be held in a context manager around one function. Its entity id travels in the task payload (`run_collector(collector_entity_id, collection_job_entity_id, lifecycle_batch_entity_id)`) and is bound on the far side with `acting_as(..., batch_id=...)`, which scopes the worker's ambient writes without threading a `CallerContext` through every call.

Three consequences are deliberate and worth stating plainly, because each is the kind of thing a later reader would otherwise "fix":

- **A caller-supplied batch scope is not inherited for these writes.** The run outlives its caller, so a caller's batch could never be sealed by the thing that actually finishes the work — which is the defect, not the remedy. The scheduler already declines to put the collection run in its fire batch; this is where that becomes mechanism rather than a comment.
- **The imported GRIFT batches stay separate.** `grift_import` builds its own `CallerContext` per batch and ignores the ambient scope, so collected data lands in its own named, sourced, closed batch exactly as before. A run's bookkeeping and a run's *findings* are different units of work and must stay separately queryable.
- **Under `ImmediateBackend` one write lands after the seal.** `ImmediateBackend` executes the whole job inside `.enqueue()`, so the `task_result_id` the enqueue side records can only be known *after* the task — and its seal — have completed. The event is still recorded in the correct batch; `closed_at` marks when the run ended, not an append barrier. Under a worker backend the ordering is the natural one.

#### Sealing, and the batch that is meant to stay open

The batch is sealed on the way out of the task, from observed state rather than from the caller's belief about it: the `CollectionJob` row is re-read, and the batch is closed only if that row is `complete`, or failed carrying the job's own failure text if it is `failed` or `abandoned` — so the batch and the job never disagree about how the run ended. Sealing is fail-soft; a seal that raises is logged at ERROR with the batch id rather than turning a completed collection into a failed task.

**A non-terminal job leaves its batch `open`, on purpose.** A worker pruned mid-run never reaches its close, so the job stays `running` and the batch stays `open` — the same orphan, visible the same way, in two places that agree. Sealing it anyway would assert that the run is over on no evidence, which is precisely the presence-is-not-correctness shape: a `closed` batch that reads as a completed run nobody will look at again. That reconciliation belongs to `unified-systems-com/tap#471`, whose ruling is that terminal state must be level-triggered from observed state by an authority that is **not** the worker (the Kubernetes controller model, SQS visibility timeouts, Temporal heartbeat timeouts). This spec deliberately builds **no second reaper** to race it: two writers of terminal state is how the first one got lost. When #471's reconciler (now the run mop-up, `req-tap-cares-run-collection-job-3`) moves an orphaned job off `running`, it does not yet seal that job's lifecycle batch: that remains open work. Until then, an `open` batch with `source = "tap_cares.collector"` whose `CollectionJob` is non-terminal **is** the interrupted-run signal, and a truer one than a timer-swept `closed`.

The one case `run_collection` does seal itself is a kickoff that never gets off the ground: if a write between opening the batch and registering the enqueue raises, the batch is failed carrying the reason, so an empty `open` batch is never left behind to be mistaken for a run in flight. That covers **both** kickoff paths, which is not the same guard twice: when a caller wraps `run_collection` in its own `transaction.atomic()`, the enqueue is deferred to `on_commit` and runs *after* `run_collection` has returned, with the in-function handler no longer on the stack. An enqueue that raises there is failed by the callback itself.

The seal also refuses a batch that is not demonstrably this job's. The batch id reaches the worker in a task payload beside a separately-supplied job id, and nothing in that pairing is self-evident: a wrong third argument — a future caller, a bug, #471's reconciler — would otherwise hand the seal an unrelated `open` batch, which it would dutifully close under the collector actor's write authorization. Two **derived** facts settle it before any write: the batch's `source` says the collector runtime produced it, and the job's own spine row (`Entity.last_changed_batch_id`, which replaced the typed `CollectionJob.batch_id` with Issue# 1288 - tap) says its writes rode that batch. Either one missing is a refusal logged at ERROR, not a seal — the cheap fail-closed edge laid while the surface is open, rather than a trust assumption about who can enqueue.

That same check runs at the **other** end too, and the ordering is the substance of it: the worker verifies the binding *before* `acting_as(..., batch_id=...)` scopes a single write. Checking only at the seal would refuse to close a foreign batch after this run's status patches and `PRODUCED_BATCH` edges had already been written into it — and since closing is not an append barrier, refusing late does not take them back. A payload that does not verify runs **unscoped**: the collection still happens (a wrong argument must not stop collection, only misfile its bookkeeping), the lifecycle writes fall back to batches of their own, each labelled `Collection run (unscoped): job …` through the worker's bound context (`req-grid-service-batch-label-required`), and the ERROR names both sides. One derivation (`_is_lifecycle_batch_of`), two call sites, no second copy of the rule.

#### Concurrency

`run_collection` is the authoritative point for collector concurrency enforcement (`req-tap-cares-runconfig-concurrency`, which supersedes `req-tap-cares-collector-concurrency`). When it lands, the guard fires here, at kickoff, under the configuration row lock: an admitted request creates its job, which is the reservation, and enqueues its task in that same transaction, not in `on_commit`, so job and task commit together or not at all (owner ruling 2026-11-27; this replaces the deferred-enqueue path described under Sealing, and the run mop-up also closes a job its task never started, stranded without a live task); a refused request is recorded as a closed job marked `overlap_refused` naming the blocking job, and enqueues nothing (two-phase admission). Manual UI triggers, scheduler triggers, and future API triggers all converge on `run_collection` and therefore share one concurrency contract.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-run-collection-1 | Public Entry Point | Proposed | `run_collection(collector, *, caller_context=None, manual_run=False, manual_run_source="") -> CollectionJob` is the sole public callable for starting a collection. | Replaces the v0 internal `enqueue_collection` name. Gains `run_configuration` under `req-tap-cares-runconfig-selection-2`. |
| req-tap-cares-collector-run-collection-2 | Service-Layer Routing | Proposed | All grid mutations performed by `run_collection` (CollectionJob create, HAS_COLLECTION_JOB create) route through the service layer or the trusted-internal create helper. No direct ORM writes for grid-managed types. | |
| req-tap-cares-collector-run-collection-3 | CollectionJob Internal Create | Proposed | `run_collection` is the sole legal creator of CollectionJob rows, using `_create_node_internal` (since CollectionJob is INTERNAL_ONLY). | |
| req-tap-cares-collector-run-collection-4 | Edge Through Service Layer | Proposed | The HAS_COLLECTION_JOB edge is created via `tap_grid.services.create_edge`. | |
| req-tap-cares-collector-run-collection-5 | Concurrency Chokepoint | Proposed | `run_collection` is where the future concurrency guard (`req-tap-cares-collector-concurrency`) fires; manual, scheduled, and future API triggers all share it. | The guard is now `req-tap-cares-runconfig-concurrency`'s two-phase admission. |
| req-tap-cares-collector-run-collection-6 | Scheduler Is Caller, Not Owner | Proposed | The future scheduler subsystem invokes `run_collection`; it does not reach behind it to create CollectionJobs or enqueue tasks directly. | |
| req-tap-cares-collector-run-collection-7 | Administrivia Caller Permitted In v0 | Proposed | The Administrivia HTMX panel handler is the permitted v0 caller. The path migrates to scheduler-mediated triggering when the scheduler spec lands; `run_collection`'s contract does not change. | See `spec-tap-cares-administrivia.md` `req-tap-cares-administrivia-manual-run`. |
| req-tap-cares-collector-run-collection-8 | Post-Enqueue Return | Proposed | The function returns the CollectionJob in its post-enqueue state. Under ImmediateBackend the job reflects terminal status; under worker backends it is `running`, with `task_started_at` empty until its task starts it. | |
| req-tap-cares-collector-run-collection-9 | Manual Run Provenance | Implemented | `run_collection` persists `manual_run` and `manual_run_source` on the created CollectionJob. Scheduler-triggered runs leave both at defaults; the inbound `TRIGGERED_JOB` edge from `ScheduleFire` is the canonical scheduler record. | See `spec-tap-cares-scheduler.md` `req-tap-cares-scheduler-trigger-provenance`. |
| req-tap-cares-collector-run-collection-10 | One Run One Lifecycle Batch | Implemented | Every write of a collection run's own bookkeeping — the `CollectionJob` node, its `HAS_COLLECTION_JOB` edge, the `task_result_id` patch, the status transitions, and the `PRODUCED_BATCH` edges — shares one batch, named `Collection job lifecycle: …` with `source = "tap_cares.collector"`. A caller-supplied batch scope is not inherited. | Was four auto-created batches per run. `LIFECYCLE_BATCH_SOURCE`. |
| req-tap-cares-collector-run-collection-11 | Sealed When The Job Is Terminal | Implemented | The lifecycle batch is closed when the job reaches `complete`, or failed carrying the job's own failure text when it reaches `failed` or `abandoned`, sealed from the re-read job row rather than from the caller's belief. Sealing is fail-soft and logged at ERROR when it fails. | The batch and the job never disagree about how the run ended. |
| req-tap-cares-collector-run-collection-12 | A Non-Terminal Job Keeps Its Batch Open | Implemented | A job that never reaches a terminal status leaves its lifecycle batch `open`. No reaper is built here; an `open` `tap_cares.collector` batch whose `CollectionJob` is non-terminal is the interrupted-run signal, and `unified-systems-com/tap#471`'s reconciliation seals it from the same authority that moves the job off `running` (the run mop-up since `req-tap-cares-run-collection-job-3`). | Deliberate non-behavior. Two writers of terminal state is how the first one got lost. |
| req-tap-cares-collector-run-collection-13 | No Empty Batch From A Failed Kickoff | In Development | If any write between opening the lifecycle batch and enqueuing the task raises, or the enqueue itself raises, the kickoff's transaction rolls back and leaves no lifecycle batch, no job and no task; the original error is raised. | Two-phase admission makes the kickoff one transaction (`req-tap-cares-runconfig-concurrency-11`); the earlier fail-the-batch handler and its deferred `on_commit` path are gone. |
| req-tap-cares-collector-run-collection-14 | The Batch Id Crosses The Task Boundary | Implemented | `run_collector` takes the lifecycle batch entity id as a third task argument and binds it via `acting_as(..., batch_id=...)`, so the worker-side status writes join the batch the kickoff opened. An empty value is accepted so a task enqueued before this change can still drain. | A context manager cannot span enqueue → worker → terminal. |
| req-tap-cares-collector-run-collection-15 | Imported GRIFT Batches Stay Separate | Implemented | The batches the collector imports are unaffected: `grift_import` scopes each to its own `CallerContext` and ignores the ambient lifecycle scope, so collected data keeps its own named, sourced, closed batch. | A run's bookkeeping and a run's findings are different units of work. |
| req-tap-cares-collector-run-collection-16 | A Foreign Batch Is Refused At Both Ends | Implemented | The batch's `source` must be `"tap_cares.collector"` and the job's spine row must name that batch as the last to change it (`last_changed_batch_id`, which replaced the typed `batch_id`, Issue# 1288 - tap). Verified by the worker BEFORE the batch scopes any write — an unverified payload runs unscoped rather than writing into a batch it does not own — and again by the seal before closing. Either mismatch is refused and logged at ERROR. | The id arrives in a task payload next to a separately-supplied job id. Checking only at the seal refuses to close a batch this run has already written into, and closing is not an append barrier. `_is_lifecycle_batch_of`. |

## Collector Task Execution
----
RID: `req-tap-cares-collector-task-execution`

Status: `Refactoring`

Collector execution uses Django's Tasks API as the v0 execution contract.

The `run_collector` Django Task is enqueued **only** by `run_collection` (see [Run Collection Entry Point](#run-collection-entry-point)). No other code path in `tap_cares` or in plugins is permitted to call `run_collector.enqueue(...)` directly. The `run_collection` entry point is the chokepoint that owns CollectionJob creation and HAS_COLLECTION_JOB linking before the task is dispatched; bypassing it would create a CollectionJob-less task that has nowhere to record its lifecycle.

A task worker process executes the task outside the request-response lifecycle. The task resolves the on-grid `Collector`, resolves the registered collector class from `collector_registry`, builds `CollectorConfig`, instantiates the class, and calls `run()`. The task body owns CollectionJob lifecycle transitions — `task_started_at` at task start, the conditional close to `complete` or `failed` at task end (see `req-tap-cares-collector-job-sole-writer`).

The Django Task receives only JSON-safe identifiers and execution data. v0 expected task inputs include:

- `collector_entity_id`
- `collection_job_entity_id`

The exact task payload may evolve when future collector-specific configuration is introduced, but task arguments must remain JSON-safe. Task execution should not receive live model instances or arbitrary Python objects from the web process.

This requirement follows the standard Django Tasks shape: Django provides task definition, queuing, validation, and task-result plumbing; a worker process provides actual background execution. v0 does not introduce a second collector subprocess underneath the Django task worker.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-task-execution-1 | Django Tasks API | Implemented | Collector execution is enqueued through Django's Tasks API. | `tap_cares.tasks.run_collector` is decorated with `@django.tasks.task(takes_context=True)`. |
| req-tap-cares-collector-task-execution-2 | Worker Process Boundary | Implemented | Collector `run()` executes in a task worker process rather than the web request process. | v0 uses `django.tasks.backends.immediate.ImmediateBackend` (synchronous for dev/test); switching to a worker backend changes only `TASKS["default"]["BACKEND"]`. |
| req-tap-cares-collector-task-execution-3 | JSON-Safe Task Args | Implemented | Collector task arguments are JSON-serializable and initially limited to identifiers such as collector and job entity IDs. | `run_collector(context, collector_entity_id: str, collection_job_entity_id: str)`. |
| req-tap-cares-collector-task-execution-4 | Resolve In Worker | Implemented | The worker resolves Collector state and collector class registration after task execution begins. | Inside `run_collector`: looks up Collector + CollectionJob via service-layer reads (or ORM for INTERNAL_ONLY types), then calls `get_collector(registry_key)`. |
| req-tap-cares-collector-task-execution-5 | No Nested Subprocess In v0 | Implemented | v0 does not require the task worker to spawn a second collector subprocess. | |
| req-tap-cares-collector-task-execution-6 | Enqueue Only Via run_collection | Proposed | `run_collector.enqueue(...)` is called only from `run_collection`. No other code path in `tap_cares` or in plugins enqueues the task directly. | Enforced by convention; bypassing `run_collection` would produce a CollectionJob-less task with no lifecycle record. |

## Collector Read Boundary
----
RID: `req-tap-cares-collector-read-boundary`

Status: `Refactoring`

Collector modules must not mutate TAP graph state through arbitrary write paths, and must not mutate `CollectionJob` at all.

Collectors gather data and perform collector-specific interpretation. The `run_collection` entry point and the `run_collector` task body own grid writes for job state, status, and accumulated outputs (see `req-tap-cares-collector-job-sole-writer`). Collector modules may read TAP state only through approved search/read surfaces.

The initial read path should favor TAP search APIs and service-layer read operations. This keeps collector reads aligned with future authorization, dimensions, and security policy work.

For collection results, the approved mutation path is the GRIFT import surface defined in [Collector GRIFT Import Surface](#collector-grift-import-surface). This is an explicit carve-out: collector modules may cause grid mutation by submitting a GRIFT batch through the approved import path — that submission writes Batch + entity rows to the grid through `grift_import`, but it does **not** write to the calling `CollectionJob`. References to the produced batches accumulate on the collector instance; at terminal state the task body links each produced `Batch` to the `CollectionJob` with a `PRODUCED_BATCH` edge (`tap_grid/specs/spec-grid-edge.md` `req-grid-edge-produced-batch`), not by `self.submit_grift(...)` itself and not via an embedded batch-ID field.

Collector modules should not import TAP models, call generic write services, call `write_batch()` directly, or otherwise bypass GRIFT import semantics. They must not mutate `CollectionJob` even through the helpers' previous signatures — the new helpers do not accept a `job` parameter and the helpers cannot reach a CollectionJob without one.

Because v0 collector code still runs as Python inside a Django task worker process, this requirement is initially a contract and design constraint rather than a full sandbox. Stronger enforcement is tracked in [Strict Collector Isolation](#strict-collector-isolation).

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-read-boundary-1 | No Mutation Outside GRIFT | Implemented | Collector modules are prohibited by contract from directly creating, updating, or deleting TAP-managed nodes or edges outside the approved GRIFT import surface. | GRIFT import is the explicit exception (`CollectorBase.submit_grift`). |
| req-tap-cares-collector-read-boundary-2 | Approved Read Surfaces | Implemented | Collector modules read TAP state through approved search/read surfaces rather than ad hoc ORM access. | Contract; not enforced at runtime in v0 (see -5). |
| req-tap-cares-collector-read-boundary-3 | Runtime Owns Job Writes | Proposed | `run_collection` and the `run_collector` task body are the sole writers of `CollectionJob` rows. Collector modules cannot reach a CollectionJob through the helpers; collector results accumulate on the collector instance and are persisted by the task body. | See `req-tap-cares-collector-job-sole-writer`. |
| req-tap-cares-collector-read-boundary-4 | Future Auth Alignment | Implemented | Collector read design must remain compatible with future authorization and dimension-scoped security. | |
| req-tap-cares-collector-read-boundary-5 | Enforcement Gap Named | Implemented | The spec explicitly recognizes that v0 in-process Python cannot fully sandbox collector code. | |

## Collector GRIFT Import Surface
----
RID: `req-tap-cares-collector-grift-import`

Status: `Refactoring`

Collector result mutations must route through TAP's GRIFT import surface.

GRIFT import is the top-most exposed grid ingestion affordance for batch-shaped interchange. It sits above the lower-level service batch plumbing: the importer validates the GRIFT document, applies GRIFT batch identity and ordering rules, decides create-versus-replace behavior, handles importer diagnostics, and then executes the resulting service-layer write batch.

In v0, collector instances submit collected results through `CollectorBase.submit_grift(document)` — a method on the collector base class that calls the in-process `grift_import()` and accumulates the resulting batch IDs on the collector instance. The collector contract treats GRIFT import as the approved result submission boundary. Collector modules must not call lower-level mutation primitives such as `write_batch()`, node/edge write helpers, direct ORM saves, or direct `Entity` updates.

#### Batch identity, naming, and correlation

Every batch a collector submits MUST carry a meaningful, collector-set `name` and `description` on the GRIFT batch envelope — neither left blank nor auto-derived. The name should identify the producing collector and what was collected (e.g. `aws vpc-subnet — acct 1234…`); the description should give an operator enough context to understand the batch without opening it. `Batch.name` is required on replace (`Batch.REPLACE_REQUIRED`); TAP does not invent a good one, so the collector owns it.

`submit_grift` takes `(self, document)`, calls in-process `grift_import()`, and accumulates a reference to each resulting batch — its `batch_entity_id` and its `disposition` (`imported` or `skipped`) — on the collector instance. It does not take or mutate `CollectionJob`:

```python
# In CollectorBase
def submit_grift(self, document) -> GriftImportResult:
    result = grift_import(document, ...)
    self._produced_batches.extend(
        (b.batch_entity_id, "imported") for b in result.imported_batches if b.landed
    )
    self._produced_batches.extend(
        (b.batch_entity_id, "skipped") for b in result.skipped_batches
    )
    return result
```

`self._produced_batches` is an instance-level accumulator (attribute name is an implementation detail). At terminal state the task body — the sole `CollectionJob` writer — creates one `CollectionJob --PRODUCED_BATCH--> Batch` edge per accumulated batch via the canonical `create_edge()` service path, stamping `disposition` on each edge. This mirrors how `run_collection` creates the `Collector --HAS_COLLECTION_JOB--> CollectionJob` edge. There is **no `CollectionJob.grift_batches` field**: produced batches are a graph relationship (`tap_grid/specs/spec-grid-edge.md` `req-grid-edge-produced-batch`), traversable rather than embedded.

#### Rejection contract (abort-by-default)

GRIFT validates and applies each batch **atomically**: one hard error
anywhere in a batch (a duplicate `entity_id`, a schema violation) rejects
the *entire* batch — nothing in it lands. A batch rejected before it runs
appears in **neither** `result.imported_batches` **nor**
`result.skipped_batches`; it exists only as entries in `result.errors`
(`result.counts.batches_imported == 0`). A batch rejected *while it runs*
(a write that fails and rolls back, or a `--sweep-strict` abort) keeps an
entry in `result.imported_batches` for reporting, with `landed` false.
Only a batch that landed is claimed as `imported`: nothing of a rolled-back
batch exists to link to (`req-tap-cares-collector-grift-import-13`; a
tenable run on 2026-12-03 recorded both `GRIFT_BATCH_REJECTED` and a
`PRODUCED_BATCH_LINK_FAILED` claiming its rolled-back batch as imported). Because the accumulator above
only mirrors imported/skipped, a rejected batch is otherwise *invisible*
to the collector: zero produced batches, zero collector errors, a run
that reports success — silent total data loss. This was a real defect
(observed 2026-05-19: a duplicate edge rejected an entire AWS collection;
caught only by luck of a baseline). GRIFT upload is the defining
collector operation, so the safe behavior must be the **default**, not
opt-in per collector.

Therefore `submit_grift` takes `on_rejection: Literal["abort","return"]
= "abort"`:

- **`"abort"` (default).** If `result.errors` is non-empty, `submit_grift`
  records one structured error — code `GRIFT_BATCH_REJECTED`, a
  base-class log-site token, `message_data` carrying `error_count` and
  `batches_imported`, message naming the first few `code: message`
  issues — onto the run's report as a core diagnostic, then raises
  `GriftRejectedError` (a `CollectorBase`-level exception). The
  `run_collector` task body already turns a raised collector exception
  into the standard `FAILED` terminal patch (`req-tap-cares-collector-
  failure-mode`); no per-collector code is required. The error contract
  is **uniform across every collector** — one code, one shape, one token
  — because it lives in the base, not in N hand-copied guards that drift.
- **`"return"` (explicit opt-out).** `submit_grift` returns the
  `GriftImportResult` unraised; the caller takes ownership of
  `result.errors`. This is for a multi-batch collector that wants
  partial-success semantics (GRIFT rejects per *batch*, so a 10-batch
  document can have 9 good + 1 rejected; aborting the run would discard
  the 9). It must be typed on purpose — the footgun is the opt-in, never
  the default.

```python
# On CollectionContext (tap_cares/run_context.py), since tap#1447 step 3
def submit_grift(
    self, document, *, on_rejection="abort", ...
) -> GriftImportResult:
    result = grift_import(document, ...)
    self.produced_batches.extend(...)         # imported + skipped, as above
    if result.errors and on_rejection == "abort":
        self.report.core("error", _SITE_GRIFT_REJECTED, "GRIFT_BATCH_REJECTED",
                         "...nothing landed: <issues>", message_data={...})
        raise GriftRejectedError(...)
    return result
```

**Eyes-open rollout (non-negotiable).** Flipping the default to `abort`
will turn any *currently green-but-silently-rejecting* collector run
**red** — correctly: it surfaces pre-existing silent data loss, it does
not create it. When this lands, every existing collector (notably the
KSI collector, which predates the packaging convention —
`req-tap-cares-collector-packaging`) is run once; anything that goes red
was already broken and is reconciled deliberately, not treated as a
regression. Same discipline as the gate reconciliation: surfacing latent
silent failure is the goal, a surprise is not.

This **supersedes** the interim AGENTS Core Rule ("any `submit_grift`
caller must check `result.errors` and fail loud") and the per-collector
`GRIFT_BATCH_REJECTED` guard shipped in the `aws_core` boto3 collector —
once the base owns this, that guard is deleted (it collapses upward; one
source of truth). The aws_core guard was the proof-of-concept that
retires itself.

#### Job correlation

"Which batches did this run produce" is answered by traversing `CollectionJob --PRODUCED_BATCH--> Batch`, filtering the `disposition` edge property for imported vs skipped. A run that submitted nothing has no such edges. A failed run has edges only for batches actually produced before the failure — the task body creates edges from the same accumulator regardless of terminal status, so partial progress stays visible.

Future strict isolation may replace the in-process call with a TAP API result-submission endpoint. That endpoint preserves the same contract: collector code submits GRIFT with a named, described batch; TAP validates, authorizes, imports, records provenance via `PRODUCED_BATCH`, and returns structured import results.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-grift-import-1 | GRIFT Is Result Boundary | Implemented | Collector result mutations route through GRIFT import rather than ad hoc grid writes. | `CollectorBase.submit_grift` wraps `grift_import()`. |
| req-tap-cares-collector-grift-import-2 | v0 In-Process Import Allowed | Implemented | v0 collector execution uses in-process `grift_import()` through `CollectorBase.submit_grift`. | |
| req-tap-cares-collector-grift-import-3 | No Raw write_batch | Implemented | Collector modules do not call `write_batch()` or lower-level node/edge mutation helpers directly. | Contract; not enforced at runtime in v0. |
| req-tap-cares-collector-grift-import-4 | Method On CollectorBase | Implemented | `submit_grift` is a method on `CollectorBase` taking `(self, document)` rather than a free helper taking `(job, document)`. It does not receive or mutate `CollectionJob`. | Removes the v0-pre-refactor multi-writer pattern. |
| req-tap-cares-collector-grift-import-5 | Instance-Level Accumulator | Implemented | Each produced batch's `(batch_entity_id, disposition)` accumulates on the collector instance during the run. No mid-run `CollectionJob` writes. | `CollectorBase._produced_batches`; `submit_grift` extends it. |
| req-tap-cares-collector-grift-import-6 | PRODUCED_BATCH Correlation | Implemented | Just before its terminal write, the task body links each accumulated batch to the job with one `CollectionJob --PRODUCED_BATCH--> Batch` edge, with `disposition` ∈ {`imported`,`skipped`}, following `req-grid-edge-produced-batch-claims`. There is no `CollectionJob.grift_batches` field. | Cross-ref `req-grid-edge-produced-batch`. `tap_cares.tasks._link_produced_batches`, called from both terminal paths. |
| req-tap-cares-collector-grift-import-8 | Collector Names Each Batch | Proposed | Every batch a collector submits carries a meaningful collector-set `name` and `description` on the GRIFT batch envelope; neither is left blank or auto-derived. | `Batch.name` is required on replace; TAP does not invent it. |
| req-tap-cares-collector-grift-import-7 | Future API Compatible | Implemented | The v0 contract remains compatible with replacing in-process import with an API-based GRIFT submission surface under strict isolation. | `submit_grift` takes a document and returns a `GriftImportResult`; replacing the in-process call with an API round trip changes only the helper internals. |
| req-tap-cares-collector-grift-import-9 | Abort On Rejection By Default | In Development | `submit_grift(..., on_rejection="abort")` is the default: a non-empty `result.errors` ⇒ `record_error("GRIFT_BATCH_REJECTED", …)` + `raise GriftRejectedError`. The defining collector operation is safe by default; no per-collector guard required. | Supersedes the interim AGENTS rule + the aws_core per-collector guard. |
| req-tap-cares-collector-grift-import-10 | Explicit Partial-Success Opt-Out | In Development | `on_rejection="return"` returns the `GriftImportResult` unraised for multi-batch collectors that own `result.errors` and want partial-success. The unsafe path is opt-in, never the default. | GRIFT rejects per batch, so multi-batch docs can partially succeed. |
| req-tap-cares-collector-grift-import-11 | Uniform Base-Owned Error Contract | In Development | The structured error (code `GRIFT_BATCH_REJECTED`, `message_data` shape, base-class log-site token) and `GriftRejectedError` live on `CollectorBase`, identical for every collector. The task body's existing failure-mode handling turns the raise into the standard `FAILED` patch. | One source of truth vs. N drifting copies. |
| req-tap-cares-collector-grift-import-13 | Only Landed Batches Are Claimed | Implemented | `submit_grift` claims `imported` only for a batch whose `landed` is true (`GriftImportedBatch.landed`, the same test the import's own `batches_imported` count uses). A batch the import executed and rolled back is never claimed, so the close never tries to link it and the report never calls it imported. Its skip events, which rolled back with it, are not reported either. | tenable job 28, 2026-12-03. |
| req-tap-cares-collector-grift-import-12 | Eyes-Open Existing-Collector Rollout | In Development | When the `abort` default lands, every existing collector (notably KSI, `req-tap-cares-collector-packaging`) is run once; any newly-red run was already silently rejecting and is reconciled deliberately, not treated as a regression. | Surfacing latent silent data loss is the goal. |

## Parallel Work In A Run
----
RID: `req-tap-cares-collector-parallel`

Status: `In Development`

Built so far (Issue# 1588 - tap):
- the call, inline and on worker processes, with its outcomes, rejection, lazy input and the fold in input order (rules 1, 4, 5, 6, 7, 8 and 10; of rule 2, the lazy input, the bound on what is in flight and the stop on a rejection under `abort`; of rule 3, that no way out of the call passes a document that is still writing, for every stop but a worker death; and the run's count of rows written, raised once for each batch in its own transaction, in whichever process commits it, rule 8);
- the two declarations it needs (rule 11);
- admission, which counts a run's declared workers against the instance's total (rule 20).

Not built yet, and nothing above may be read as covering it:
- **A worker death** (rules 3 and 9). The call does not yet end a dead worker's backend or resolve the documents that lost their worker as `committed_unreported`, `skipped` or `crashed`, and a worker does not yet report its backend before it writes. Until it does, a worker death ends the call with the executor's own `BrokenProcessPool`. It carries the outcomes of the documents whose results reached the run, with the stop reason `worker_death`; a document that lost its worker gets no outcome, because whether its batch landed is not known. The broken pool is not reused: the run's next call starts a fresh one (Q148a).
- **Workers that outlive their run.** The pool is ended when the run's code returns or raises. If the queue worker that runs the run is itself killed hard (`kill -9`, an out-of-memory kill, a container stopped without its grace period), nothing ends the pool: its worker processes can go on importing the documents they hold, as the run's actor, and admission no longer counts them, because it counts job rows and the mop-up will close that job. Core does not yet record a worker's backend or terminate it (rule 9), so nothing ends them but their own document finishing. A batch such a worker commits is a whole batch of the run (rule 6), and it carries the run's stamp. This is accepted until the worker-death work lands (maintainer ruling, make-it-fast Q185b, 2026-12-05). The feature is off until an instance sets its total and a component and a configuration both declare it.
- **The run's deadline and a cancelled run** (the last two stops of rule 2, and rule 9). The call does not check either between documents, at any worker count, and terminates no worker.
- **The run's job in the batch stamp** (rule 3, `req-tap-cares-runconfig-traceability-7`), which the worker-death check reads.
- **The harness check** of rules 14 to 19 (`req-tap-cares-collector-parallel-9`).

**Any component that imports, not only a collector.** The call is on the run context every kind of component is given (`RunContext.submit_grift_batches`). A context supplies three things to it: the declared workers, the import of one document as its own kind (its actor, scopes and batch stamp), and the recording of a rejection. The collection context supplies them today. The action context will supply its own when it is built, so an action's batches carry the action's identity and never a collector's; until then an action that calls it is refused, as is any kind that imports no GRIFT. Where the rules below say "collector" for the actor and scopes a worker enters, read the run's own: the context supplies them. The requirement stays in this spec because the collector is its first consumer. Emitters keep their own threads (Q144c). Ruled by George, make-it-fast, 2026-12-05.

A run has two kinds of work that can go in parallel. It **fetches** from a vendor, and it **imports** what it fetched into the grid. They need different tools, and they have different owners.

Fetch waits on the network and on the vendor's limits. Threads suit it, and the plugin owns it, because the plugin owns its transport: core ships no transports (ruled 2026-11-25; stated in `specs/spec-tap-deploy-aws.md`).

Import is mostly Python running on the CPU. Measured on a synthetic tenable run (make-it-fast T22, 2026-12-04):
- 7.7 ms per envelope, linear in batch size;
- about 60% Python CPU and 40% database round trips;
- about 11.5 SQL statements per envelope;
- about 300 MB resident per Django process.

On the standard build of Python 3.14, threads cannot run Python on more than one core, so threads would overlap only the database waiting. Import therefore runs on worker processes, and core owns them. Core keeps the executor private, so a later move to threads on a free-threaded build changes no plugin.

The run context (`ctx.report`, the produced batches, `confirm_account`, `collector_derivation_scope`) is not safe for concurrent callers. About 25 context variables carry the actor, the write scope and derivation trust, and a new thread on a standard build does not inherit them. So a plugin never calls the grid from a thread or process it made. Parallel import goes through the one call below.

Ruled by George, make-it-fast Q143, Q144 and Q145, 2026-12-04, after review by the tenable, anchore and qualys sessions. Four points the first text left open were ruled the same day (make-it-fast Q148a to Q148d) and are cited in the rules they settle. The design was checked against how 16 other systems parallelize ingestion (dlt, Celery, Dagster, Airflow, Prefect, Temporal, Airbyte, CloudQuery, Steampipe, the OpenTelemetry Collector, Logstash and others): fetch on threads in the connector, CPU work on a process pool, the platform owning the executor and the budget. The lessons they learned the hard way are cited in the rules they shaped.

### The core call

```python
results = ctx.submit_grift_batches(documents, on_rejection="return" | "abort")
# documents: an iterable of single-batch GRIFT documents the caller declares independent
# results:  one GriftBatchOutcome per document core took from the iterable, in input order
```

`on_rejection` has no default. The result is a sequence of `GriftBatchOutcome` (`index`, `disposition`, `batch_entity_id`, `result`, `errors`) that also says whether the call stopped early and why (`stopped_early`, `stop_reason`), and offers the two-part gate of rule 3 as `all_landed`. A document that is not exactly one batch, or whose batch names no entity id, is refused before anything of it is imported (`ParallelImportRefused`, carrying the outcomes of the documents already imported): core never splits a document. That is a malformed call, not a rejected import. It ends the call under either `on_rejection`, the malformed document gets no outcome, no later document is taken, and the outcomes it carries give the stop reason `malformed_document`, never `rejection`. An error the iterable itself raises while core asks it for the next document is the component's own and propagates unchanged. It carries the outcomes of the documents already imported as `submit_grift_batches_outcomes`, with the stop reason `iterable_error`, so a generator that fetches as it goes cannot lose track of what landed. An exception from the import of a document, which a rejection never is, is treated the same way with the stop reason `import_error`: it propagates unchanged and carries the outcomes of the documents before it, and the document it struck gets no outcome, because whether its batch landed cannot be told from an exception. On worker processes more than one document can give the call a reason to stop before the drain ends: one is rejected under `abort` while the import of another raises. What the call then raises is decided by input order, never by which import finished first: the reason of the earliest document that gives one, which is the one a single worker would have met. A malformed document counts at its own position and an error of the iterable at the position it was asked for. A worker death comes last (rule 2). Whatever is raised carries the outcome of every document whose result reached the run, and under `abort` every rejected document's `GRIFT_BATCH_REJECTED` diagnostic is recorded, in input order (PR# 1715 - tap, Codex). Attaching the outcomes never replaces the original error: an exception type that accepts neither the attribute nor a note escapes as itself, without them (PR# 1694 - tap, Codex and Grok).

1. **One call is one phase.**
   - Every document in a call is independent of every other: no document's refs or key endpoints depend on another document in the same call.
   - Independent also means that no two documents in a call write the same object (Q148c). This is the component's declaration. Core does not check it, as it does not infer the rest of independence. Rules 4 and 6 say what a component that breaks it gets: two changes to an object that exists are serialised, and two creations of the same new object are not, so one of the two documents is rejected.
   - Ordered work is separate calls, in the plugin's order. For example: inventory, then shared reference records, then independent slices, then the run node or seal.
   - Core never splits a document, never infers independence, and never learns what a slice means. A batch split that carries a dependency stays in separate calls. An example is node batches followed by edge batches that name those nodes by key.
2. **Lazy input, bounded in flight.**
   - `documents` is consumed lazily. Core takes the next document only when a worker is free, so at most one document per worker is in flight and the parent never holds the whole run.
   - The window is derived from the worker count, so it is not a further setting.
   - A document is the component's until core takes it, and core's from then on. With more than one worker the pool serialises a document later than it is handed over, on another thread, after core has advanced the iterable again. A component may reuse one mutable document for the next, or change it from a thread of its own. So when core takes a document that is an object, it takes its own copy at once and reads the batch id from that copy: the worker imports the document as it was when it was yielded, and the outcome names the batch that copy carries (PR# 1715 - tap, Codex). A document given as JSON text is parsed into an object nobody else holds, and needs no copy. A document that cannot be copied is refused as a malformed call, like one that is not one batch, with the cause chained. The cost is one more copy in memory of each document in flight, so at most one per worker at a time; no size limit goes with it. With one worker nothing is in flight when the iterable is advanced, and no copy is taken.
   - When a call stops early, core stops advancing the iterable (Q148b). A call stops early on a rejection under `abort` (rule 5), a worker death (rule 3), the run's deadline or a cancelled run (rule 9). Core does not drain the rest to count it: advancing a generator can fetch or build documents, for nothing. A document core never took gets no outcome.
   - A call that stops early says so, and why. Under `abort` that is the `GriftRejectedError`, raised once every document core took has an outcome, provided no cancel or deadline arrived first. The drain may have finished, or a worker death may have cut it short (below). A cancelled run raises `RunCancelled` and a run past its deadline raises `RunClosed`, each carrying the outcomes of the documents core took (`req-tap-cares-cancel-parallel-import`), whether or not a rejection was draining at the time (rule 9). So a caller reads partial outcomes from whichever of the three exceptions it catches. After a worker death with no rejection under `abort`, the call returns and its result states it. A worker death while an `abort` is draining does not change what the caller gets: the call still raises `GriftRejectedError` (Q157a), and the outcomes it carries show the death as `crashed`, `committed_unreported` or `skipped`. So the order is: a cancel or the deadline first, then a rejection under `abort`, then a worker death. A caller never has to infer an early stop from the number of outcomes, which it cannot do for a generator.
3. **The call returns only when nothing is in flight.**
   - That holds for every way out of the call, not only the ones this rule names. Between dispatching one document and folding the results, core reads and copies the next document, asks the context to describe the run for the worker, and hands the document to the pool. Each of those can raise, and so can the iterable, and the call's own thread can be interrupted while it waits. None of them is a way out past a document that is still writing: whatever is raised only ends the taking of documents, and the call then makes the same wait and the same fold as for any other stop. The error raised is the one that struck, unchanged, and it carries the outcomes: the documents that were in flight have their real outcome and are accounted on the run, and a document core had taken and not sent is `not_attempted`. An interrupt that arrives during that wait is kept and the wait resumes; the first error to strike the call is the one raised. A context that cannot describe the run, a pool that refuses a document and an interrupt are reported as `import_error`; a document that cannot be read or copied as `malformed_document` (PR# 1715 - tap, Codex).
   - Every document core took from the iterable gets an outcome, in input order:
     - `committed`, with its `GriftImportResult`;
     - `committed_unreported`: the worker died, and its batch is in the grid (see below);
     - `skipped`: the batch was already in the grid, so the import wrote nothing;
     - `rejected`, with its errors;
     - `crashed`: the worker died, and its batch is not in the grid;
     - `not_attempted`: core took the document and the call stopped before dispatching it.
   - A worker can die after its commit and before it reports. So when a worker dies, core first makes sure its database session has ended (rule 9), and only then checks the grid for the document that worker held, by its batch entity id. Checking earlier could race a commit still in progress.
   - That check proves something only for a batch that was not already in the grid. So before core dispatches a document, it reads whether the document's batch entity id is already present. A document whose batch was already present is the existing `skipped` disposition (`req-tap-cares-collector-grift-import-6`). If its worker dies, it is reported `skipped`, because an import of an existing batch writes nothing.
   - A batch that was absent at dispatch and present after the worker's session ended was committed in that window. Core reads who committed it from the batch itself. Every batch a run imports carries the run's job in its stamp, `metadata.job` (`req-tap-cares-runconfig-traceability-7`, Q148d), written in the import's own transaction. So it is there exactly when the batch is. The stamp is attribution among honest writers, for crash recovery and for debugging. It is not a defence against a writer that forges or later rewrites it: plugins inside one TAP are trusted not to, and history shows a change (maintainer, regscale Q150, 2026-11-29: no anti-forgery between plugins).
     - The stamp names this run's job: this submission committed it. It is reported `committed_unreported`.
     - The stamp names another job, or the batch has no job stamp: another writer committed that batch id in the window, and this submission wrote nothing. It is reported `skipped`, and the outcome carries the job the stamp names, or that it names none. Core claims nothing for it.
   - The overlap flags never promised that no other writer submits the same id: a component may declare overlap, and they say nothing about a writer that is not a run. The stamp is what tells the cases apart. `req-grid-edge-produced-batch-claims-4` stays the backstop behind it: at most one job holds an `imported` claim to a batch, and a second claim is refused and recorded on the job as `PRODUCED_BATCH_CONFLICT`.
   - The `GriftImportResult` died with the worker and core does not invent one. For a `committed_unreported` document, core claims the batch `imported`, since a batch row that exists and names this job has landed (`req-tap-cares-collector-grift-import-13`). A caller gating a later phase counts `committed` and `committed_unreported` alike, and only for a call that did not stop early (below).
   - A document that was in flight when another was rejected reports its real outcome. So counts and diagnostics do not depend on timing, and a caller can gate a later phase (a seal, a watermark) on this one. The gate has two parts, and both are required: the call did not stop early (rule 2), and every outcome is `committed`, `committed_unreported` or `skipped`. The outcomes alone are not enough. A call that stopped early can return nothing but committed outcomes while the rest of the iterable was never read, and a seal or watermark moved on that would pass over data that was never imported.
   - A worker death is different, because it ends the pool. When one worker of a `ProcessPoolExecutor` exits abruptly, the executor fails every pending future with `BrokenProcessPool`, terminates every other worker, and accepts no more work (`_terminate_broken`, CPython 3.14 `concurrent/futures/process.py`). So every document in flight at that moment has lost its worker, not only the one whose worker died first. A document whose result had already reached the parent keeps it: a future that holds a result when the pool breaks is folded as it stands, with its `GriftImportResult` or its rejection errors. Only a document whose result was lost is resolved by the check above, after ending its worker's backend (rule 9): `committed_unreported`, `skipped` or `crashed`. A document core had taken and not dispatched is `not_attempted`. The call stops there and takes no more (rule 2). No document is retried (rule 5).
4. **The report is the same at every worker count, for a call that runs to the end of its iterable, when no document is rejected or the caller passes `on_rejection="return"`.**
   - A call that stops early (rule 2) is outside this rule. Which documents were taken or in flight when a worker died, the deadline passed or the run was cancelled depends on the worker count and on timing. Those calls are held to rules 3 and 9, not to this one.
   - Outcomes fold into the run report in input order, never completion order. Airbyte and Logstash both had to restore order after parallel workers; restoring it at the fold, not in the workers, is the fix they converged on.
   - Produced batches and `GRIFT_BATCH_REJECTED` diagnostics are folded the same way.
   - What crosses to a worker with a document (rule 8) is read when that document is dispatched, not once for the call. One worker reads the run's stamp for each document as it imports it, so an iterable that confirms the run's account, or learns a value to mask, between two documents stamps and masks the later one. Read once for the call, more than one worker would have stamped every document as the run stood at the first.
   - The rules for a scope's `partial` or `failed` status are unchanged.
   - The only thing that changes with the worker count is time.
   - It compares runs from the same starting grid with no other writer changing what the call reads or writes. Another writer that commits one of the call's batch ids first (rule 3) can make a document `skipped` at one worker count and `committed` at another.
   - This rests on rule 1's declaration that no two documents write the same object. A component that breaks it gets no check from core, and what it gets depends on whether the object exists:
     - **The object is already in the grid.** The two documents are serialised by the object's locks (rule 6) in the order they commit, which is not input order. The object's final value, and which of the two documents reports it changed or unchanged, can then differ between worker counts.
     - **Both documents create the same new object.** They do not wait for each other. Each finds the object absent and inserts it; the second insert fails on the duplicate key and its whole document is rejected (`execution_failed`), while the first commits. With one worker the second document instead finds the object and changes it, and both commit. So the outcomes themselves differ between worker counts, and under `abort` the call stops. Observed on worker processes, 2026-12-05 (Issue# 1588 - tap). The insert-only create (Issue# 1071 - tap, open) is what removes it.

     Folding in input order cannot restore either. It is why deduplication before slicing is the component's (below).
5. **Rejection.**
   - `on_rejection` applies per document, with the meaning `submit_grift` gives it (`req-tap-cares-collector-grift-import-9` to `-13`).
   - With `abort`, a rejection stops dispatch, and core takes no further document from the iterable (rule 2, Q148b). Documents already in flight finish and report their outcomes. A document core had taken and not dispatched is `not_attempted`. Documents it never took get no outcome. Then the call raises `GriftRejectedError`, carrying the outcomes of the documents it took, unless a cancel or the run's deadline arrives during the drain (rule 9). A worker that dies during the drain ends the drain early, since the pool is gone (rule 3); the documents that lost their worker are resolved by rule 3, and the call raises `GriftRejectedError` all the same (Q157a).
   - Under `abort`, which documents were already in flight when the rejection landed depends on the worker count. So the set of committed documents can differ between worker counts, and only the per-document outcomes say which. A caller that gates a later phase reads the outcomes, never a count.
   - There is no automatic retry of a rejected or crashed document (Q144e). A re-run of the run is the retry. Identity locks are claimed in one canonical order, so a deadlock between batches is a defect to see, not to retry.
6. **One batch stays one transaction.**
   - Each document is imported by `grift_import` exactly as `submit_grift` imports it today, in its own transaction, with identity claims in canonical order (`_take_identity_locks`, Issue# 943 - tap).
   - Two documents that touch the same rows wait for each other. They never interleave. That covers rows two independent documents may both lock, such as a shared edge endpoint, and an object that is already in the grid and that a component wrote from two documents against rule 1.
   - It does not cover an object that does not exist yet. There is no row to wait on, so two documents that both create it are not serialised: one commits and the other is rejected on the duplicate key, whole (rule 4). Each is still one transaction, and no part of the rejected document lands. The insert-only create (Issue# 1071 - tap, open) is the prerequisite that removes this.
7. **Workers.**
   - Workers are processes started with `forkserver`, falling back to `spawn`, and never `fork`, for two reasons:
     - the queue worker that runs the run is multithreaded, and forking a threaded process can deadlock (Python 3.12 warns about it);
     - a forked child inherits its parent's database socket and corrupts it (Django ticket #31637, open since 2020).
   - The pool is a `concurrent.futures.ProcessPoolExecutor`, never `multiprocessing.Pool`, which hangs forever when a worker dies (cpython#66587).
   - Each worker runs `django.setup()` once and holds one database connection. It takes the names of the parent's databases before that, because setting Django up runs every installed app's start-up hook, and a hook that queried would otherwise reach the database the settings file names and not the one the run is on.
   - Each worker closes any connection it inherited at start-up, and cleans up its connection after each document.
   - The pool lives for the run and is reused by every call the run makes, so start-up is paid once. A pool broken by a worker death (rule 3) is not reused. The call it broke ends, and the run goes on: the next `submit_grift_batches` call the run makes starts a fresh pool of the same declared size (Q148a). The broken pool's workers and their backends have ended by then, because a call returns only when nothing is in flight, so the run never holds more workers than admission counted. Starting a fresh pool retries nothing. The caller has the broken call's outcomes and decides what to submit next. A pool that ends with its run also cannot accumulate the memory growth that makes Celery recycle its workers.
8. **Context crosses explicitly.** Core builds a serialisable descriptor from the run's own context, and the worker re-enters it before each import. The descriptor carries:
   - the bound collector actor;
   - the collector write scope;
   - the derivation scope;
   - the batch stamp (run configuration, collector version and the run's job);
   - the run's redaction values: every value the run's own process masks, which is the secrets it has loaded and the values the run added;
   - the batch scope the run's own process is bound to while it runs (its lifecycle batch), so a write the import makes beside its own batch joins the batch it would join in the run's process and never mints an unlabelled one;
   - the run's job, by its id and nothing else of the run. It is how a worker counts a batch on the run (`results_written`, `req-tap-cares-run-results-written`): the import calls the run's counter inside the batch's own transaction, wherever that transaction is. So a batch a worker commits is counted once, in the worker, when it commits, and a worker that dies after its commit has still counted it. The run's own process does not count it again: the fold of rule 4 accounts each batch on the run's context (its produced batches and diagnostics) and never touches the job's count. A rejected document landed nothing and adds nothing, and a document whose batch was already in the grid is skipped whole and adds nothing. The counter locks the job's row for the length of one small update, in the committing batch's transaction, so two workers that commit at the same moment take that lock one after the other; the cost of that is to be measured with the benchmark, not assumed. A context that is no run has no job, and nothing it imports is counted.

   The worker entry point takes nothing else, and no component runs in a worker: no collector, emitter or action class is constructed there, and none of its methods is called. A plugin's package is another matter. A worker runs `django.setup()` (rule 7), which imports every installed app, and a plugin is an installed app: its models and its `AppConfig.ready()` are imported and run in a worker as in every TAP process, because the import needs the plugin's types to write them (PR# 1715 - tap, Grok). The three scopes are entered by one core function that `submit_grift` and the worker both call, so the guards that pin who may enter them keep one caller. Each document runs in a fresh `contextvars.Context` built from the descriptor, never in whatever the worker inherited.

   A worker is a new process, so its masker starts with none of the run's values. Before it imports a document it masks each value the descriptor carries, so a line the import logs in a worker is scrubbed as it would be in the run's own process. What a worker returns or raises crosses back and is scrubbed there, where the report is sealed (PR# 1715 - tap, Codex).
9. **Core kills only at a deadline or a cancelled run.**
   - A rejection under `on_rejection="abort"` never kills a worker. It drains, as rule 5 says.
   - Core terminates workers only when the run reaches its deadline or the run is cancelled. If either happens while an `abort` is draining, it wins: the in-flight documents are killed and resolved by rule 3. The call then raises `RunCancelled` for a cancel and `RunClosed` for a deadline, never `GriftRejectedError` (Q152). The rejected document keeps its `rejected` outcome in what the exception carries, and its `GRIFT_BATCH_REJECTED` diagnostic is still recorded.
   - How a cancel is requested, and what the exceptions are, is the cancel spec's (`req-tap-cares-cancel-parallel-import`, `tap_cares/specs/spec-tap-cares-run-cancel.md`). Core reads the request when a document completes and before it takes the next (Q154a). There is no poll interval, so with every worker in a long import a cancel is noticed when the first of them finishes. An interval and a database notification are kept as fallbacks (Issue# 1631 - tap).
   - One kill is not core's decision. When a worker dies on its own, the executor terminates the other workers (rule 3). Core treats each of them as killed and does what follows for each.
   - Killing a worker does not stop its query in Postgres. The backend keeps running, and keeps its identity claims, until it notices its client is gone. So core ends it directly. Each worker reports the backend it imports on: its pid (`pg_backend_pid()`) and that backend's start time (`pg_stat_activity.backend_start`). It reports them before each document's import writes anything, and waits for core to acknowledge that it has recorded them: the import's first write comes only after that acknowledgement. So a worker that dies before core holds its backend's identity has written nothing, and its document is `crashed` with no session left to wait for. It reports per document, not once at start-up, because cleaning up a connection between documents (rule 7) or a dropped connection can leave the worker on a new backend. The backend core ends and waits for is the one reported for the document that worker held. When a worker dies or is killed, core calls `pg_terminate_backend` on that pid, in one statement that selects from `pg_stat_activity` where the pid still has that start time. A pid Postgres has long since given to another session is then not terminated. This narrows the mistake and does not remove it: `pg_terminate_backend` takes only a pid, and Postgres offers no call that takes a session identity. A backend that exits and has its pid reused inside that one statement's execution could still be signalled. The session it would hit is one this role may already terminate. The spec claims no stronger guarantee than that. Postgres allows the call for a session of the same role, so it needs no new grant. This is authority core does not use today: ending another process's database session. It is used only on a backend a worker of this run reported. Core then waits until that backend is gone from `pg_stat_activity` before rule 3's check. Postgres has rolled back the backend's open transaction and released its claims by then.
   - That wait has no timeout of its own. It ends when Postgres removes the backend, and the run's deadline still applies to the run. Adding a separate timeout would be a new limit for the maintainer to rule on.
   - The backstop is for when core itself is gone and cannot terminate anything. Each worker sets `client_connection_check_interval = 5s` on its own connection (Q145c). While a query runs, Postgres then checks every 5 s whether the client is still connected, and cancels the query once it finds it gone. That bounds how long a lost client goes unnoticed during a query. It does not bound the rollback that follows, and the spec claims no such bound.
   - A kill never leaves part of a batch. A batch whose commit completed before the kill is reported `committed_unreported` (rule 3).
10. **Inline mode.**
    - With `import_workers = 1`, the call runs in the run's own process and thread, with no pool, through the same code.
    - A core test pins that a phase submitted this way produces the same report, batches and stamps as calling `submit_grift` on each document in turn.
    - Plugin test suites use it. A spawned worker cannot see a transactional test database's uncommitted rows.

### What a component declares

11. **`import_workers`.** (In the `RunConfiguration` field table of `spec-tap-cares-run-configuration.md`.)
    - The component declares `PARALLEL_IMPORT = True` on its class. Parallel import is opt-in, so the declaration is optional, like `SECRET_SCOPES`: a class that leaves it out may not make the call, which then refuses loudly, so nothing is chosen for it in silence. Declared, it must be `True` or `False` (maintainer ruling, make-it-fast Q173a, 2026-12-05).
    - Core reads the configuration's `import_workers` at run start and holds it on the run context. It is not part of the configuration object the component's code is handed, whose shape is the component's contract (`req-tap-cares-runconfig-delivery-1`).
    - A core `RunConfiguration` field (Q144b).
    - It has no default, and it is required when the call is made, not when the configuration is saved. A configuration of a component that declares `PARALLEL_IMPORT = True` may be saved without it, and its value may be withdrawn later: such a configuration runs, and `submit_grift_batches` refuses the first phase its run submits. So a component can turn the declaration on before every one of its configurations has been edited, and nothing is chosen for the ones that have not (PR# 1694 - tap, Codex). A value on a configuration whose component does not declare `PARALLEL_IMPORT = True` is refused at save.
    - Its description states the cost: about 300 MB resident and one database connection per worker.
12. **Fetch concurrency, per vendor surface.**
    - A required plugin setting with no default, like tenable's `detail_concurrency`.
    - 1 is a valid value and states its reason. qualys is serial on purpose: Qualys allows 2 concurrent calls per API per subscription, and every integration on that subscription shares them.
    - Where a vendor shares its limits across an account, the setting is the share TAP may use. Core never raises it.
13. **Its failure unit and phase order.** The component's own spec says how it partitions batches and in what order its phases run.

### What a component never does

14. Call the ORM, `ctx` or any grid service from a thread or process it created. One member of `ctx` is the exception: a thread the component created may read `ctx.cancel_event`, the in-memory event core sets when it observes a cancel (`req-tap-cares-cancel-threads`). The thread reads it and nothing else, so a fetch can stop early; it does not call `ctx.check_cancel()`, which reads the grid.
15. Create a process pool, use `fork`, or open a database connection outside Django.
16. Leave a thread running after `run()` returns, with two exceptions:
    - a thread it joined before returning;
    - a thread abandoned at a `run_with_ceiling` deadline, which must not mutate shared state.

    An abandoned vendor call can still hold one of the vendor's slots, so the transport counts it as in use until it really ends (tenable v0.3.1, qualys-tap#49).
17. Retry a non-idempotent vendor write without an idempotency key.
18. Touch the ORM from asyncio. Fetch may use asyncio, but the component leaves the event loop before calling `ctx`.
19. Hold a cross-run exclusion on its own database session while using `submit_grift_batches`. Worker connections are outside that session's lock. A component that needs one uses a core run-scoped keyed lease instead (prerequisite, below).

### What the component owns

- **Fetch-side diagnostic order.** Shortfalls are folded in a stable order, for example by image digest and then read kind, so that two runs of the same input give the same report.
- **Deduplication before slicing.** Shared records go in an earlier phase. Two slices can each be internally clean and still both write the same shared package.
- **One client or connection per fetch worker, never shared.** A client returns to its pool only once its request has truly ended.

### Admission

20. When a run starts, admission counts its declared `import_workers` against one number: the instance's total of import workers.
    - The total is one required instance setting with no default, `TAP_IMPORT_WORKERS_TOTAL`: the import workers every live run may hold together (maintainer ruling, make-it-fast Q175a, 2026-12-05). It is the operator's statement of what the box can carry, each worker being about 300 MB and one database connection. Core does not measure free memory, and the number is not derived from the connection limit alone (Q175b, Q175c).
    - The database connection budget grows by the same number (`req-tap-serving-connection-budget`). A budget is arithmetic, and the database may not have been given it. So core reads the database's own `max_connections` where it counts workers and where it starts them, and a database below the serving budget the total makes admits no run that declares more than one worker: the run is refused, with both numbers in the reason, before any worker exists (maintainer ruling, make-it-fast Q185a, 2026-12-05).
    - A run whose configuration declares one worker imports in its own process. It starts no worker, so it asks for nothing and needs no setting.
    - A run that declares more is counted at that number. Live runs are counted at the revision they pinned, and a run still queued at its configuration as it stands. The count is taken under one claim, so of two starts that together overdraw the total exactly one is admitted.
    - An instance that does not set the total admits no run that declares more than one worker. Nothing is assumed for it. A total of 0 is a valid setting and says the same thing on purpose: no parallel import on this instance.
    - **The run's start is the authoritative moment** (Q181b). The count is taken twice. At kickoff it judges the configuration as it stands, so a run that cannot fit is never queued. When the run's task starts, core judges again, at the revision the run has just pinned, against every other live run and the total as it is then. A configuration edited to declare more workers between the two, or a total lowered, is caught there. A run that no longer fits is refused: closed as failed with the reason below, before any of the component's code runs. It is never run on fewer workers than it declares.
    - The start's judgement and the publication of the revision the run pinned are one transaction, under the same claim. Until the pin is written every other start counts this run at its configuration as it stands, so a judgement that released the claim first would let an edit in between hide the workers this run is about to start (PR# 1715 - tap, Codex and Grok).
    - The call judges once more where it starts a worker, so a context that never went through admission cannot start workers the instance did not provide for. The count must be a whole number above one, the instance must set a total it fits, and the database must have the connections. The run is the one the context was built with: core builds a run's context with the run's handle (`run=`), beside the worker count and for the same reason not on the configuration object the plugin is handed, and the check reads the count admission took for that run's job. Admission must hold workers for that job, the count must be the one it holds, which is the run's pinned one, and it must fit beside what every other live run holds. A run admission holds nothing for is refused: one that is not live, one the grid does not hold, and one that was admitted with one worker and whose configuration was edited to more after it started. A context that is no run is built with `run=None`. That keyword has no default, so every caller states it: there is one way to name the run, and one way to say there is none. Such a context, a test of the call for example, gets the instance's checks and no run's count, and nothing it imports is counted on a job. A count that is none of these is refused by name and never handed to the executor. The first text of this check read the job from a place nothing set, so on a real run it was skipped, and its tests called the check directly and did not see that (PR# 1715 - tap, Codex and Grok); its tests now go through the call. This last check is a cooperative guard, not a defence: a component runs in the queue worker's own process and could change what its context holds, and plugins inside one TAP are trusted not to (regscale Q150). It is there for the honest mistake.

    A run that would not fit is refused and recorded, never queued (Q144a), as `req-tap-cares-runconfig-concurrency` refuses a run at its limit: one closed job, with the reason in its report and, where a live run holds workers, that run named. Its `refusal_reason` is `import_workers_refused`, a reason of its own and not an overlap's (Q181a): no run of the same configuration or component need be live. Like a run refused for an overlap, it never ran: it is not the configuration's last run.
21. The overlap declarations (`OVERLAP_WITHIN_CONFIGURATION`, `OVERLAP_ACROSS_CONFIGURATIONS`) stay binding exactly as they are. Parallel import is parallelism inside one run, not between runs.

### Prerequisites and non-goals

- **A run-scoped keyed lease.** It replaces session-level advisory locks such as qualys's `hold_subscription`, preferably with a fencing token (qualys-tap#73). qualys needs it before it can fan out.
- **The insert-only create (tap#1071, open).** It is a prerequisite for running components that create each other's nodes at the same time, and for two documents of one call that create the same new object against rule 1 (rules 4 and 6). Until it exists, the second of two such creations is rejected.
- **Emitters** keep their own threads for now (Q144c).
- **A core vendor limiter,** keyed by vendor, account and API and shared across runs and processes, is later work (Q144d). It does not block this requirement.
- **Free-threaded Python (3.14t)** is not used yet (Q145b, 2026-12-04).
  - It was tested: all 44 locked packages run on 3.14t, and at 4 workers its threads matched worker processes for speed at a fraction of the memory.
  - It is held back by support, not code: psycopg calls free-threading experimental (psycopg#1095), Django has not declared support (ticket #36983), and the base image and the FIPS `cryptography` build have no 3.14t versions.
  - On 3.14t a new thread inherits its parent's context, so a mistake that fails loudly with processes runs silently as a stale actor.
  - The executor seam in rule 7 is where threads would go. Rule 8's fresh context per document is what makes that switch safe.
  - Subinterpreters give no gain over processes for database work and are not pursued.
- **The set-based write engine** (`req-grid-service-batch-setbased`, Issue# 1449 - tap) is separate from this requirement and composes with it. Each worker calls `grift_import`, which chooses its engine per batch. Its gates are being run now (Q145a): what share of real collector batches it could take, and a trial of its step 2. The engine also removes the per-row savepoints of the per-operation engine. With N workers each running per-row savepoints, those multiply; GitLab traced a production stall to subtransactions.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-parallel-1 | One Call Per Phase | Approved for Development | `submit_grift_batches` imports an iterable of independent single-batch documents and returns one outcome per document it took from the iterable, in input order: `committed`, `committed_unreported`, `skipped`, `rejected`, `crashed` or `not_attempted`. It returns only when nothing is in flight. A call that stops early advances the iterable no further, gives no outcome to a document it never took, and says that it stopped and why. A document the component reuses or changes after yielding it is imported as it was when it was yielded, and its outcome names that batch. | Rules 1–3. Q148b. |
| req-tap-cares-collector-parallel-2 | Same Report At Every Worker Count | Approved for Development | For the same documents, declared independent as rule 1 requires (no two write the same object), from the same starting grid with no other writer, in a call that runs to the end of its iterable, with no rejection or with `on_rejection="return"`, the run report, produced batches, diagnostics and scope statuses are identical at `import_workers` 1, 2 and 4. Only time differs. Under `abort`, the outcomes name exactly which documents committed. Each document is stamped with the run as it stands when that document is dispatched, so an iterable that confirms the run's account between documents stamps the later ones at every worker count. | Rules 4, 5 |
| req-tap-cares-collector-parallel-3 | Inline Equals Serial | Approved for Development | With `import_workers = 1` the call runs in-process, with no pool, and produces the same report, batches and stamps as `submit_grift` on each document in turn. | Rule 10 |
| req-tap-cares-collector-parallel-4 | Abort Waits For In-Flight | Approved for Development | With `abort`, a rejection stops dispatch and kills no worker. Core takes no further document from the iterable: with `import_workers = 1` and a generator that yields a rejected document and would raise on its next advance, the call raises `GriftRejectedError` and the generator is not advanced again. With more workers core may take the next document before the rejection is known, so that case is tested with a synchronised generator: once core has observed the rejection, it is not advanced again. When no cancel, deadline or worker death interrupts the drain, in-flight documents finish and report their real outcome, a document taken and not dispatched is `not_attempted`, and `GriftRejectedError` carries the outcome of every document core took. Nothing is retried. When the pool breaks during the drain, with no cancel or deadline, the documents that lost their worker are resolved by rule 3 and the call still raises `GriftRejectedError` carrying every outcome; it does not return a worker-death result. A deadline or cancellation during the drain kills the in-flight documents, which rule 3 resolves, and the call raises `RunClosed` or `RunCancelled` and not `GriftRejectedError`; that exception carries the outcomes, and the rejected document's outcome and diagnostic are still recorded (`req-tap-cares-cancel-parallel-import-3`). | Rules 2, 5, 9. Q152, Q157a. |
| req-tap-cares-collector-parallel-5 | Context Crosses Explicitly | Approved for Development | A worker imports as the run's collector actor, inside its write and derivation scopes, with its batch stamp and redaction values, from a descriptor core builds. A batch a worker imports is indistinguishable from one the run's own process imports, and it raises the run's `results_written` by the rows it landed, once, in its own transaction: the count is the same at one, two and four workers, a rejected or skipped document adds nothing, and the fold in the run's process does not count it again. | Rule 8 |
| req-tap-cares-collector-parallel-6 | Spawned, Killable Workers | Approved for Development | Workers are started with forkserver or spawn, never fork, from a `ProcessPoolExecutor`. They live for the run, and each sets `client_connection_check_interval` to 5 s on its connection. Core terminates them only at the run's deadline or when the run is cancelled. A worker that dies on its own breaks the pool, and the executor terminates the others; every document then in flight is resolved the same way, the call stops, and the run's next call starts a fresh pool. When a worker dies or is killed, core terminates the backend that worker reported for the document it held, selected by pid and start time in one statement, and waits for it to end before checking the grid. A document whose result already reached the parent keeps that result. A batch absent at dispatch and present then, whose stamp names this run's job, is `committed_unreported`. One present then under another job's stamp or none, or already present at dispatch, is `skipped`. Otherwise the document is `crashed`, its batch is absent, and its claims are released. | Rules 3, 7, 9. Q148a, Q148d. |
| req-tap-cares-collector-parallel-7 | Declared Workers | Approved for Development | `RunConfiguration.import_workers` has no default. Where the component declares `PARALLEL_IMPORT = True`, the call refuses to run on a configuration that states none; where it does not, a configuration that states one is refused at save. | Rule 11 |
| req-tap-cares-collector-parallel-8 | Admission Counts Workers | Approved for Development | A run whose declared workers would take the import workers of all live runs past the instance's `TAP_IMPORT_WORKERS_TOTAL` is refused at admission and recorded with `refusal_reason` `import_workers_refused`, never queued. The same count is taken again when the run starts, at the revision it pins; a run that no longer fits is refused then, with the same reason, and is not run on fewer workers. An instance that sets no total, or sets 0, admits no run declaring more than one worker. The connection budget grows by the total. Where the call starts workers it reads the count admission holds for the run its context was built with: a run admission holds nothing for (ended, unknown, or admitted with one worker) and a count other than the held one are each refused, and no pool starts. A context built with `run=None` is no run and gets the instance's checks only. | Rule 20. Q175a, Q181. |
| req-tap-cares-collector-parallel-9 | No Grid Work Off The Run Thread | Approved for Development | A component's own threads and processes never call the ORM, `ctx` or grid services, except that a component thread may read `ctx.cancel_event` (`req-tap-cares-cancel-threads-2`). The collector skill states it, and the collector test harness fails a test that does. | Rules 14–19 |

## CollectionJob Model
----
RID: `req-tap-cares-collector-job-model`

Status: `Refactoring`

> **Adopted, in part (owner ruling 2026-11-30, Q101; tap#1447 step 2).** `CollectionJob` carries `RunMixin` (`req-tap-cares-run-collection-job` in `spec-tap-cares-run.md`): its states, its fields, its own owner, the conditional close and the mop-up. Still planned: `summary` and `results` move into the run report, which core seals from a core-owned context rather than reading the collector instance (`req-tap-cares-run-report`, `req-tap-cares-run-diagnostics`). The text below describes those two fields until that build lands.

`CollectionJob` is the on-grid execution record for one collector run.

A `Collector` is the root/capability node. A `CollectionJob` is a subordinate run instance that records the current lifecycle state of one attempted execution of that collector. The job exists so humans, management surfaces, schedulers, and future agents can see that collector execution is happening on the grid rather than inside an invisible background subsystem.

`CollectionJob` must be implemented as a standard TAP-managed `BaseModel` node using the model-building skill at `tap_grid/skills/add-model/SKILL.md`. The model should follow ordinary TAP model conventions rather than re-specifying boilerplate in this requirement.

`CollectionJob` declares `INTERNAL_ONLY: ClassVar[bool] = True` per `req-grid-entity-internal`. Generic `create_node` / `patch_node` / `replace_node` / `delete_node` and GRIFT import all reject the `collection_job` entity type. The sole legal creator is `run_collection(...)` (see [Run Collection Entry Point](#run-collection-entry-point)), which uses `_create_node_internal` from `tap_grid.services`. The sole legal post-creation mutators are the `run_collector` task body (the task-start write, and the conditional close from `running` at task end) and the run mop-up's abandon (`req-tap-cares-run-collection-job-3`); collector code never sees a CollectionJob handle — see [CollectionJob Sole-Writer Invariant](#collectionjob-sole-writer-invariant).

CollectionJob-specific model requirements:

- `CollectionJob` has a human-readable `name`.
- `CollectionJob` has a plain-text `description`.
- `CollectionJob` carries `manual_run` (bool, default `false`) and `manual_run_source` (string, default `""`) — see [Manual Run Provenance](#manual-run-provenance) below. Scheduler-triggered runs leave both at defaults; the scheduler-trigger relationship is recorded by the inbound `TRIGGERED_JOB` edge from `ScheduleFire`.
- `CollectionJob` carries `RunMixin` (`req-tap-cares-run-collection-job`): `status` is `RunStatus` (`running`, `complete`, `failed`, `abandoned`), alongside `closed_by`, `failure_kind`, `failure`, `owner_job_id` (its own entity id) and the clean-up fields; `task_started_at` records when its task started it (see [CollectionJob Lifecycle Status](#collectionjob-lifecycle-status)).
- `CollectionJob` has a `task_result_id` `CharField(max_length=128, blank=True, default="")`. This stores the `TaskResult.id` returned by Django's Tasks API — a backend-defined string, **not** a UUID. The built-in `immediate` and `dummy` backends use 32-char random strings (`get_random_string(32)`); other backends may differ. `max_length=128` is comfortably above the current built-in but small enough to remain index-friendly. Empty string represents "not yet enqueued / enqueue raised."
- `CollectionJob` has `enqueued_at`, `started_at`, and `finished_at` `DateTimeField(null=True, blank=True)` timestamps; each is populated as the corresponding lifecycle transition occurs.
- `CollectionJob` has a `summary` `CharField(max_length=2048, blank=True, default="")` field for the at-a-glance one-liner describing what happened on this run — success or failure. Structured per-event detail (codes, messages, context) lives in `results` (below); `summary` is the human-facing single line that shows up wherever the job is summarized.
- `CollectionJob` has a `results` `JSONField` carrying the structured per-event log for this run (see [CollectionJob Results Log](#collectionjob-results-log) below).
- `CollectionJob` has **no** `grift_batches` field. Batches the run produced are linked by `CollectionJob --PRODUCED_BATCH--> Batch` edges (carrying a `disposition` property), created by the task body just before its terminal write — see `tap_grid/specs/spec-grid-edge.md` `req-grid-edge-produced-batch` and `req-tap-cares-collector-grift-import-6`. Produced batches are a graph relationship, not an embedded list.
- The `CollectionJob` display projection emits both the raw `status` value and a `status_display` field carrying the human-readable label (via Django's auto-generated `get_status_display()`).
- The v0 default dimension is `{"tap.cares": "collection_job"}` (the key was `tap_cares` until unified-systems-com/tap#1659).

The job does not snapshot `Collector.collector_registry` in v0. The job's collector provenance comes from the `Collector --HAS_COLLECTION_JOB--> CollectionJob` edge. If immutable runner snapshots become necessary, that should be added as a separate requirement.

### CollectionJob Results Log

The `results` field is the structured per-event log for one collector run. It captures successes, warnings, and errors uniformly so consumers (UIs, audits, future Action rules) have a single place to read what happened.

#### Shape

```python
results = models.JSONField(default=_empty_results_dict, blank=True)

def _empty_results_dict() -> dict[str, list]:
    return {"info": [], "warn": [], "error": []}
```

Top-level shape is **pre-defined arrays per level**, never a flat list with embedded `level` fields. This keeps "show me errors" / "did anything warn?" as direct lookups (`results["error"]`) rather than filter operations, and keeps the JSON Schema strict — no level outside the three is permitted.

Per-entry shape (same for all three buckets):

```json
{
  "site":         "<hex>",
  "message_code": "<UPPER_SNAKE>",
  "message":      "<human-readable prose>",
  "message_data": { /* free-form */ }
}
```

| Field | Purpose |
| --- | --- |
| `site` | 4-hex call-site token (e.g. `a8f3`), minted via `scripts/log-site-id`. Identifies the line of code that emitted the entry; unique within its file (the file/module namespaces it). Grep the hex to locate the callsite. |
| `message_code` | Machine-readable category (`MASS_DELETION`, `UPSTREAM_OVERSIZED`, `RUN_COMPLETED`, …). Stable across runs and rewordings; what filtering and future Action rules key off, and the discriminator for `message_data`'s shape. |
| `message` | Human-readable prose for this run. Includes specifics (counts, ratios, offending fragments); `message_code` stays stable while `message` describes the particular occurrence. |
| `message_data` | Free-form structured payload. Empty object when none. Collector-defined keys; consumers treat unknown keys as opaque unless they recognize `message_code`. |

All four fields are **required** in stored entries. The pinned JSON schema (below) rejects entries missing any of them.

> **Superseded (tap#1447 step 3, `req-tap-cares-run-report`).** `CollectionJob.results`, `summary` and the `record_*` helpers described from here to this section's acceptance criteria are gone: a run's diagnostics and summary are its sealed report's, recorded on `ctx.report` and validated against the `diagnostic` definition of `run_report.schema.json`. The message-object shape carried over unchanged. The text below is kept as the record of the field it replaced.

#### Unified message-object convergence

This per-entry shape is the grid-sink form of the canonical message object specified in [`spec-tap-logging.md`](../../specs/spec-tap-logging.md) (`req-tap-logging-message-object`). `site` / `message_code` / `message` / `message_data` are the same fields with the same meanings; the only difference is the sink — the log stream is ephemeral, `CollectionJob.results` is durable grid state. The optional envelope correlation fields of the message object (`entity_id`, `task_result_id`) are deliberately **not** duplicated per entry here: the parent `CollectionJob` row already *is* the grid subject and already carries `task_result_id`, so per-entry copies would be redundant. Same vocabulary, one place each fact lives.

#### Pinned schema

The shape is pinned as the `diagnostic` definition of `tap_cares/schemas/run_report.schema.json` (`req-tap-cares-run-report-7`); `collection_job_results.schema.json` went with the `results` field (tap#1447 step 3). The report builder validates every entry when it is recorded; malformed entries raise rather than silently writing bad data (`req-tap-cares-run-diagnostics-1`).

#### Migration (rename to the unified vocabulary)

The field rename — `code`→`message_code`, `context`→`message_data`, and `site` from UUIDv7 to a 4-hex token — is a **clean cutover**, not a versioned migration. Verified: the pinned schema is enforced only at append time (`CollectorBase._record` → `_validate_entry`); nothing re-validates stored `CollectionJob.results` on read (the Administrivia run-detail reader is defensive — `isinstance` guard, `.get(level) or []`, no schema check). Combined with single-developer v0 and no production data, there is nothing to preserve: no transitional dual-accept regex, no data migration, no read-path throw risk on legacy rows. Existing dev-DB rows with the old field names are disposable; re-seed dev databases after the rename. (`scripts/uuid7` is no longer used to mint result `site` values; `scripts/log-site-id` is — UUIDv7 minting remains for entity IDs and GRIFT batch IDs.)

#### Service helpers

The result-recording helpers are **methods on `CollectorBase`**, not free functions, and they operate on instance-level accumulator state rather than on a `CollectionJob` row:

```python
class CollectorBase(ABC):
    def __init__(self, config: CollectorConfig) -> None:
        self.config = config
        self.results: dict[str, list] = {"info": [], "warn": [], "error": []}
        self._produced_batches: list[tuple[str, str]] = []  # (batch_entity_id, disposition)

    def record_info(self, site: str, message_code: str, message: str, *, message_data: dict | None = None) -> None: ...
    def record_warn(self, site: str, message_code: str, message: str, *, message_data: dict | None = None) -> None: ...
    def record_error(self, site: str, message_code: str, message: str, *, message_data: dict | None = None) -> None: ...
```

Each helper:

1. Builds the entry from the four arguments (defaulting `message_data` to `{}` if `None`).
2. Validates the entry against the pinned schema.
3. Appends to `self.results[<level>]`.

**No database write happens during `record_*`.** The accumulated `self.results` dict is persisted to `CollectionJob.results` by the task body in a single patch at terminal state (see [CollectionJob Sole-Writer Invariant](#collectionjob-sole-writer-invariant)). This is the structural fix that removes the v0-pre-refactor multi-writer / staleness pattern: there is exactly one writer to CollectionJob, and that writer reads from a single in-memory accumulator at the moment of write.

Collectors never manipulate `CollectionJob.results` directly; they always go through the helpers. `site` is **required positional** — forgetting it raises `TypeError`, which keeps every entry traceable to a single line of source.

The `tap_cares/results.py` module that previously exposed `record_info(job, ...)` free functions is being removed as part of the refactor.

#### Site token uniqueness

`site` follows the unified site-token rule (`req-tap-logging-site-ids` in `spec-tap-logging.md`): a 4-hex token that need only be unique **within its file**, because the module/file namespaces it. A repository-wide pytest scans every `self.record_info(…)` / `self.record_warn(…)` / `self.record_error(…)` call literal across collector subclasses and asserts no two callsites **in the same file** share a hex. Catches copy-paste mistakes at CI time. The test lives in `tap_cares/tests/test_results_site_uniqueness.py`; its invariant aligns with the logging scanner's within-file uniqueness check (`req-tap-logging-site-id-scanner-4`) — cross-file reuse is not a violation.

#### `summary` vs `results["error"]`

The two coexist with distinct roles:

- `summary` (CharField 2048) — the at-a-glance one-liner for a run (success or failure). Collectors set `self.summary` directly with whatever description fits ("Imported 46 indicators", "No changes", "Upstream returned malformed JSON"). When a collector fails without setting `self.summary`, the task body falls back to a count-derived `"Failed with N error(s)"`, then to the exception message. Renders wherever the job is summarized (Administrivia list, job detail header).
- `results["error"]` — the full structured detail. One entry per discrete error event, each with its own site / message_code / message_data. Renders in the per-run "what went wrong" view.

The summary intentionally hides per-message content; operators dig into `results["error"]` for specifics.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-job-model-1 | Standard BaseModel | Implemented | `CollectionJob` is specified as a normal TAP-managed `BaseModel` node implemented through the model-building skill conventions. | |
| req-tap-cares-collector-job-model-2 | Execution Record | Implemented | Each `CollectionJob` represents one attempted collector execution. | |
| req-tap-cares-collector-job-model-3 | Lifecycle Fields | Implemented | `CollectionJob` carries status, task result identity, lifecycle timestamps, and a bounded summary field. | |
| req-tap-cares-collector-job-model-4 | Default Dimension | Implemented | New CollectionJob nodes use the v0 default dimension `{"tap.cares": "collection_job"}`. | |
| req-tap-cares-collector-job-model-5 | No Registry Snapshot | Implemented | `CollectionJob` does not copy `Collector.collector_registry` in v0; the relationship to Collector carries that provenance. | |
| req-tap-cares-collector-job-model-6 | task_result_id Is String | Implemented | `task_result_id` is `CharField(max_length=128, blank=True, default="")` matching Django's `TaskResult.id: str` contract, not a UUID. Empty string indicates the task was not enqueued or enqueue raised. | |
| req-tap-cares-collector-job-model-7 | Bounded summary | Superseded | `summary` is bounded (CharField `max_length=2048`). Long traces and raw payloads are out of scope for this field and belong in the future status/log stream. | Superseded by `req-tap-cares-run-report` (tap#1447 step 3): the summary is the report's `summary`, with the same 2048-character bound. |
| req-tap-cares-collector-job-model-8 | Status Display Projection | Implemented | The CollectionJob display projection emits both the raw `status` value and a `status_display` field carrying the title-case human label from `get_status_display()`. | |
| req-tap-cares-collector-job-model-9 | Results Field Exists | Superseded | `CollectionJob` has a `results` `JSONField` defaulting to `{"info": [], "warn": [], "error": []}` (via a callable default helper). | Superseded by `req-tap-cares-run-report` (tap#1447 step 3): `results` is dropped; diagnostics are the report's. |
| req-tap-cares-collector-job-model-10 | Pre-Defined Severity Buckets | Superseded | The top-level shape of `results` is three pre-defined arrays keyed `info` / `warn` / `error`. No flat-array form; entries never carry a `level` field (severity is implied by which bucket holds them). | Superseded by `req-tap-cares-run-diagnostics` (tap#1447 step 3): the report keeps the same three level buckets. |
| req-tap-cares-collector-job-model-11 | Four-Field Entry Shape | Superseded | Every result entry has exactly four required fields: `site` (4-hex token), `message_code` (UPPER_SNAKE), `message` (string), `message_data` (object). No other fields permitted. Converges on the unified message object (`req-tap-logging-message-object`). | Superseded by `req-tap-cares-run-diagnostics-1` (tap#1447 step 3): the same four-field entry, now a report diagnostic. |
| req-tap-cares-collector-job-model-12 | Pinned Results Schema | Superseded | The results shape is pinned at `tap_cares/schemas/collection_job_results.schema.json` with `additionalProperties: false` at both the top-level and per-entry. Field names match the unified message object in `spec-tap-logging.md`. | Superseded by `req-tap-cares-run-report-7` (tap#1447 step 3): the pinned schema is `run_report.schema.json`. |
| req-tap-cares-collector-job-model-13 | record_* Are Instance Methods | Superseded | The result-recording helpers are methods on `CollectorBase` (`self.record_info(site, message_code, message, *, message_data=None)` and the `warn` / `error` siblings). Each validates against the pinned schema and appends to `self.results[<level>]`. They do not accept a `CollectionJob` and do not write to the database. | Superseded by `req-tap-cares-run-report` (tap#1447 step 3): diagnostics are recorded on `ctx.report`, not instance methods. |
| req-tap-cares-collector-job-model-14 | Site Is Required Positional | Implemented | `site` is a required positional argument on the helpers. Calls missing it raise `TypeError` at runtime / fail type-checking, ensuring every stored entry traces to one line of source. | |
| req-tap-cares-collector-job-model-15 | Site Token Uniqueness Test | Implemented | A repository-wide pytest scans every `self.record_info` / `self.record_warn` / `self.record_error` callsite across collector subclasses and asserts no two **in the same file** share a `site` hex. Aligns with `req-tap-logging-site-id-scanner-4` (within-file uniqueness); cross-file reuse is not a violation. | `tap_cares/tests/test_results_site_uniqueness.py`. |
| req-tap-cares-collector-job-model-16 | summary Stays Distinct | Superseded | `summary` (CharField 2048) is the at-a-glance one-liner for a run (success or failure); structured per-event detail lives in `results["error"]`. The two are complementary, not redundant. | Superseded by `req-tap-cares-run-report` (tap#1447 step 3): `summary` and the diagnostics both live in the report. |
| req-tap-cares-collector-job-model-17 | INTERNAL_ONLY | Proposed | `CollectionJob.INTERNAL_ONLY = True`. Generic `create_node` / `patch_node` / `replace_node` / `delete_node` and GRIFT import all reject the `collection_job` entity type. | |
| req-tap-cares-collector-job-model-18 | run_collection Is Sole Creator | Proposed | The only legal path that creates a CollectionJob row is `run_collection(...)` (see [Run Collection Entry Point](#run-collection-entry-point)), which uses `_create_node_internal` from `tap_grid.services`. | |
| req-tap-cares-collector-job-model-19 | Accumulator Pattern For results | Superseded | The collector instance accumulates result entries in `self.results` during `run()`. The task body persists the accumulated dict to `CollectionJob.results` in a single patch at terminal state. No mid-run writes to the row. | Superseded by `req-tap-cares-run-report-2`, `-3` (tap#1447 step 3): the context, not the instance, holds what the run recorded. |
| req-tap-cares-collector-job-model-20 | Produced Batches Via Edge | Implemented | `CollectionJob` has no `grift_batches` field. Produced batches are linked by `PRODUCED_BATCH` edges (`disposition` ∈ {`imported`,`skipped`}) created by the task body at terminal state via `create_edge()`. | Supersedes the v0-pre-refactor embedded list; cross-ref `req-grid-edge-produced-batch`. `tap_cares.tasks._link_produced_batches`; field removed in migration 0010. |
| req-tap-cares-collector-job-model-21 | Manual Run Provenance | Implemented | `CollectionJob` carries `manual_run` (BooleanField, default `false`) and `manual_run_source` (CharField, default `""`) fields. Manual runs (Administrivia run button, future manual surfaces) set `manual_run=True` with a short source identifier. Scheduler-triggered runs leave both at defaults; the inbound `TRIGGERED_JOB` edge from `ScheduleFire` is the canonical scheduler-trigger record. See [Manual Run Provenance](#manual-run-provenance). | Replaces the earlier generic `trigger_source` / `trigger_description` framing per scheduler review feedback. |

## CollectionJob Sole-Writer Invariant
----
RID: `req-tap-cares-collector-job-sole-writer`

Status: `Proposed`

Exactly one piece of code mutates a `CollectionJob` row in a given run, and it does so in a small, predictable set of moments.

#### Writers

| Phase | Writer | Operation | Fields written |
| --- | --- | --- | --- |
| Run kickoff | `run_collection` | `_create_node_internal("collection_job", ...)` | `name`, initial `status` (`running`), `started_at`, `owner_job_id` (its own entity id), `enqueued_at`, default fields |
| Task start | `run_collector` task body | `_patch_node_internal` (or service-layer patch routed through `_create_node_internal`'s sibling for INTERNAL_ONLY types) | `task_started_at` (written only while the row is `running`), the revision pin and the code identity |
| Task success | `run_collector` task body | the conditional close | `status` (`complete`), `finished_at`, `closed_by`, `conclusion`, `conclusion_reason`, the sealed `report`, `self_test` |
| Task failure | `run_collector` task body | the conditional close | `status` (`failed`), `finished_at`, `conclusion`, `conclusion_reason`, the sealed `report`, `self_test` |
| Terminal (either) | `run_collector` task body | `create_edge()` per produced batch | `CollectionJob --PRODUCED_BATCH--> Batch` edges, each stamped with `disposition` |

Three `CollectionJob`-row patches per run, total — none race. The task body holds no long-lived ORM instance across `collector.run()`; each patch is a fresh service-layer call. Terminal `PRODUCED_BATCH` edge creation is a separate service-layer operation by the same owner (`create_edge()`), not a `CollectionJob` row write — exactly as `run_collection`'s `HAS_COLLECTION_JOB` edge creation is not a row write.

#### What's not a writer

- Collector code is **not** a writer. It records on its `CollectionContext` (the report, produced batches, surfaces) in memory; the task body seals the report, writes it with `self_test` in the close and creates the `PRODUCED_BATCH` edges.
- `ctx.report.info` / `warn` / `error` are **not** writers. They record on the context's report, in memory.
- `submit_grift` is **not** a writer of CollectionJob. It writes grid state through `grift_import` (which creates Batch + entity rows) and appends `(batch_entity_id, disposition)` to the collector instance's produced-batch accumulator. It does not touch the CollectionJob row; the `PRODUCED_BATCH` edges are created by the task body at terminal state.
- `enqueue_collection` is gone; its replacement `run_collection` is the kickoff writer, but it does not write to the row again after `.enqueue()` returns. The redundant post-enqueue `task_result_id` fallback that existed in v0-pre-refactor is removed; the task body writes `task_result_id` at task start.

#### Why this matters

The v0-pre-refactor code had at least seven write sites touching `CollectionJob` across four files, using `update_fields=[...]` as a poor man's column-level lock against a stale ORM instance held in `tasks.py` across the duration of `collector.run()`. The pattern worked under careful interleaving but fell apart under any scrutiny.

The sole-writer invariant replaces that pattern with a much simpler structural property: the task body owns the row, holds it for the minimum time required, persists everything else (results, self-test) from in-memory accumulators in one shot, and creates the `PRODUCED_BATCH` edges from the produced-batch accumulator. Read-modify-write windows are vanishingly small; staleness has nowhere to live.

#### One known limit, and its resolution

If the task itself dies hard (segfault, OOM, `kill -9`, a container restart), neither close fires and the job sits at `running` forever — a Django Tasks reaping concern that exists for any task system. The sole-writer invariant does not pretend to solve uncatchable process death by itself; [CollectionJob Stale-Run Reaper](#collectionjob-stale-run-reaper) (`req-tap-cares-collector-job-reaper`) is the "stuck job sweep" this section originally deferred, and it is the one deliberate second writer: it never races the task body, because it only ever acts once the task body can no longer act at all (a dead process, or steady_queue's own record of the task having failed or finished with nothing here to show for it).

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-job-sole-writer-1 | Three Writes Per Run | Proposed | A normal run produces exactly three writes to the CollectionJob row: kickoff (`running`, its own owner), task start (`task_started_at`), task end (the conditional close to `complete` or `failed`). | States per `req-tap-cares-run-collection-job` (tap#1447 step 2). |
| req-tap-cares-collector-job-sole-writer-2 | Task Body Is Sole Mid/End Writer | Proposed | After `run_collection` returns, the only writers to the CollectionJob row are the `run_collector` task body and the run mop-up's abandon; both close only from `running`, under the row lock, so neither overwrites the other's close. | The mop-up is the one sweep (`req-tap-cares-run-collection-job-3`). |
| req-tap-cares-collector-job-sole-writer-3 | Collector Code Holds No Job Handle | Proposed | The collector instance has access to `self.config.collection_job_entity_id` (an ID) but never receives or fetches a CollectionJob instance. Helpers do not take a `job` parameter. | |
| req-tap-cares-collector-job-sole-writer-4 | The Context Is Sealed At The Close | Proposed | At the close the task body seals the context's report and writes it, with `conclusion`, `conclusion_reason` and `self_test`, in the one conditional close, and creates `PRODUCED_BATCH` edges from the context's produced batches (`req-tap-cares-run-report-1`, tap#1447 step 3). | Edges via `create_edge()`, not a row write. |
| req-tap-cares-collector-job-sole-writer-5 | No update_fields Gymnastics | Proposed | The task body uses ordinary service-layer patches; no `update_fields=[...]` workarounds for concurrent writers, because there are no concurrent writers. | |
| req-tap-cares-collector-job-sole-writer-6 | No Long-Lived Stale Instance | Proposed | The task body does not hold a `CollectionJob` ORM instance across `collector.run()`. Each patch operates on a fresh service-layer round trip. | |
| req-tap-cares-collector-job-sole-writer-7 | Stuck-Job Reaping Superseded | Superseded | Uncatchable task death was acknowledged here as an unsolved case, deferred to a future stuck-job sweep. Superseded by `req-tap-cares-collector-job-reaper` (tap#471), which is that sweep. | |

## CollectionJob Stale-Run Reaper
----
RID: `req-tap-cares-collector-job-reaper`

Status: `Implemented`

The stuck-job sweep `req-tap-cares-collector-job-sole-writer-7` deferred: the derive steps that say a `running` CollectionJob's task can no longer possibly reach its own close.

> **One sweep (tap#1447 step 2, `req-tap-cares-run-collection-job-3`).** A `CollectionJob` is a run, so the run mop-up (`req-tap-cares-run-mopup`) is what closes a dead one: `abandoned`, `closed_by = mop_up`, `failure_kind = abandoned`, through the conditional close from `running` under the row lock, using the derive steps below unchanged. The reaper keeps no status write of its own, and a job its task has not started (`running` with `task_started_at` empty) is judged as a `READY` reservation was. Where the text below says "reaped", read "abandoned by the mop-up"; `-3` and `-6` are replaced as their rows say.

#### Why this exists

`unified-systems-com/tap#471`, observed three times before this existed (2026-09-11, -15, -26): a steady_queue worker dies mid-task — a container restart, a connection-exhaustion prune — and the `CollectionJob` row it opened sits at `RUNNING` forever, because the only writer that would close it out is the thing that died. The scheduler's single-flight guard (`req-tap-cares-scheduler-concurrency-2`) then reads that row as an active run and refuses every subsequent fire for the same schedule — correctly, given what the row says; the row is what is wrong. Every occurrence up to now required a person to notice the collector had gone quiet and patch the row by hand.

#### Implementation

`tap_cares.services.reaper._reap_stale_collection_jobs()` runs at the top of `evaluate_tick`, once per scheduler tick (every minute), before any schedule's `_active_run_count` is read — so the tick that reconciles a stale row and the tick that fires a new run off the newly-freed slot can be the same tick. This also covers "at startup": the scheduler's first tick fires within a minute of the process coming up, with no separate boot-time hook needed.

For each `running` CollectionJob, in order (derive, never re-decide from scratch):

1. **A steady_queue `FailedExecution` for its task** — the task genuinely failed (`ProcessPrunedError` from steady_queue's own maintenance, or any other) and nothing reconciled the row. Reaped with that error as the reason.
2. **No steady_queue `Job` record for its `task_result_id` at all** — pruned, or the id never resolves. Reaped, naming the id.
3. **The `Job` record says `finished_at` is set**, but no failure — the task completed and neither terminal patch shows for it (a body that raised past its own `except`, or died in the gap between `ClaimedExecution.finished()` and this check). Reaped.
4. **A live `ClaimedExecution`, but its claiming process's heartbeat is older than `steady_queue.process_alive_threshold`** — derived from steady_queue's own constant, not a second copy of the number, and checked every tick rather than waiting on steady_queue's own maintenance timer (staggered from whenever the current supervisor started, so it can lag well past the threshold after a restart). Reaped, naming the pid and last heartbeat.
5. **None of the above** — still genuinely claimed and alive, or not yet picked up and within a timeout — left alone.

A `task_result_id` steady_queue's tables have nothing to say about at all (a different backend, or a row old enough to predate this reconciliation) falls back to a flat age check: `task_started_at` (or `started_at`, or `created_at`) older than 30 minutes with nothing above resolving it is reaped on age alone.

Reaping patches the row through the same write path the task body itself uses (`tap_cares.tasks._patch_job`, under the `tap_cares.collector` program actor) — `status=FAILED`, `finished_at=now`, and a `summary` prefixed `Reaped:` naming the specific reason, so the run history distinguishes a reap from an ordinary collector failure without losing which one happened.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-job-reaper-1 | Runs Every Tick, No Second Recurring Task | Implemented | Called from `evaluate_tick`, not a second `@recurring` declaration — `tap_cares/tests/test_recurring_uniqueness.py` (`req-tap-cares-task-backend-recurring-scope-4`) forbids a second one. | |
| req-tap-cares-collector-job-reaper-2 | Derives From steady_queue, Never Guesses | Implemented | A `FailedExecution` or a `Job.finished_at` steady_queue already recorded is read, not re-derived; the process-alive check reuses `steady_queue.process_alive_threshold` rather than a second constant. | |
| req-tap-cares-collector-job-reaper-3 | Named Reason, Not A Bare Status Flip | Superseded | Every reap writes a `summary` beginning `Reaped:` naming which of the derive steps fired — a `FailedExecution` error, a stale heartbeat with its pid, or the flat-age backstop. | Superseded by `req-tap-cares-run-collection-job-3` (tap#1447 step 2): the mop-up's abandon writes `failure` beginning `Abandoned: its task is dead:` with the same named reason. |
| req-tap-cares-collector-job-reaper-4 | Frees The Schedule In The Same Tick | Implemented | Reaping runs before `_active_run_count` is read for any schedule this tick, so a freshly-reaped row does not block that same tick's fire. | |
| req-tap-cares-collector-job-reaper-5 | Live Runs Are Never Touched | Implemented | A row with a `ClaimedExecution` whose process heartbeat is within threshold is left alone; the function does not race a task that is actually still running. | |
| req-tap-cares-collector-job-reaper-6 | Row Locked Through The Re-Check And The Write | Superseded | The re-read between the `RUNNING` scan and the write takes `select_for_update()` and holds it inside one transaction through the reap write; the task body's own terminal patch (an `UPDATE` on the same row) blocks on that lock rather than interleaving with it, so whichever write is real is never silently overwritten by the other. | A plain re-read without holding a lock through the write narrows this window but does not close it — the task body's patch can still land in the instant between the read and the write (Grok, PR# 845 - tap, round 3). The lock closes it: either the task body wrote first and the re-check sees its terminal state and backs off, or the reap wins the lock, writes, and commits first, and the task body's write is queued behind it and lands after — overwriting the reap with the real terminal state. **Superseded by `req-tap-cares-run-collection-job-3` and `req-tap-cares-run-lifecycle-3` (tap#1447 step 2):** both closes are now conditional from `running` under the row lock, and terminal is sticky, so a task body that resumes after the abandon writes nothing. |
| req-tap-cares-collector-job-reaper-7 | One Bad Row Cannot Cancel The Sweep Or The Tick | Implemented | An exception evaluating or reaping one row is logged and that row is skipped; every other row, and every schedule's own evaluation later in the same tick, still runs. | The reaper sits ahead of `_active_run_count` for every schedule; an unhandled exception here would otherwise cancel every fire behind it too. |

## Collector HAS_COLLECTION_JOB Edge
----
RID: `req-tap-cares-collector-job-edge`

Status: `Implemented`

The relationship between a collector capability and a collection job is represented as:

```text
Collector --HAS_COLLECTION_JOB--> CollectionJob
```

This edge preserves the philosophical shape of the collector subsystem: `Collector` is the root capability node, and collection jobs are run instances owned by that collector.

tap-cares collector execution creates the `CollectionJob` node and the `HAS_COLLECTION_JOB` edge when it starts a collector run. Collector modules do not create this edge directly.

The `HAS_COLLECTION_JOB` edge should be a normal TAP edge type declared by tap-cares, with appropriate constraints so its source is `collector` and its target is `collection_job`.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-job-edge-1 | HAS_COLLECTION_JOB Edge Type | Implemented | tap-cares declares a `HAS_COLLECTION_JOB` edge type for Collector to CollectionJob relationships. | Registered programmatically in `TapCaresConfig.ready()` via `register_edge_type_constraints` (first-party apps don't use the plugin manifest). |
| req-tap-cares-collector-job-edge-2 | Direction | Implemented | The edge direction is `Collector --HAS_COLLECTION_JOB--> CollectionJob`. | |
| req-tap-cares-collector-job-edge-3 | Runtime Owned | Implemented | tap-cares collector execution creates the edge; collector modules do not create it directly. | Edge creation site lands with the orchestration service in Phase 5. |
| req-tap-cares-collector-job-edge-4 | Constrained Endpoints | Implemented | The edge type constrains source to `collector` and target to `collection_job`. | Strict rejection of disallowed endpoints depends on `tap_grid`'s Permission Union model: target node types must opt into `INBOUND_EDGES` constraints to actively block. The edge-type registration documents intended endpoints. |

## CollectionJob Lifecycle Status
----
RID: `req-tap-cares-collector-job-lifecycle`

Status: `Implemented`

`CollectionJob.status` is the run convention's state (`req-tap-cares-run-collection-job`, `req-tap-cares-run-lifecycle` in `spec-tap-cares-run.md`): `running`, `complete`, `failed` or `abandoned`, from `RunStatus`. It no longer mirrors Django's `TaskResultStatus`.

`run_collection` creates the job `running`, its own owner, with `started_at` set. `running` covers it from kickoff to close, queued or executing: a job its task has not started yet is `running` with `task_started_at` empty. The `run_collector` task body writes `task_started_at` when it starts the run, only while the row is still `running`, and at task end closes it `complete` or `failed` with the conditional close from `running` (`closed_by = run`). The run mop-up closes a job whose task died `abandoned` (`closed_by = mop_up`). These are the only writers — see [CollectionJob Sole-Writer Invariant](#collectionjob-sole-writer-invariant). The collector module class does not update job status directly and does not receive a CollectionJob handle.

> **Replaced (tap#1447 step 2, owner ruling 2026-11-30, Q101b).** Before this change the states were `READY`, `RUNNING`, `FAILED` and `SUCCESSFUL`, mirroring Django Tasks. The cutover was clean: the migration replaced the stored values in place, and no code path reads the old ones (`req-tap-cares-run-collection-job-2`). Whether a run did what it was asked is not a status: it becomes the run report's `conclusion` (`req-tap-cares-run-conclusion`) in the next build step.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-job-lifecycle-1 | Django Status Values | Superseded | `CollectionJob.status` uses only `READY`, `RUNNING`, `FAILED`, and `SUCCESSFUL` (uppercase) in v0, matching `django.tasks.base.TaskResultStatus`. | Superseded by `req-tap-cares-run-collection-job-2` (tap#1447 step 2): the run states. |
| req-tap-cares-collector-job-lifecycle-2 | Runtime Updates Status | Implemented | tap-cares collector execution updates `CollectionJob.status` from task lifecycle changes. | Update site lands with the Django Tasks runtime in Phase 5. |
| req-tap-cares-collector-job-lifecycle-3 | Module Does Not Update Status | Implemented | Collector module classes do not directly mutate `CollectionJob.status`. | Enforced by contract: `CollectorBase.run` returns `None` and has no access to the `CollectionJob` instance. |
| req-tap-cares-collector-job-lifecycle-4 | Lifecycle Timestamps | Implemented | tap-cares records enqueued, started (`started_at` at kickoff, `task_started_at` when the task starts the run), and finished timestamps on the CollectionJob when available. | Timestamp-writing call sites land with the Django Tasks runtime in Phase 5. |
| req-tap-cares-collector-job-lifecycle-5 | TAP-Specific States Deferred | Superseded | TAP-specific job states are not part of v0 and require future requirements once tap-cares supports runner backends beyond the hardcoded Django task runner. | Superseded by `req-tap-cares-run-collection-job` (tap#1447 step 2): the states are the run convention's, owned by `tap_cares.runs`. |
| req-tap-cares-collector-job-lifecycle-6 | TextChoices Enum | Superseded | `CollectionJob.status` is backed by a `models.TextChoices` enum with uppercase stored values and title-case display labels (`READY`/`"Ready"`, `RUNNING`/`"Running"`, `FAILED`/`"Failed"`, `SUCCESSFUL`/`"Successful"`). | Superseded by `req-tap-cares-run-collection-job-2` (tap#1447 step 2): `RunStatus`, lowercase values, title-case labels. |
| req-tap-cares-collector-job-lifecycle-7 | Enum Owned By tap-cares | Implemented | The Status enum is owned by tap-cares, not imported from `django.tasks`. | Since tap#1447 step 2 it is `tap_cares.runs.RunStatus`, shared with every run type. |

## Collector Version On The Run
----
RID: `req-tap-cares-collector-version`

Status: `Proposed`

Every run records which collector code performed it. A collector can change without its plugin changing in any way a reader can see, and its output can change meaning without its shape changing, so a run states two things: the build that ran, which core stamps, and a version the collector's author sets. A row reaches both through the batch that last changed or last saw it, and from that batch to the run. Nothing is added to the entity row or to any plugin table.

### Status Details
Proposed; nothing is built. Issue# 1307 - tap holds the rulings and the comparison with about 25 other systems, made on 2026-11-21 in one research pass over primary documentation and relayed in summary. The authored number is added to every collector in the collector sweep (Issue# 1289 - tap).

This text was corrected on 2026-11-23 after a read of the code it will land in, so that each rule says what the code can do. The owner accepted every correction on Issue# 1284 - tap, among them two rulings of substance: only a registered class's own body declares `COLLECTOR_VERSION`, with no inheritance (rule 1), and the lifecycle batch that records reconcile retirements is stamped too (rule 7). What the read found, by file (read, not run):

- At the task-start write the collector class is not loaded yet: the task body patches the job first and resolves the `collector` node and its class afterwards (`tap_cares/tasks.py`, `_run_collection_job`). Rule 3 reorders it.
- The boot record (`tap_boot/record.py`) is a log of one boot and pins nothing a worker can read. What a worker can read is the installed distribution's PEP 610 commit, which `tap_plugins/report.py` already reports. Rule 2 uses that.
- `export_grid` never writes out an existing batch: it mints a new one with metadata from its caller (`tap_grid/grift/exporter.py`). So an export cannot carry a batch's `metadata.collector`; the earlier sentence saying it does is removed and the question is deferred to the GRIFT forms.
- `Batch.metadata` already holds `reconcile_config`, `completeness`, `removals` and `arm_reconcile`, none protected. `collector` is the first reserved key.
- A run that re-submits a batch it already produced links to it a second time with disposition `skipped` (`tap_cares/tasks.py`). Rule 9 names the `imported` edge.
- The lifecycle batch is opened by `run_collection` before the job is enqueued (`_open_lifecycle_batch`, `tap_cares/services/__init__.py`), so it exists before any worker has loaded the collector class. The worker receives its id in the task payload and verifies it as the job's (`_is_lifecycle_batch_of`: `Batch.source` is `tap_cares.collector` and the job's spine `last_changed_batch_id` is that batch) before it scopes any write. Rule 7 stamps that open batch; it cannot be stamped when it opens.
- The batches a run imports commit through `grift_import` before the task body links them to the job; `_link_produced_batches` (`tap_cares/tasks.py`) is best effort, and a claim that fails is logged and recorded on the job, never rolled back. So a batch a run on this grid produced can have no `PRODUCED_BATCH` edge. Rule 9 reads that absence as unknown.
- `CollectionJob`'s committed version record (`tap_cares/tap_cares.model_versions.json`) holds its current fields, and the fingerprint guard fails on six new columns at an unchanged version. No grid exists before 0.5.0 (owner ruling, Issue# 1284 - tap), so the record is rebuilt at version 1 with the new fields, not raised to 2.

Not read: `tap_cares/dev_validation.py`, `tap_cares/guards/`, and the tests of `req-tap-cares-collector-job-sole-writer`, which may pin the task body's write order. Not checked: whether one Gryphon query can follow a row's batch pointer to the batch node and on to the run.

What the comparison supports: wherever work happens in discrete executions the run is the usual place for a code version, and no batch tool found puts one on rows. An automatic build identity beside an authored version has precedent in Dagster, Prefect and dbt. What it warns of: no system found has a guard that forces an authored number to be raised, and Dagster documents both failures, a number forgotten and a derived one that changes on a cosmetic edit. Rule 4 is the answer to the first.

### Implementation

| Field on `CollectionJob` | Type | Meaning |
| --- | --- | --- |
| `collector_version` | integer, nullable | The version the collector's author declares (rule 1). |
| `plugin_slug` | short text | The plugin that provides the collector. |
| `plugin_release` | short text | That plugin's release version, from its manifest's `plugin_version`. |
| `plugin_commit` | short text | The commit the installed distribution was built from (PEP 610 `direct_url.json`). Empty when it records none. |
| `source_hash` | short text | A hash of the collector's source (rule 4). Empty when it could not be read. |
| `source_versions` | JSON object, nullable | What the collector says about the versions of the sources it read (rule 5). |

1. Every collector class registered with the collector registry declares an authored integer version, `COLLECTOR_VERSION`, of 1 or more, **in its own class body**. A value inherited from a parent class does not count: a collector that subclasses another's states its own number, because its output can change meaning when its parent's does not. A class that is not registered (an abstract base) is not asked. The author raises the number when the collector's output changes meaning: a field filled from a different place, a unit or convention changed, an object keyed differently, something collected before and no longer. A change that leaves the output as it was does not raise it.
2. The build is stamped by core and declared by nobody: the plugin's slug, its manifest's `plugin_version`, and the commit the installed distribution records under PEP 610. A plugin installed from an index records no commit, and the field is empty.
3. The task body resolves the `collector` node and loads its class before its task-start write, and writes rule 1's and rule 2's values in that same write. That is the code about to run, which a value copied at enqueue time or from the `collector` node might not be. A run whose node or class cannot be resolved has the fields empty and fails as it does today. `req-tap-cares-collector-job-sole-writer` is unchanged: the task body is still the only writer.
4. The run also records a hash of the collector's source. The files hashed are the package directory the class's module lives in when that module is part of a package of its own, otherwise the module's one file; data files in that directory are included; parent packages are not followed. Excluded, so that running or importing the collector never changes its hash: `__pycache__` directories, compiled bytecode (`.pyc`, `.pyo`), and runtime output, any file a run, a test or the interpreter writes into the directory (logs, caches, temporary files) rather than one the source tree ships. Each file's bytes are hashed with SHA-256, the relative paths sorted, and one SHA-256 is taken over the sorted list of path and hash pairs. The same rule serves an installed wheel and a development checkout. A file that cannot be read leaves the field empty and never fails a run. The hash gates nothing. It is the only check on a forgotten rule 1, because two runs with the same authored number and different hashes are visible as such, and it tells apart development builds that share a release number.
5. A collector may state the version of each source it read, as the source reports it: an API version header, a product version, a schema date. It is optional. It is an object from a name the collector chooses for the source to a short text value, written with the run's other results, and it is empty when the collector states none. Core never fills it.
6. Each batch a run produces carries a copy of what a reader needs to know which collector wrote it: the collector's registry key, its authored version, the plugin's slug and the plugin's release, under the key `collector` in the batch's existing `metadata` field. The collector's GRIFT import surface (`CollectorBase.submit_grift`) writes it when it imports the batch. No column is added to the batch. A collector's own document that already sets `metadata.collector` is refused: the key is core's statement, not the author's.
7. The run's lifecycle batch, under which the reconcile phase retires rows, carries the same copy. That batch is opened by `run_collection` before the job is enqueued, before any class is loaded (Status Details), so the copy is not written when it opens. The task body writes it onto the already-open batch: after it has verified the batch as the job's (`req-tap-cares-collector-run-collection-16`) and loaded the collector class (rule 3), in the task-start write. It adds the `collector` key to the batch's `metadata` and changes nothing else about the batch; its opening time (`started_at`) and its other metadata keys are preserved. A payload whose batch does not verify runs unscoped, as today, and no batch is stamped. A run whose class cannot be loaded leaves the lifecycle batch without the key.
8. Outside rules 6 and 7, a caller that opens a batch with `collector` in its metadata is refused. A batch that arrives inside a GRIFT document written elsewhere keeps the key as the document wrote it: that is the other grid's statement, and the importer keeps it, does not check it, and creates no run, no `PRODUCED_BATCH` edge and no other local record from it. No exporter produces such a document today (see Status Details).
9. A row reaches the version through the pointers on its spine (`req-grid-entity-batch-pointers` in `tap_grid/specs/spec-grid-entity.md`): from `last_changed_batch_id` or `last_observed_batch_id` to the batch, then to the run by one of two traversals, depending on the batch.
   - **An imported batch** reaches the run along its inbound `PRODUCED_BATCH` edge with disposition `imported`, to the run that first imported it. A batch also linked with disposition `skipped` keeps the first run's stamp.
   - **A lifecycle batch** has no `PRODUCED_BATCH` edge. It reaches its run through the job's verified association: the `collection_job` whose spine `last_changed_batch_id` is that batch, with the batch's `source` `tap_cares.collector`, the same two facts `_is_lifecycle_batch_of` checks (`req-tap-cares-collector-run-collection-16`). The batch's `metadata.collector` (rule 7) carries the version without the traversal.

   The edge, or the verified association, from a run on this grid is what says a collector ran here; the key alone never does. A missing `PRODUCED_BATCH` edge means attribution unknown, never foreign: imported batches commit before the edge is linked, and a failed link is not rolled back (Status Details), so a batch with no edge may be this grid's own run's. If it carries the key, a collector is claimed, by a run here whose link failed or by another grid, and the grid cannot tell which. If it carries no key (an analyst's edit, a document written by hand, grid maintenance, or a run from before rule 6), nobody states a collector. The fix is a durable binding of batch to run written inside the import's own transaction; it is not built, and until it is no rule here infers foreign origin from a missing edge.
10. Plugin validation reports a registered collector class with no `COLLECTOR_VERSION` in its own body as an info-severity note worded as a warning, as `event-time-declarations` does, because every plugin repository's CI runs validation with `--strict`. With `TAP_REQUIRE_COLLECTOR_VERSION=1` it fails. A value that is not an integer of 1 or more fails in both modes. The switch becomes the default in the collector sweep (Issue# 1289 - tap).
11. `CollectionJob`'s new fields change its recorded definition. Its version record is rebuilt at version 1 with them, under the owner ruling that no grid exists before 0.5.0 (Issue# 1284 - tap).
12. A run recorded before this requirement is built has these fields empty. They are not filled in afterwards.
13. The configuration a run used is not part of this requirement. It is recorded beside these fields by `req-tap-cares-runconfig-traceability` (`spec-tap-cares-run-configuration.md`).

### Development
One number for a collector is coarser than some comparable systems keep: Dagster versions each asset and Airbyte scopes a breaking change to a stream. It matches SARIF and the SBOM formats, and it fits a grid where the unit of re-collection is a run. A finer grain can be added later as a second declaration without changing what a run records.

The batch copy uses the existing `metadata` field and not a new column because the field already travels in a GRIFT batch payload and needs no migration of the batch table; a reserved key gives it a fixed place inside a field that is otherwise free-form.

pip's `RECORD` file was considered for the source hash: it holds a hash per installed file. It is absent or stale for an editable install, which is where the hash matters most, so rule 4 hashes the files themselves the same way in both cases.

Whether an export carries a batch's `metadata.collector` is deferred to the GRIFT forms. Copying it onto the batch an export mints would have a capture of many batches claim one collector, which would be false.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-version-1 | Declared In Its Own Body | Proposed | A registered collector class with no `COLLECTOR_VERSION` in its own body, or with one only inherited, is reported by plugin validation as an info note naming the class, and fails it under `TAP_REQUIRE_COLLECTOR_VERSION=1`; `0`, `True` and `"2"` fail in both modes. | Staged per rule 10 |
| req-tap-cares-collector-version-2 | Run Records Both | In Development | After a run, its `collection_job` node holds the collector's authored version, the plugin's slug and release, and the installed distribution's commit when it records one. | |
| req-tap-cares-collector-version-3 | Stamped From Loaded Code | In Development | A run whose collector class changed version between enqueue and start records the version of the class the worker loaded, in its task-start write. | |
| req-tap-cares-collector-version-4 | Source Hash Gates Nothing | In Development | Two runs of one collector at one authored version with different source record different hashes, and both succeed; a source file that cannot be read leaves the hash empty and the run succeeds. | |
| req-tap-cares-collector-version-5 | Source Versions Are Optional | Proposed | A run whose collector states a source version records it under the name given; a run whose collector states none has the field empty. | |
| req-tap-cares-collector-version-6 | Batch Describes Itself | In Development | Every batch a run imports has `metadata.collector` naming the collector's key, authored version, plugin slug and release, and the document's other `metadata` keys survive. | Export deferred to the GRIFT forms |
| req-tap-cares-collector-version-7 | Local Writes Of The Key Are Refused | In Development | A caller that opens a batch outside rules 6 and 7 with `collector` in its metadata is refused; a collector document that sets `metadata.collector` itself is refused. | |
| req-tap-cares-collector-version-8 | Reached From A Row | Proposed | From any row a collector's import last changed, the authored version of the run that changed it is reached by query, following the batch's inbound `PRODUCED_BATCH` edge with disposition `imported`. | One query or two; a lifecycle batch is `-11` |
| req-tap-cares-collector-version-9 | Earlier Runs Left Empty | Proposed | Adding the fields leaves every existing run with them empty. | |
| req-tap-cares-collector-version-10 | Carried Claim Makes No Local Run | Proposed | Importing by hand a document whose batch sets `metadata.collector` keeps it as written and creates no `collection_job` node and no `PRODUCED_BATCH` edge; a query from one of its rows reaches the claim on the batch and no run. | |
| req-tap-cares-collector-version-11 | Retirements Reach The Version | Proposed | A row retired by a run's reconcile phase reaches that run's authored version through its lifecycle batch's `metadata.collector`, and reaches the run through the `collection_job` whose verified `last_changed_batch_id` is that batch, with no `PRODUCED_BATCH` edge involved. | Owner ruling, Issue# 1284 - tap; rule 9 |
| req-tap-cares-collector-version-12 | Fingerprint Record Rebuilt | Proposed | The fingerprint guard passes with `CollectionJob`'s new fields recorded at version 1. | |
| req-tap-cares-collector-version-13 | Lifecycle Batch Stamped In Place | In Development | A run's lifecycle batch, opened at enqueue, carries `metadata.collector` from the class the worker loaded in the task-start write, with its `started_at` and its other metadata keys unchanged; a run whose lifecycle batch does not verify stamps no batch. | Rule 7 |
| req-tap-cares-collector-version-14 | A Missing Link Is Unknown | Proposed | A run imports a batch and its `PRODUCED_BATCH` link fails: the batch keeps `metadata.collector`, the job records the failed claim, and a query from one of the batch's rows reports the collector as claimed with the run unknown, never as another grid's. | Rule 9 |
| req-tap-cares-collector-version-15 | Bytecode And Output Not Hashed | Proposed | Two runs of one collector, the second after its directory has gained `__pycache__`, `.pyc` files and a log file, record the same source hash. | Rule 4 |

## Collector Failure Mode
----
RID: `req-tap-cares-collector-failure-mode`

Status: `Proposed`

> **Extended (owner ruling 2026-11-30, Q101c; tap#1447 step 3).** Raising stays how a collector fails its code, and whether a run did what it was asked is its stated `conclusion` with per-scope terminal status (`req-tap-cares-run-conclusion`), so a run that read part of its scope concludes `partial`, not `complete` with warnings. The run's summary and diagnostics are its report's.

How a collector signals a failed run is a framework convention, not a per-collector decision. Individual collectors specify *which conditions* trigger failure (their safety checks, threshold values, vocabulary of error codes) but they all use this single protocol to communicate failure to the runtime.

#### Failure protocol (collector side)

To fail a run, a collector (`req-tap-cares-run-report`, tap#1447 step 3):

1. Records structured error diagnostics on its context, `ctx.report.error(site, message_code, message, *, message_data=...)`, one or more times. Each traces to a source location via its 4-hex `site` token.
2. Raises a Python exception out of `run(ctx)`. The exception terminates the run; control returns to the task body, which seals the context's report and closes the run.

A run that read part of what it was asked to read and finished does not raise: it ends the affected scopes `partial` or `failed` and concludes `partial` (`req-tap-cares-run-conclusion`). A collector may set its summary (`ctx.report.set_summary(...)`) with what went wrong; when it does not, core derives one (`req-tap-cares-collector-failure-mode-3`).

Whether a particular error diagnostic must be paired with a raise is a per-collector decision. Collectors are encouraged to record every detectable error in a single pass and raise once at the end, so the operator gets a complete picture. Recording a diagnostic never raises on its own.

#### Failure protocol (runtime side)

The `run_collector` task body:

1. Catches any exception raised by `run(ctx)`, keeping only its scrubbed text.
2. Seals the context's report (`req-tap-cares-run-report`, "Sealing") and writes it in the one conditional close from `running`: `status = failed`, `conclusion = failed`, `conclusion_reason` the exception's `failure_kind` or `error`, the report with every diagnostic and scope the run recorded before it raised (`req-tap-cares-run-report-3`), and `self_test`. The batches it produced are linked first, so partial progress stays visible.
3. Re-raises, scrubbed, so Django Tasks' own failure machinery sees the failure.

#### What this guarantees

- One close per run, carrying everything the context held when the code raised.
- The report's diagnostics and its summary come from the same context at the same moment, so they cannot disagree about what failed.

#### What this does not guarantee

- That a particular error code halts the run. That's per-collector policy; collectors signal "abort" by raising, not by recording an error.
- That anything the context held survives uncatchable process death (segfault, OOM, `kill -9`). The task body never runs in that case; the job sits at `running` until the run mop-up abandons it with a report of its own (`req-tap-cares-run-collection-job-3`, `req-tap-cares-run-report-5`).

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-failure-mode-1 | record_error + Raise Is The Protocol | Proposed | A collector fails a run by recording error diagnostics on `ctx.report` and then raising an exception. The task body catches it and seals what the context holds. |  |
| req-tap-cares-collector-failure-mode-2 | Single Terminal Write | Proposed | Failure produces exactly one terminal-state write to `CollectionJob`, the conditional close carrying `status = failed`, the conclusion and the sealed report. | See `req-tap-cares-collector-job-sole-writer`. |
| req-tap-cares-collector-failure-mode-3 | Failure summary precedence | Proposed | On failure core gives the run report a `summary` when the collector set none, in this precedence: (1) the collector's own `ctx.report.set_summary(...)`, (2) a count-derived `"Failed with N error(s)"` from the report's error diagnostics, (3) the exception's scrubbed class and message (`req-tap-cares-run-report`, tap#1447 step 3). | Replaces the prior "count-always-wins" pattern; the collector now owns the summary on both success and failure. |
| req-tap-cares-collector-failure-mode-4 | Framework Does Not Auto-Halt | Proposed | Recording an error diagnostic does not raise. Per-collector policy decides whether a recorded error halts the run. |  |
| req-tap-cares-collector-failure-mode-5 | Re-Raise For Task Backend | Proposed | The task body re-raises after writing FAILED state so Django Tasks' own failure machinery sees the failure. | |
| req-tap-cares-collector-failure-mode-6 | Plugin Specs Reference This | Proposed | Per-collector safety specs (KSI, future Emitter receivers, etc.) describe their own check vocabulary and policy but reference this requirement for the failure-signaling protocol instead of re-specifying mechanics. | |
| req-tap-cares-collector-failure-mode-7 | Collectors Set summary On Success | Implemented | Collectors should set the report's summary (`ctx.report.set_summary(...)`) near the end of a successful run with a human-readable one-liner describing what landed (counts, identifiers, "no changes"). Core stores it in the report verbatim; empty is allowed. | Mirrors the failure-side precedence in `-3`; keeps the collector as the single source of truth for the summary on both outcomes. |

## Collection Job Status Messages And Logs
----
RID: `req-tap-cares-collector-job-logs`

Status: `Backlog`

> **Answered (owner ruling 2026-11-30, Q101).** The durable record of how a run went is the run report (`req-tap-cares-run-report`). Progress in flight is advisory and never its source (`req-tap-cares-run-progress`, built 2026-12-03).

Richer in-process job status messages, logs, warnings, and incremental progress events are deferred.

Django Tasks exposes coarse lifecycle information, but it does not provide a native progress/event stream for arbitrary task status messages. v0 therefore records coarse lifecycle state on `CollectionJob` and leaves detailed status/log emission for a later design.

Future work should define whether status messages and logs are modeled as separate grid nodes, edge-linked events, backend log records projected onto the grid, or a stricter isolated process message channel.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-job-logs-1 | Backlog Requirement Exists | Backlog | Rich collection job status/log/event emission is tracked as a named backlog requirement. | |
| req-tap-cares-collector-job-logs-2 | Not Required For v0 | Backlog | v0 collector execution is not required to emit incremental status messages or logs. | |
| req-tap-cares-collector-job-logs-3 | Future Grid Shape Required | Backlog | Future status/log work must define how messages become visible on the grid. | |

## Strict Collector Isolation
----
RID: `req-tap-cares-collector-strict-isolation`

Status: `Backlog`

Strict collector isolation is a future execution mode that enforces collector boundaries with operating-system or process-level controls.

The goal is to run collectors in an isolated environment that cannot mutate TAP graph state directly. A strictly isolated collector should receive serialized configuration, read TAP only through approved narrow APIs, and return through a validated result channel.

Possible implementation directions include:

- separate OS process per collector run
- distinct host user for collector execution
- restricted environment variables and credentials
- no Django database write credentials
- search-only TAP API token or equivalent read-only capability
- host-supported filesystem and network restrictions
- process-level kill controls

Strict isolation is not required for v0 collector execution. The v0 module and config contracts should, however, remain compatible with this future mode.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-strict-isolation-1 | Backlog Requirement Exists | Backlog | Strict collector isolation is tracked as a named backlog requirement. | |
| req-tap-cares-collector-strict-isolation-2 | No Write Credentials | Backlog | Isolated collectors do not receive Django database write credentials. | |
| req-tap-cares-collector-strict-isolation-3 | Approved Read Only | Backlog | Isolated collectors read TAP state only through approved search/read surfaces. | |
| req-tap-cares-collector-strict-isolation-4 | Serialized Config | Backlog | Isolated collectors receive JSON-safe serialized configuration. | |
| req-tap-cares-collector-strict-isolation-5 | Validated Return Channel | Backlog | Isolated collector output returns through a validated channel owned by tap-cares. | |
| req-tap-cares-collector-strict-isolation-6 | Kill Controls Considered | Backlog | Strict isolation design includes process-level termination controls or explicitly rejects them with rationale. | |

## Shared Collector Runtime Helpers
----
RID: `req-tap-cares-collector-runtime-helpers`

Status: `Backlog`

Standard collector tasks — cloning a git repo, fetching a URL, unpacking an archive, parsing a known file format — should be available as shared helpers so each new collector does not reimplement them. The Collector Module Class spec already nods at this direction ("Reusable behavior belongs in tap-cares collector runtime helpers and shared base classes, not in plugin-specific factory setup"); this requirement names the surface and defers its construction until concrete duplication appears.

The proposed shape is composition-first, not inheritance:

- Helpers live in a `tap_cares/helpers/` package, one module per concern (e.g. `git.py`, `http.py`, `archive.py`).
- Collectors discover helpers through ordinary Python imports (`from tap_cares.helpers.git import clone`). No registry — helpers are utilities, not pluggable interfaces, and do not need to be addressable from grid data the way collectors are.
- Helpers are functions returning small dataclasses. No singletons, no module-level state.
- Helpers accept what they need as keyword arguments (tmpdir paths, log sinks, secrets, retry policy) rather than reaching into a global context.

Plugin-local helpers may live in `plugins/<slug>/helpers/`. They graduate to `tap_cares/helpers/` when a second collector needs the same capability. This "wait for N=2" discipline keeps the shared surface small and grounded in real reuse.

An open design question that this requirement deliberately defers: whether collectors should receive a `CollectorContext` object that bundles tmpdir lifecycle, a log sink that feeds `CollectionJob.results`, secret resolution, and retry/rate-limit policy. The first two helpers (likely `git.clone` and `http.fetch`) should accept raw kwargs; the context shape, if it materializes, should be crystallized only after three concrete collectors agree on what they actually need passed in.

This work is explicitly **not blocking v0**. The first concrete collector (FedRAMP 20x KSI) hardcodes its behavior; helpers become valuable when the second and third collectors arrive and start duplicating each other. Until then, prefer copy-paste over premature abstraction.

A subclass-based `CollectorBase` extension (e.g. a `GitCollectorBase` that owns clone + checkout lifecycle) is explicitly **not** the v0 direction. Inheritance designed off a single concrete collector tends to misfit the next one; the helper-composition path stays open to crystallizing into a base class later, but does not force the shape early.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-collector-runtime-helpers-1 | Backlog Requirement Exists | Backlog | Shared collector runtime helpers are tracked as a named backlog requirement. | |
| req-tap-cares-collector-runtime-helpers-2 | Helpers Package Location | Backlog | Shared collector helpers live in `tap_cares/helpers/`, one module per concern (e.g. `git.py`, `http.py`, `archive.py`). | |
| req-tap-cares-collector-runtime-helpers-3 | Plain Import Discovery | Backlog | Collectors discover helpers through ordinary Python imports. No registry, no scope:key lookup, no grid-driven helper resolution. | |
| req-tap-cares-collector-runtime-helpers-4 | Function-First Shape | Backlog | Helpers are functions returning small dataclasses. Reusable subclass bases of `CollectorBase` are not added until at least three concrete collectors demonstrate a shared lifecycle. | |
| req-tap-cares-collector-runtime-helpers-5 | Kwargs Not Globals | Backlog | Helpers accept tmpdir paths, log sinks, secrets, and policy via keyword arguments rather than reaching into a shared global or module-level context. | |
| req-tap-cares-collector-runtime-helpers-6 | CollectorContext Deferred | Backlog | A bundled `CollectorContext` object passed into collectors is explicitly deferred until at least three concrete collectors agree on its contents. | |
| req-tap-cares-collector-runtime-helpers-7 | Promotion On Reuse | Backlog | Plugin-local helpers in `plugins/<slug>/helpers/` are promoted to `tap_cares/helpers/` only when a second collector adopts them. | |
| req-tap-cares-collector-runtime-helpers-8 | Not Required For v0 | Backlog | v0 collector execution is not required to use or provide shared helpers. The first concrete collector (FedRAMP 20x KSI) hardcodes its behavior. | |

## Future

- Define collection job status/log/error nodes and edges beyond coarse lifecycle status.
- Define richer collection result records and job-to-batch graph relationships.
- Define management surfaces for collectors and collection jobs.
- Build out shared collector runtime helpers once a second concrete collector demonstrates the duplication pattern (see [Shared Collector Runtime Helpers](#shared-collector-runtime-helpers)).
