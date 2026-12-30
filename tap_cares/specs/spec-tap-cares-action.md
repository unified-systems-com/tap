# tap-cares Action Specification

## Philosophy

An action is a unit of work that runs against the grid. It is the third schedulable CARES component, beside the collector and the emitter. A collector brings data in from an outside system. An emitter sends data out to one. An action does the work that is neither: it reads what the grid holds, applies logic that is hard to state as configuration, and writes the result back. Tying one source's records to another's, deciding which source has authority over a value, and building a report from the grid and storing it as a file are all actions.

**An action is self-contained and inward-facing by convention, not by code** (owner ruling 2026-12-04). Core does not confine an action. It may name a secret, call an outside system, call a model, and write any node or edge its actor is allowed to write. The convention is for the author: make an action a processing step over the grid, and reach for a collector when the work is to gather data and an emitter when it is to send data out. Collectors and emitters stay separate components because each has a narrow, definite shape that security guarantees can be attached to later. A well-built chain of work uses each component where it fits, and does not put everything in one large action.

An action is built as the emitter was: as a mirror of what exists. It adds one base class, one node type, one job type and one program actor. It adds no new run model, no new configuration model and no new scheduler. It runs under the run convention (`spec-tap-cares-run.md`), takes its settings from a run configuration (`spec-tap-cares-run-configuration.md`), and is scheduled by the scheduler (`spec-tap-cares-scheduler.md`).

This spec replaces the earlier `req-tap-cares-v0-action`, which described an action as a response proposed from processed data and tracked through approval. That was the first form of the same idea: follow-on and preparation steps attached to a collection. The steps are now standalone actions, and the attachment becomes edges between CARES components on the grid. Those edges, and the chains they make, are specified separately (`req-tap-cares-action-backlog`).

## Goals

|    |              |                                                                 |
| :---: | ---       | ---                                                             |
| 1. | A Unit Of Work | One class with one method is a schedulable, configurable, recorded run |
| 2. | A Mirror     | Registration, the on-grid node, the job, the run report, configuration and scheduling are the collector's and emitter's, widened to a third kind |
| 3. | Unconstrained | Core confines nothing an action does; the inward-facing convention is stated for authors and enforced by review |
| 4. | Declared     | Every choice an action makes (version, deadline, configuration, secrets, self-test, overlap) is declared in its class; nothing is inferred from silence |
| 5. | Traceable    | Every run and every batch it writes names the action, its code version, its configuration and that configuration's revision |
| 6. | Safe To Run Again | A retry is a new run, and an action's writes converge when it runs twice |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-cares-action-shape | [What An Action Is](#what-an-action-is) | Implemented | A unit of work against the grid; inward-facing by convention and unconfined by core; the mirror of the collector and emitter |
| req-tap-cares-action-class | [The Action Class](#the-action-class) | Implemented | `ActionBase` with `act(self, ctx)`; version, deadline, configuration, secrets, self-test and overlap all declared; registration refuses a class missing any |
| req-tap-cares-action-node | [Registration And The `Action` Node](#registration-and-the-action-node) | Implemented | `register_action`, `reconcile_action_nodes`, an `INTERNAL_ONLY` `Action` node keyed on its registry key |
| req-tap-cares-action-job | [`ActionJob`](#actionjob) | Implemented | The run record: carries `RunMixin`, owns itself, records code identity, configuration revision, trigger, requester, effects and deadline |
| req-tap-cares-action-entry | [`run_action`, The Sole Entry Point](#run_action-the-sole-entry-point) | Implemented | One function starts every run; admission, idempotency key and transactional enqueue as for the other components |
| req-tap-cares-action-execution | [Run Phases](#run-phases) | Proposed | Start claim, configuration snapshot, readiness, self-test, `act`, sealed close; one job executes once; runs as the `tap_cares.action` program actor |
| req-tap-cares-action-context | [The Action Context](#the-action-context) | Proposed | A `RunContext` with the report, `submit_grift`, the file gateway, effect announcement and the previous run; every mutation is announced on the job before it is made; no read API of its own |
| req-tap-cares-action-writes | [What An Action Writes](#what-an-action-writes) | Proposed | GRIFT batches and file store writes; run-minted nodes stamped with the job's id; idempotent by natural key; decisions from read state carry the version read; no destructive reconcile |
| req-tap-cares-action-secrets | [Secrets And Outbound Calls](#secrets-and-outbound-calls) | Proposed | An action may declare secret kinds and make outbound calls; no arming, no send record; the accepted risk is named |
| req-tap-cares-action-deadline | [Deadline And Abandonment](#deadline-and-abandonment) | Proposed | A required author-chosen deadline; the mop-up abandons an overrun run; the optional abort clean-up hook |
| req-tap-cares-action-series | [Runs Of One Configuration Are A Series](#runs-of-one-configuration-are-a-series) | Implemented | The previous run is the same configuration's last complete run; core carries no other state between runs |
| req-tap-cares-action-schedule | [Scheduling](#scheduling) | Proposed | A schedule targets an action's configuration; a fire is recorded by a `TRIGGERED_ACTION` edge |
| req-tap-cares-action-capabilities | [Capabilities And The Program Actor](#capabilities-and-the-program-actor) | Implemented | `cares.run_actions`; the existing configuration and collector schedule gates; the `tap_cares.action` actor and its grants |
| req-tap-cares-action-surfaces | [Operator Surfaces](#operator-surfaces) | Proposed | A `run_action` management command; the generic configuration editor; action runs in the run list |
| req-tap-cares-action-sample | [The Sample Action](#the-sample-action) | Implemented | One small action that exercises the whole path and serves as the authoring reference |
| req-tap-cares-action-amendments | [Amendments To Other Specs](#amendments-to-other-specs) | Proposed | The run, run-configuration, scheduler and v0 specs are amended in the same change to admit actions |
| req-tap-cares-action-backlog | [Deferred Action Work](#deferred-action-work) | Backlog | Declared write and read scope, dry run, a step journal, recording what a run read, arming, scoped grants, chains between components |

## What An Action Is
----
RID: `req-tap-cares-action-shape`

Status: `Implemented`

An action is plugin code that core runs as a recorded run. It receives its settings and a context, does its work, and reports how the run went.

| | Collector | Emitter | Action |
| --- | --- | --- | --- |
| Registration (read-only, at `ready()`) | `register_collector(...)` | `register_emitter(...)` | `register_action(...)` |
| On-grid component node | `Collector` | `Emitter` | `Action` |
| Materialization (bound actor, boot) | `reconcile_collector_nodes()` | `reconcile_emitter_nodes()` | `reconcile_action_nodes()` |
| Sole run entry point | `run_collection(...)` | `run_emission(...)` | `run_action(...)` |
| Task | `run_collector` | `run_emitter` | `run_action_job` (default queue) |
| Run record | `CollectionJob` | `EmissionJob` | `ActionJob` (a run, and its own owner job) |
| Component → run edge | `HAS_COLLECTION_JOB` | `HAS_EMISSION_JOB` | `HAS_ACTION_JOB` |
| Fire → run edge | `TRIGGERED_JOB` | `TRIGGERED_EMISSION` | `TRIGGERED_ACTION` |
| Run configuration | `CONFIGURES --> Collector` | `CONFIGURES --> Emitter` | `CONFIGURES --> Action` |
| The method core calls | `run(self, ctx)` | `emit(self, ctx)` | `act(self, ctx)` |
| Authored version | `COLLECTOR_VERSION` | `EMITTER_VERSION` | `ACTION_VERSION` |
| Program actor | `tap_cares.collector` | `tap_cares.emitter` | `tap_cares.action` |
| Operator arming switch | `arm_reconcile` | `arm_emitter` | none |

**The convention.** An action should be a processing step: its inputs are on the grid and its outputs go to the grid or to TAP's own file store. When an action needs data the grid does not hold, the first choice is a collector that lands it. When a result has to leave TAP, the first choice is an emitter that sends it. This is guidance for authors and a question for reviewers. Core does not check it, and an action that does otherwise is not refused.

**Why core does not confine it.** Core cannot stop code running in its own process from opening a connection, and a rule it cannot enforce would be a false declaration. Some actions will need outbound calls from the start (a model call sends grid data to the model's provider), and the range of useful actions is not yet known. Restricting them now would cost more than it protects. The enforcement work that would give real guarantees is shared with collectors and emitters and is Backlog (`req-tap-cares-action-backlog`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-action-shape-1 | A Third Component Kind | Implemented | A registered action is materialized as an `Action` node, runs only through `run_action`, and each run leaves one `ActionJob`. | |
| req-tap-cares-action-shape-2 | No Confinement In Core | Implemented | In the first version core has no check that refuses an action for making an outbound call, naming a secret, or writing a node or edge type its actor may write. | Owner ruling 2026-12-04. It describes the first version and does not forbid a later requirement from adding such a check (`req-tap-cares-action-backlog`). |
| req-tap-cares-action-shape-3 | Convention Stated For Authors | Implemented | The authoring guidance for actions states the inward-facing convention and names the collector and the emitter as the first choice for gathering and sending. | A review contract, not a mechanical check. |

## The Action Class
----
RID: `req-tap-cares-action-class`

Status: `Implemented`

```python
class ActionBase(ABC):
    ACTION_VERSION: ClassVar[int]                  # 1 or more, in the class's own body
    DEADLINE: ClassVar[timedelta]                  # positive; the bound on one run; no core default

    # run configuration: exactly one of
    CONFIG_SCHEMA: ClassVar[dict]; CONFIG_SCHEMA_VERSION: ClassVar[int]
    RUN_CONFIGURATION = NOT_CONFIGURABLE

    # secrets: exactly one of
    SECRET_KINDS: ClassVar[dict[str, str]]         # kind -> "package:relative/path.schema.json"
    SECRETS = NO_SECRETS

    # self-test: exactly one of
    @classmethod
    def self_test(cls, config: ActionConfig) -> SelfTestResult: ...
    SELF_TEST = NO_SELF_TEST

    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool]
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool]

    def __init__(self, config: ActionConfig) -> None: ...

    @abstractmethod
    def act(self, ctx: ActionContext) -> None: ...

    def on_abort(self, run: ActionJob) -> None: ...   # optional; default no-op
```

**Every choice is declared.** Registration refuses a class that is missing any declaration above, or that makes both halves of a choice, and the error names each problem. Nothing is inferred from silence: an action with no secret says `SECRETS = NO_SECRETS`, and one with nothing to check says `SELF_TEST = NO_SELF_TEST`.

- `ACTION_VERSION` and `DEADLINE` follow the emitter's rules (`req-tap-cares-v0-emitter-20`, `-15`).
- The configuration choice and its schema rules are `req-tap-cares-runconfig-schema`, unchanged.
- `SECRET_KINDS` is the mapping a collector declares (`req-tap-cares-runconfig-credential`). An action that declares `NO_SECRETS` has configurations with an empty `secret_ref`, and a configuration that names one is refused at save. `SECRET_SCOPES` applies as it does to a collector.
- The self-test is the envelope-only liveness check of `req-tap-cares-runconfig-self-test`. An action that declares `NO_SECRETS` may still supply a self-test that checks something else it depends on.
- The overlap declarations are `req-tap-cares-runconfig-concurrency`, unchanged.

`ActionConfig` is frozen and carries what `EmitterConfig` carries (`req-tap-cares-runconfig-delivery`):

```python
@dataclass(frozen=True, slots=True)
class ActionConfig:
    action_entity_id: UUID
    action_job_entity_id: UUID
    run_configuration_entity_id: UUID
    run_configuration_history_id: int
    run_configuration_version: int
    settings: dict[str, Any]                       # {} when not_configurable
    secret_ref: str                                # "" when the configuration names none
    secret_data: dict[str, Any] = field(repr=False)   # {} when it names none; never persisted
```

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-action-class-1 | Missing Declaration Refused | Implemented | A class missing `ACTION_VERSION`, `DEADLINE`, the configuration choice, the secrets choice, the self-test choice or either overlap boolean is refused at registration, and the error names every missing one. | |
| req-tap-cares-action-class-2 | Both Halves Refused | Implemented | A class declaring both `SECRET_KINDS` and `SECRETS = NO_SECRETS`, or both a `self_test` and `SELF_TEST = NO_SELF_TEST`, is refused at registration. | The configuration choice is `req-tap-cares-runconfig-schema-4`. |
| req-tap-cares-action-class-3 | No Secrets Means No Ref | Implemented | A configuration of an action declaring `NO_SECRETS` that names a `secret_ref` is refused at save; its runs receive `secret_ref = ""` and `secret_data = {}`. | |
| req-tap-cares-action-class-4 | Config Frozen And Complete | Implemented | An action's `self.config` holds the action id, the job id, the configuration id, the revision read, the settings, the secret ref and the secret data; it is frozen, and `secret_data` does not appear in its `repr`. | |

## Registration And The `Action` Node
----
RID: `req-tap-cares-action-node`

Status: `Implemented`

```python
def register_action(key: str, cls: type[ActionBase], *, scope: str, name: str, description: str) -> None: ...
def reconcile_action_nodes() -> dict[str, int]: ...
```

`register_action` is called at app `ready()` and writes no grid node (`req-tap-plugin-load-v0-ready-readonly`). `reconcile_action_nodes()` is the sole writer of `Action` rows, through the trusted-internal batch path, on the dual-existence pattern the collector and emitter use (`tap_grid/specs/spec-grid-dual-existence.md`). A class may be registered under several keys, each its own `Action`.

**One registry key names one component.** A run configuration, its form and a boot profile entry find a component by its `scope:key`. So `register_action` refuses a key a collector or an emitter already holds, and a lookup that finds one key under more than one kind refuses to choose, whichever was registered first.

`Action` is a standard `BaseModel` (via `add-model`), `INTERNAL_ONLY`, `NATURAL_KEY = (action_registry,)`, with an assigned id. Default dimension `{"tap.cares": "action"}`.

| Field | Notes |
| --- | --- |
| `name`, `description` | From registration |
| `action_registry` | `scope:key`, unique per grid |
| `secret_kinds` | The kinds the class declares, as a sorted list; `[]` for `NO_SECRETS` |
| `deadline_seconds` | The class's `DEADLINE` in seconds |
| `action_version` | The class's `ACTION_VERSION` |

A bundle names an action only through GRIFT's natural-key endpoint, `{"entity_type": "action", "key": {"action_registry": "<scope:key>"}}`, never by its assigned id.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-action-node-1 | Registration Writes Nothing | Implemented | `register_action` performs no grid write; after `reconcile_action_nodes()` each registered key has exactly one `Action` node carrying the fields in the table. | |
| req-tap-cares-action-node-2 | Reconcile Is Idempotent | Implemented | A second `reconcile_action_nodes()` with nothing changed writes nothing; a changed `name`, `deadline_seconds` or `action_version` updates the one row. | |
| req-tap-cares-action-node-3 | Internal Only, Keyed By Registry | Implemented | `Action` cannot be created or edited through the CRUD API; its natural key is `action_registry`, and a bundle edge naming an action by entity id is refused by the seed guard. | |
| req-tap-cares-action-node-4 | One Key, One Component | Implemented | A `scope:key` names one component across collectors, emitters and actions. `register_collector`, `register_emitter` and `register_action` each refuse, loudly, a key another kind already holds, whichever registers first; the configuration service and the configuration form refuse a key held by more than one kind and never resolve it to the first; boot refuses, before any population step writes, a profile entry whose key a grid row of another kind holds. | A deliberate break (owner ruling 2026-12-04): a plugin that registered a collector and an emitter under one key loaded before this and now fails to load. The lookup used to read such a key as the collector. The boot's refusal is made by the real boot, at the start of its population phase, from the grid's rows; the resolve-only `boot --check` reads no database and does not report it. |

## `ActionJob`
----
RID: `req-tap-cares-action-job`

Status: `Implemented`

`ActionJob` is the record of one run. It is a `BaseModel` that carries `RunMixin`, is `KEYLESS` ("a run: an act of this grid"), is `INTERNAL_ONLY`, and owns itself: it is created in one write with `owner_job_id` equal to its own entity id, the bootstrap `req-tap-cares-run-node-5` grants `EmissionJob` and `CollectionJob`. Its four states, its conditional close, its `conclusion`, its sealed `report` and its `declared_scopes` are the run convention's.

Beside the mixin's fields it carries:

| Field | Meaning |
| --- | --- |
| `action_version`, `source_hash`, build stamp (plugin slug, release, commit) | The code that ran, bound at worker start (`req-tap-cares-runconfig-traceability`) |
| `run_configuration_id` | Written at kickoff with the admitted job |
| `run_configuration_history_id`, `run_configuration_version` | The revision read, bound at worker start |
| `idempotency_key` | Unique per configuration (`req-tap-cares-runconfig-concurrency-8`) |
| `manual_run`, `manual_run_source` | As on `CollectionJob` (`req-tap-cares-scheduler-trigger-provenance`) |
| `requested_by` | The id of the authenticated user whose authority admitted the run: the operator for a manual run, the scheduler's program actor for a scheduled one. It is the user's own id, a plain integer, because a user is not a grid entity and has no entity id. Written at kickoff from the authorized caller context, never changed. The run still executes as `tap_cares.action` |
| `request_provenance` | The batch provenance the request that started the run had open (`tap_auth.credential` for a token or signed request), `{}` for a run no such request started. Written in the job's creating write, never changed; the run's task re-opens it so the run's batches carry it (`req-grid-service-batch-request-provenance-4`). `CollectionJob` and `EmissionJob` carry the same field |
| `run_mode`, `self_test` | The run mode, `full` or `self_test_only`, as on the other two jobs, and the self-test's result when one ran |
| `deadline_at` | `task_started_at + DEADLINE`, written by the task when it claims its start; time spent waiting in the queue does not count against the deadline |
| `task_result_id`, `enqueued_at`, `task_started_at` | The task that executes the run, when it was enqueued and when it claimed its start. The names are the other two jobs', because the mop-up reads them on all three |
| `secret_ref` | The envelope the run's pinned revision named; empty when it named none. Read by the clean-up binding check (`req-tap-cares-action-deadline`) |
| `refusal_reason`, `blocked_by_job_id` | Set on a job refused at admission: `overlap_refused` and the run that held the slot (`req-tap-cares-action-entry-4`) |
| `name`, `description` | Display text, as on the other two jobs |
| `effects_recorded` | Count of mutations the run announced through its context before making them (`req-tap-cares-action-context`) |
| `effects` | A JSON list with one entry per announced mutation, appended in the same locked step that raises `effects_recorded`: `{"operation", "reference", "recorded_at", "via"}`. It mirrors `EmissionJob.sends` and uses its key names where the meaning is the same (`operation`, `recorded_at`). Stored scrubbed; no ceiling (`req-tap-cares-action-context`, "The effects are listed") |

Edges: one inbound `HAS_ACTION_JOB` from its `Action`, written by `run_action`; for a scheduled run, one inbound `TRIGGERED_ACTION` from the `ScheduleFire`; and one outbound `PRODUCED_BATCH` to each batch the run imported through its context, written by the task at the close (`req-grid-edge-produced-batch`).

**The edges are as protected as the ones they mirror, and no more.** `HAS_ACTION_JOB` and `TRIGGERED_ACTION` are written only by `run_action` and the scheduler, but, like `HAS_COLLECTION_JOB`, `TRIGGERED_JOB` and `TRIGGERED_EMISSION` today, nothing yet refuses another writer holding `grid.write` from creating one. The scheduler's overlap count and a run's trigger provenance read these edges, so a forged one could misstate either. Enforcing internal-only edges is one piece of work for all of them (`req-tap-cares-scheduler-backlog`, Issue# 1612 - tap), not a rule for the action's edges alone.

**What started a run is an inbound edge to the job.** A manual run sets `manual_run`. A scheduled run has its `TRIGGERED_ACTION` edge. A run started by another component's run will be recorded the same way, by an inbound edge from the record of what started it, when chains are specified. `ActionJob` carries no field for it.

A plugin may also declare run node types of its own and open them inside `act` with `open_run(..., owner_job_id=<the ActionJob's id>)`, as a collector's plugin may.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-action-job-1 | A Run That Owns Itself | Implemented | `ActionJob` inherits `RunMixin`, carries every field in both tables, and is created in one write with `owner_job_id` equal to its own entity id. | Extends `req-tap-cares-run-node-5` to a third type. `effects` arrived with model version 2 of `action_job`; a job written at version 1 lists none. |
| req-tap-cares-action-job-2 | Four Parts Recorded | Implemented | After every run whose task started and bound a revision, the job yields the configuration's entity id, the `history_id` and version read, the action's entity id through `HAS_ACTION_JOB`, and the action's code version. A run whose task started and was then found `misconfigured` bound no revision: it carries the configuration's entity id and its `HAS_ACTION_JOB` edge and a null `history_id` and version; it carries the code version when the refusal was the configuration's or the envelope's, and a null code version and `deadline_at` when the action's class did not load in the worker, because no code identity could be read. A job refused at admission never starts: it carries the configuration's entity id and its `HAS_ACTION_JOB` edge, and a null `history_id`, version and code version, because it bound no revision and ran no code. | `req-tap-cares-runconfig-traceability-1`, `req-tap-cares-runconfig-concurrency-10`. The `misconfigured` case was added 2026-12-06 (PR# 1755 - tap review): the first wording promised a revision for every started run. |
| req-tap-cares-action-job-3 | Owner Of Plugin Runs | Implemented | `open_run` with a live `ActionJob` as `owner_job_id` opens; with a terminal one it is refused; a plugin run abandoned with its `ActionJob` is closed by the same mop-up. | Amends `req-tap-cares-run-node-2`. |
| req-tap-cares-action-job-4 | Requester Recorded | Implemented | A manual run's job carries `requested_by` equal to the operator who started it, and a scheduled run's the scheduler actor; a manual start with no named principal is refused before any write; no write of the run is attributed to the requester. | `CollectionJob` and `EmissionJob` record no requester today; see Backlog. |

## `run_action`, The Sole Entry Point
----
RID: `req-tap-cares-action-entry`

Status: `Implemented`

```python
def run_action(
    action: Action,
    *,
    run_configuration: RunConfiguration | UUID | str | None = None,
    caller_context: CallerContext | None = None,
    manual_run: bool = False,
    manual_run_source: str = "",
    idempotency_key: str = "",
    self_test_only: bool = False,
) -> ActionJob: ...
```

Every action run starts here: the management command, the scheduler and any later caller. It authorizes the caller for `cares.run_actions`, records that caller as the job's `requested_by`, chooses the configuration (`req-tap-cares-runconfig-selection`), and admits or refuses the run under the action's overlap declarations (`req-tap-cares-runconfig-concurrency`). An admitted run's `ActionJob`, its `HAS_ACTION_JOB` edge and its task are written in one transaction. A refused run leaves a closed job marked `overlap_refused` naming the blocking run, and no task. A second manual request with the same `idempotency_key` returns the first one's job. A `self_test_only` run (`run_mode = self_test_only`) takes no slot and is refused for an action that declares `NO_SELF_TEST`.

`run_action` takes no settings argument. A run's settings are those of its configuration's current revision.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-action-entry-1 | One Entry Point | Implemented | No code path enqueues the action task except `run_action`; the task refuses a job it did not create. | |
| req-tap-cares-action-entry-2 | Gated | Implemented | A caller without `cares.run_actions` is refused before any write. | |
| req-tap-cares-action-entry-3 | Job And Task Commit Together | Implemented | An admitted start whose transaction rolls back leaves neither the job nor its task; one that commits leaves both. | `req-tap-cares-runconfig-concurrency-11`. |
| req-tap-cares-action-entry-4 | Refused At The Limit | Implemented | A start at a declared overlap limit leaves one closed job marked `overlap_refused` naming the blocking job, carrying `run_configuration_id` and a null `run_configuration_history_id`, and no task. | |
| req-tap-cares-action-entry-5 | One Run Per Idempotency Key | Implemented | Two manual starts carrying the same key open one run. | |

## Run Phases
----
RID: `req-tap-cares-action-execution`

Status: `Proposed`

The task body runs as the `tap_cares.action` program actor, whoever triggered the run, on the job's lifecycle batch. In order:

0. **Claim.** Under the job's row lock, exit if the job is no longer `running` or `task_started_at` is already set; if neither, and the job carries a cancel request, close it `cancelled` and exit (`req-tap-cares-cancel-queued` in `spec-tap-cares-run-cancel.md`); otherwise write `task_started_at` and `deadline_at`. The queue can hand one task to a second worker, and admission's idempotency key does not cover that: this claim is what makes one job execute once.
1. **Snapshot.** Read the configuration under its row lock, migrate it if its schema version is behind, validate it, and record the revision and the code identity on the job (`req-tap-cares-runconfig-delivery`). Release the lock before any plugin code.
2. **Readiness.** If the configuration, its envelope or the action class does not resolve or validate, close `failed` with `conclusion_reason = misconfigured`. No plugin code has run.
3. **Self-test.** If the action supplies a self-test, call it. If it reports the action not runnable, close `failed` with `not_ready`. A `self_test_only` run ends here, `complete`. The result is stored on the job with every leaf of the run's envelope masked (`req-tap-cares-action-secrets`, "What an action's records mask").
4. **Act.** Construct the class with its `ActionConfig` and call `act(ctx)`.
5. **Close.** Seal the report and write the terminal row (`req-tap-cares-run-report`). A normal return closes `complete`; an exception closes `failed` with the exception's `failure_kind` or `error`. The action's exception is not re-raised. The task raises a scrubbed one in its place (`ActionFailed`), which carries only the redacted failure text and does not chain the original as its cause: the queue logs a traceback and stores the text of what a task raises, and an action's own message may echo its credential (`req-tap-cares-secrets-masker-5`). This is the emitter's rule (`EmissionFailed`). A run whose code returned but whose sealed report did not conclude `complete` (an invalid report, undeclared scopes) raises the same scrubbed exception, so the queue records the task as failed. The conclusion comes from the declared scopes (`req-tap-cares-run-conclusion`).

**Scopes are declared.** `act` calls `ctx.report.declare_scopes(...)` or `ctx.report.declare_no_scopes()` before it returns. A run that does neither concludes `failed` with `scopes_undeclared`, as for any component. A declaration is written to the job when it is made, with every leaf of the run's envelope masked in each scope's kind and key (`req-tap-cares-action-secrets`, "What an action's records mask").

**No retry.** Core does not run a failed action again. A retry is a new run, started by a person or by the next schedule slot.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-action-execution-1 | Runs As The Action Actor | Proposed | Every read and write the task body and `act` make is attributed to the `tap_cares.action` program actor, not to the caller who started the run. A call made through the context (`ctx.record_effect`, `ctx.submit_grift`, each `ctx.files` call) is made as that actor even when the action's own code has bound another actor around it, and what was ambient is restored after the call. | The second sentence added 2026-12-05 (PR# 1736 - tap review, round 4). |
| req-tap-cares-action-execution-2 | Misconfigured Before Plugin Code | Proposed | A run whose configuration is invalid, or whose named envelope is missing or of an undeclared kind, closes `failed` / `misconfigured` and the action class is never constructed. | |
| req-tap-cares-action-execution-3 | Self-Test Gates The Run | Proposed | A self-test that reports not runnable closes the run `failed` / `not_ready` and `act` is not called; a `self_test_only` run calls no `act`. | |
| req-tap-cares-action-execution-4 | Exception Closes Failed | Proposed | An exception raised in `act` closes the job `failed` with redacted failure text and a sealed report holding what the context recorded before the raise. The exception the task then raises is a scrubbed replacement carrying only that redacted text, with no cause chained; the action's own exception does not reach the queue. | |
| req-tap-cares-action-execution-5 | Undeclared Scopes Fail | Proposed | An `act` that returns without declaring scopes or declaring none concludes `failed` with `scopes_undeclared`. | |
| req-tap-cares-action-execution-6 | No Automatic Retry | Proposed | Nothing re-enqueues a `failed` or `abandoned` action run. | |
| req-tap-cares-action-execution-7 | One Job Executes Once | Proposed | When the same job's task is delivered to two workers, exactly one claims `task_started_at` and runs; the other exits without constructing the action class or writing anything. | The emitter's claim (`tap_cares/emission.py`, `_run_emission_job`). |

## The Action Context
----
RID: `req-tap-cares-action-context`

Status: `Proposed`

`ActionContext` is a `RunContext` (`req-tap-cares-run-report`). Core constructs it and keeps it in its own frame.

| Member | What it does |
| --- | --- |
| `ctx.report` | The run report: scopes, diagnostics, counts, summary, extensions, conclusion |
| `ctx.submit_grift(document, ...)` | Imports one GRIFT batch as the action actor, stamps the batch with the reserved `metadata.action` and `metadata.run_configuration` keys, stamps `tap_run_id` on nodes of run-minted types (those inheriting `RunMinted`) and refuses one that names a `tap_run_id` other than the run's own or reaches another run's result (`req-tap-cares-run-id-7`, `-run-id-10`), records the batch as produced, and by default aborts on a rejected batch as `CollectorBase.submit_grift` does |
| `ctx.submit_grift_batches(documents, on_rejection=...)` | To come with the action context: imports a phase of independent single-batch documents and returns one outcome per document, in input order. It is the shared run context's call (`req-tap-cares-collector-parallel`); the action context supplies the import of one document as the action actor, with the action's reserved keys and its announce-before-write step. Until that is built the call refuses for an action |
| `ctx.files` | The file store's gateway bound to this run: create, update and hold (`ctx.files.create`, `ctx.files.update`, `ctx.files.hold`; "Files", below). Each call announces its effect first (below), and the batch the holding helper mints carries the same reserved keys |
| `ctx.record_effect(kind, reference="")` | Announces a mutation the action is about to make by any other means: a service-layer verb, an outbound request |
| `ctx.previous_run()` | The previous complete `ActionJob` of this configuration and credential, or `None` (`req-tap-cares-action-series`) |
| `ctx.check_cancel()`, `ctx.cancel_event` | The explicit checkpoint, and the in-memory event a component's own threads may read. Both are built with cancellation (`spec-tap-cares-run-cancel.md`) and do not exist before it: the context carries no member that does nothing |
| `ctx.job_entity_id`, `ctx.batch_id` | The run's job and its lifecycle batch, for calls into other core services |

**Reads go through the grid's own read path.** An action reads with Gryphon and the Search service as the action actor. The context adds no read API.

**Every mutation is announced before it is made.** `ctx.submit_grift`, each `ctx.files` call and `ctx.record_effect` all begin the same way: in one short transaction of their own they lock the job row, refuse with `RunNotRunning` if the job is no longer `running`, add one to `effects_recorded` and append one entry to `effects`. Only then is the mutation made. This is the emitter's record-before-send rule applied to every kind of effect, and it gives the run one attribution mechanism whatever it writes:

- a run that stored a file and died before submitting any batch has `effects_recorded > 0`, so its abandonment is known to have left something behind and its clean-up hook is dispatched (`req-tap-cares-action-deadline`);
- an announcement made after the mop-up abandoned the run is refused, and nothing is counted or listed;
- an announcement that committed before the abandon is counted and listed, and stays so. What happens to the mutation it announced depends on how the mutation is made. A GRIFT batch is refused whole: the shared run helper's import takes the job's row lock again inside the import's own transaction, finds the run closed and raises `RunNotRunning` (`req-tap-cares-run-helper`, step 4). That row lock is the rule, for an action as for every run. So the count can be one more than the batches that landed, and it is not corrected: it says a mutation was announced, which is true. A file operation or a mutation made after `ctx.record_effect` has no second check: core cannot stop it once the announcement has returned (`req-tap-cares-action-deadline`, "What the abandon does not stop");
- `results_written` is the rows the run's landed batches wrote (nodes and edges created, updated or removed, `req-tap-cares-run-results-written`, owner ruling 2026-12-05 Q78a, Q79b), a narrower fact: it counts no file and no mutation made by other means.

**Not inside a transaction the action opened.** The announcement is only worth anything if it is committed before the mutation starts. Inside a database transaction the action itself opened, the announcement's transaction would be a savepoint: not committed when the call returns, and rolled back with the action's transaction, while a mutation made outside the database (a stored file, an outbound request) would stand with nothing on the job to show it. So `ctx.submit_grift`, each `ctx.files` call and `ctx.record_effect` refuse there, with `EffectInsideTransaction`, before anything is counted, listed or written. The action makes the call outside its transaction. Core tells by counting the transaction blocks open on the calling thread's connection to the job's database, and comparing with the number open there when it built the context, which is before `act` is called: any more than that were opened by the action. A transaction that was already open when the context was built is core's caller's, not the action's, and does not refuse the call; in production there is none, and in the test suite it is the test's own wrapping transaction or the admission transaction an immediate task backend runs the task inside. On a thread the action started, core holds no transaction, so any transaction open on that thread's connection is the action's. An action can also hold a transaction without a transaction block, by turning the connection's autocommit off: the announcement's own transaction would then not commit when it ends either. So core also records, when it builds the context, whether the connection was in autocommit mode, and a call made with autocommit off on a connection that had it on then is refused in the same way; a connection on a thread the action started is taken to have had it on. Where autocommit was already off when core built the context (the test suite's wrapping transaction), that is core's caller's and does not refuse the call.

**The effects are listed.** Each announcement appends one entry to the job's `effects`, in the same locked step that raises `effects_recorded`. For a job created at model version 2 or later the two therefore never disagree: the list has as many entries as the count. Nothing checks that afterwards; it holds because of how the two are written. One piece of code writes either, the run handle's listed write, and it writes both in one locked step. The handle's public `add` refuses to raise `effects_recorded` at all, and a listed write that leaves the list out is refused (`req-tap-cares-run-helper-6`), so the count cannot be raised without its entry through the handle. A write that goes around the handle, straight to the service layer, is outside this, as any write that bypasses the context is. A job written at version 1, before the list existed, and upgraded keeps the count it had and has an empty list (`req-tap-cares-action-job-1`), so such a job may show a positive count and no entries; a reader of the list, the clean-up hook included, must tolerate that. An entry is:

| Key | Value |
| --- | --- |
| `operation` | What is about to be done: the `kind` given to `ctx.record_effect`; `submit_grift`; or the file call, `create`, `update` or `hold` |
| `reference` | What it touches: the `reference` given to `ctx.record_effect`; the entity ids of the batches the GRIFT document declares, comma-separated; or the identifier or path the file call names |
| `recorded_at` | When it was announced, ISO 8601 |
| `via` | Which context call announced it: `record_effect`, `submit_grift` or `files` |

The list is a field on the job, mirroring `EmissionJob.sends`, and not a set of nodes. `operation` and `recorded_at` are the names an emission's send records use for the same two facts, so the two lists can later be lifted into one shape. `operation` and `reference` are stored scrubbed, with every leaf of the run's envelope masked (`req-tap-cares-action-secrets`, "What an action's records mask"). The list has no ceiling and is never truncated: every announced effect has its entry. The clean-up hook reads it from the `run` it is given (`req-tap-cares-action-deadline`). A `ctx.record_effect` announcement is also written to the log, scrubbed the same way. The run inspection read returns a run's sealed report and minted nodes and does not return this list, as it does not return an emission's `sends`.

**Every context call is made as the run's actor.** Core records, when it builds the context, the caller context the run was started under: the `tap_cares.action` actor and the run's lifecycle batch scope. `ctx.record_effect`, `ctx.submit_grift` and each `ctx.files` call bind it for the length of the call and restore what was ambient afterwards. So an action whose own code changes the ambient actor (a nested actor scope, a helper that binds a user, a thread started with none) still announces, imports and stores as the run's actor, and a held file's batch never pairs the run's stamp with another actor.

**Files.** `ctx.files` has three calls and no others. Each is the core operation of the same purpose, called as the run's actor, with no `caller_context` argument:

| Call | Core operation | What it does |
| --- | --- | --- |
| `ctx.files.create(identifier, name, stream, *, reason="", expected_digest=None)` | the gateway's `store_file` (`files.create`) | Stores a new file as version 1 of the object `identifier`; writes no grid node |
| `ctx.files.update(identifier, expected_version, name, stream, *, reason="", expected_digest=None)` | the gateway's `add_file_version` (`files.update`) | Adds a version on top of `expected_version`; writes no grid node |
| `ctx.files.hold(path, stream, *, media_type=None, reason="")` | the holding helper, `hold_file` (`req-tap-files-hold`) | Stores the bytes and writes the `tap_file` node, its directories and edges, in a batch the helper mints |

Each announces its effect first, as above, so it is refused on a closed run and inside the action's own transaction before any file operation starts. Renaming a stored file is not among them: the gateway's `rename_file` is reached directly, with `ctx.record_effect` first, until renaming a held file is specified (`req-tap-files-rename`, Backlog). Only `hold` writes a batch. That batch carries `metadata.action` and `metadata.run_configuration`: core passes the run's stamp as the caller context's batch metadata, which the holding helper hands to the batch it mints (`req-grid-service-batch-caller-metadata`). The two keys, with the collector's, are reserved with the grid by `tap_cares`, and only core's own code supplies them.

**A write that bypasses the context.** Core does not prevent an action from calling a service-layer verb or the file gateway directly. The task body binds the job's lifecycle batch as the batch scope for the whole of `act`, so a direct grid write is still recorded on a batch carrying the two reserved keys. It is not counted as an effect and not refused after an abandon, and a helper that mints its own batch (the file store's holding helper does) is not attributed to the run at all. An action cannot attribute such a batch itself: a caller context whose batch metadata sets `action`, `run_configuration` or `collector` is refused by the grid outside core's own scope (`req-grid-service-batch-caller-metadata`). The authoring rule is therefore to go through the context, and to call `ctx.record_effect` before any mutation the context has no method for.

**Other core services.** An action stores files through `ctx.files`. Other read services, such as the history service, it calls directly as the action actor, which holds the capabilities for them (`req-tap-cares-action-capabilities`).

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-action-context-1 | Batches Carry Identity | Proposed | Every batch imported through `ctx.submit_grift`, and the lifecycle batch, carries `metadata.action` with the action's entity id and code version and `metadata.run_configuration` with the entity id, `history_id` and version; a document that sets either key itself is refused. | `req-tap-cares-runconfig-traceability-2`. |
| req-tap-cares-action-context-2 | Rejected Batch Aborts | Proposed | A batch GRIFT rejects raises from `ctx.submit_grift` by default and writes nothing; the run closes `failed`. | The collector's default. |
| req-tap-cares-action-context-3 | Core Holds The Report | Proposed | Core reads nothing about the run off the action instance; a run that raises still seals a report holding what `ctx.report` recorded. | |
| req-tap-cares-action-context-4 | Effects Announced First | Proposed | A run that stores one file through `ctx.files` and submits no batch ends with `effects_recorded = 1`; the count is committed before the file operation starts, so a run killed during the operation still shows it. | |
| req-tap-cares-action-context-5 | Closed Run Refuses Every Context Mutation | Proposed | After a run is closed from outside, `ctx.submit_grift`, each `ctx.files` call and `ctx.record_effect` raise `RunNotRunning` and change nothing. A batch submitted through `ctx.submit_grift` whose effect was announced before the close, and whose import reaches the job's row lock after it, is refused whole with `RunNotRunning`; nothing of it is written, no batch is recorded as produced, and the announced count and its entry stand. | The shared run helper's row lock is the rule (`req-tap-cares-run-helper`, step 4). |
| req-tap-cares-action-context-6 | File Batches Carry Identity | Proposed | The batch written by a `ctx.files` call carries `metadata.action` and `metadata.run_configuration`; a direct grid write inside `act` lands on the lifecycle batch, which carries them too. | Of the three file calls only `hold` writes a batch. |
| req-tap-cares-action-context-7 | Refused Inside The Action's Own Transaction | Proposed | Inside a database transaction the action opened, whether by a transaction block or by turning the connection's autocommit off, `ctx.record_effect`, `ctx.submit_grift` and each `ctx.files` call raise `EffectInsideTransaction` before anything is counted, listed, stored or written; the same calls made outside it succeed. A transaction open before core built the context does not refuse them. | Maintainer ruling 2026-12-05. Without it `-context-4` would be false inside such a transaction. |
| req-tap-cares-action-context-8 | Effects Listed On The Job | Proposed | Each announced effect appends one entry `{"operation", "reference", "recorded_at", "via"}` to the job's `effects` in the step that raises `effects_recorded`, committed before the mutation, so a job created at model version 2 or later has as many entries as its count; a job upgraded from version 1 keeps its count and lists none; the list is never truncated; `operation` and `reference` are stored with every leaf of the run's envelope masked; an announcement refused on a closed run or inside the action's transaction appends nothing. | Maintainer ruling 2026-12-05. Mirrors `EmissionJob.sends`. |

## What An Action Writes
----
RID: `req-tap-cares-action-writes`

Status: `Proposed`

An action's writes are ordinary grid writes by the action actor. Core places no limit on which node or edge types they touch.

- **Minted results.** A node an action run creates as its own result (a report, a decision, an evaluation) belongs to a run-minted type: one that inherits core's `RunMinted` mixin and lists the `tap_run_id` it supplies in its natural key (`req-tap-cares-run-id`). `ctx.submit_grift` fills an empty `tap_run_id` with the `ActionJob`'s entity id before the node's identity is resolved, and refuses a node that names any `tap_run_id` other than the job's id or is addressed by entity id to another run's result (`req-tap-cares-run-id-7`, `-run-id-10`). Results are found by `tap_run_id`, and there are no edges from the job to its results.
- **Persistent nodes and edges.** An action may also write nodes and edges that outlive the run, including ones other components write. Their natural keys make a repeated write an update and not a duplicate. They never carry `tap_run_id`. A field of the action's own named `run_id`, or anything else, is the plugin's vocabulary and core does not stamp it.
- **Removals.** An action removes what it no longer asserts with a GRIFT `deletes` section. There is no destructive reconcile phase for actions and no arming switch: nothing is retired because a run did not mention it.
- **Files.** A file is stored through the file store's gateway and referenced from the grid as that spec requires (`specs/spec-tap-file-store.md`).

**Partial runs are visible.** Each batch is committed when it is submitted, whatever the run does next (`req-tap-cares-run-partial`). An action whose results must appear together submits them in one batch; that choice is the author's.

**Safe to run again.** An action is written so that running it twice over an unchanged grid leaves the grid as one run would, apart from the run records and run-minted results. The recommended form for an action that maintains links or decisions is to read the current state, work out what should exist, and write the difference. Then a missed run, a repeated run and a run that died half-way are all repaired by the next one.

**A decision made from what was read carries the version read.** Natural keys make a repeated write land on the same row; they do not protect a decision. An action that reads an edge, decides to remove it, and removes it after a collector has updated it has acted on stale state. So an update or a removal that depends on what the action read carries `entity_expected_version` for the row it read. A conflict rejects the batch whole, and the action then reads again and decides again, or lets the run fail; the next run repairs it. Overlap declarations do not help here, because they serialize an action only against itself.

**An action knows which persistent results are its own.** An action that removes results it no longer asserts must be able to tell its own from everything else, including the results of another configuration of the same action. It marks what it maintains with the configuration's entity id, as a plain indexed field on its own node and edge types, and removes only rows carrying its own. Two configurations are two series (`req-tap-cares-action-series`) and neither treats the other's results as stale. How a plugin's types carry the id is the plugin's to specify.

**Writing a value another component also writes.** Core does not prevent it, and the later writer wins: a collector that re-observes a field overwrites an action's edit on its next run. An action that decides which source has authority should therefore record the decision as data of its own (an edge or a node carrying the rule and the evidence) and leave each source's observation in place. This is guidance, stated here because the failure is silent.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-action-writes-1 | Minted Nodes Stamped | Proposed | A node of a `RunMinted` type, submitted through `ctx.submit_grift`, carries the `ActionJob`'s entity id; one naming any `tap_run_id` other than the run's own, or addressed by entity id to another run's result whatever stamp it carries, is refused as `req-tap-cares-run-id-13` defines (`req-tap-cares-run-id-7`, `-run-id-10`); `results_written` equals the rows the run's landed batches wrote: each node and edge created, updated or removed, and nothing for a row a batch names and leaves unchanged. | `req-tap-cares-run-id-7`. Amended 2026-12-18 by owner rulings Q231a and Q238a: was "a type declaring `run_id`". Amended 2026-12-05 by owner rulings Q78a and Q79b (`req-tap-cares-run-results-written`): was "the nodes created", the run-minted ones, then "created or updated", which left removals out and disagreed with the context section. |
| req-tap-cares-action-writes-2 | Persistent Nodes Unstamped | Proposed | A node of a type that does not inherit `RunMinted` is written unchanged, whatever fields it has, and writing it again with the same natural key updates the one row. | |
| req-tap-cares-action-writes-3 | No Reconcile Phase | Proposed | Core retires nothing on an action's behalf: no entity is removed because a run did not mention it, and the action actor does not hold `grid.reconcile`. An action removes only what it names, in a GRIFT `deletes` section or a delete verb. | |
| req-tap-cares-action-writes-4 | Visible On Commit | Proposed | A node written by a run's first batch is readable while the run is `running` and after it is closed `failed` or `abandoned`. | |
| req-tap-cares-action-writes-5 | Stale Decision Rejected | Proposed | A batch whose removal or update carries an `entity_expected_version` older than the row's current version is rejected whole, and the run closes `failed` unless the action catches the rejection and decides again. | |

## Secrets And Outbound Calls
----
RID: `req-tap-cares-action-secrets`

Status: `Proposed`

An action that declares `SECRET_KINDS` has configurations that name an envelope, under the rules every configuration follows: a declared kind, an allowed scope, validated at run start, never stored on the configuration or the job, masked in the report (`req-tap-cares-runconfig-credential`, `req-tap-cares-secrets-redaction`). The liveness rule holds too: the envelope keeps the credential and what an envelope-only check needs, and every other setting is in the configuration.

Core ships no transport and inspects no call an action makes (`req-tap-cares-v0-emitter-16` states the same for emitters).

**What an action's records mask.** An action masks every leaf of its run's envelope, and not only the credential: a host, a base URL and an account name in the envelope are masked as the token is. That holds in each place an action run keeps or logs text of the action's own: the stored self-test result, the declared scopes written to the job, the effect log line `ctx.record_effect` writes, the stored effect list (`effects`), and the sealed report and failure text. Each string is scrubbed on its own, so a masked value never changes the shape of what is stored. An envelope holds the credential and only the settings that decide where it is sent, so masking all of it costs a reader little and never leaves a destination in a record by accident.

**Named accepted risk.** An emitter sends only after an operator arms its configuration, records each request before making it, needs `cares.schedule_emitters` to be scheduled, and cannot be scheduled by a plugin bundle. An action has none of those four controls. Stated in full, the first version accepts that:

- an action that sends data out does so with no arming and no send record; what it sent is known only from its code and whatever it chose to put in its report;
- anyone holding `cares.run_actions`, or `cares.manage_schedules` or `cares.toggle_schedules`, can cause such an action to run, and a plugin bundle can seed a schedule that does (`req-tap-cares-action-schedule`), so installing and booting a plugin can start outbound calls with no further operator step;
- every action runs as one shared actor whose grants are global (`req-tap-cares-action-capabilities`), so an installed action can read, including history, and write anything those grants reach.

This is accepted (owner rulings 2026-12-04) because an installed plugin is already trusted code that could open a connection from any hook, and because the convention directs outbound work to emitters. The mitigation is the author's: a plugin whose action makes an outbound call says so in its own spec, with why the work is not a collector's or an emitter's. Arming and a send record for outbound actions, and scoped grants, are Backlog.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-action-secrets-1 | Declared Kinds Only | Proposed | A configuration of an action naming an envelope of a kind the action does not declare is refused at save, and at run start the run ends `misconfigured`. | |
| req-tap-cares-action-secrets-2 | What Core Keeps Secret | Proposed | Core stores no envelope value on the job, the configuration or the `Action` node; the sealed report masks every envelope value and every value the action registered with `mask_value`; the stored self-test result, the declared scopes, the effect log line and the stored effect list mask every leaf of the run's envelope, hosts included; log lines written through TAP's scrubbing formatter are masked the same way. What the action itself puts in a GRIFT document, a service-layer write, a file or an outbound request is not inspected by core: keeping secrets out of those is the author's obligation. | `req-tap-cares-secrets-redaction`. |
| req-tap-cares-action-secrets-3 | Risk Named | Proposed | This spec names unarmed, unrecorded outbound calls by actions as an accepted risk and points to the Backlog item that would close it. | `req-sec-honest-risk`. |

## Deadline And Abandonment
----
RID: `req-tap-cares-action-deadline`

Status: `Proposed`

Every action declares `DEADLINE`, chosen by its author. Core sets no default and no bound. The task writes `deadline_at`, as `task_started_at + DEADLINE`, when it claims its start, and the run mop-up closes a `running` job past it as `abandoned` with `failure_kind = deadline_exceeded` (`req-tap-cares-run-mopup`). A job whose worker died is closed `abandoned` from the same evidence the reaper uses for the other jobs.

Core cannot stop the thread of an abandoned run. A run abandoned for its deadline keeps its overlap slot only while its task is still claimed by a live process, as a deadline-abandoned emission does (`req-tap-cares-runconfig-concurrency`, the one occupancy predicate): the slot is released when that process stops or the task finishes, and no new timeout is introduced. A run abandoned because its worker died holds no slot. Every mutation an abandoned run announces through its context after the abandon is refused (`req-tap-cares-action-context`). A long action also holds one worker thread of the shared default queue for its whole run; the stuck-worker risk the run spec names applies to actions as written there (`req-tap-cares-run-graceful-close`).

**What the abandon does not stop.** A file operation, or a mutation announced with `ctx.record_effect`, whose announcement committed before the abandon: nothing checks the run again before it is made. A GRIFT batch announced before the abandon is stopped, by the import's own row lock (`req-tap-cares-action-context-5`). A still-running thread that bypasses the context, calling a service-layer verb or the file gateway directly, is not refused by core. Both are named limitations: core cannot stop the thread. A cooperative cancel is specified in `spec-tap-cares-run-cancel.md`, and the clean-up hook waits for the run's execution to end (`req-tap-cares-cancel-cleanup-timing`).

`on_abort(self, run)` is the optional clean-up hook of `req-tap-cares-run-abort-cleanup`, under the same rules: only for a run closed from outside that recorded an effect, dispatched through the pending-row outbox, refused if the code changed, never retried once started. An action's recorded effect is `effects_recorded > 0`. The `run` the hook receives is the persisted `ActionJob`, so the hook reads what the run announced from `run.effects`: which operations, on what, and when. For a job upgraded from model version 1 the list is empty although the count is positive (`req-tap-cares-action-context`, "The effects are listed"), and the hook must tolerate that: it then knows the run left something behind, and not what. The clean-up is given the configuration revision and `secret_ref` the abandoned run recorded, and is refused (`cleanup_status = refused`, never retried) when the configuration's current revision or `secret_ref` differs from them, as an emitter's is (`req-tap-cares-v0-emitter-23`). Replacing the credential stored at the same `secret_ref` is rotation and does not refuse it; pointing the configuration at another envelope does, so a clean-up never acts on a different account from the one the run touched.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-action-deadline-1 | Deadline Closes The Run | Proposed | A `running` `ActionJob` past its `deadline_at` is closed `abandoned` / `deadline_exceeded` by the next tick, with a core-written report. | |
| req-tap-cares-action-deadline-2 | Dead Worker Closes The Run | Proposed | An `ActionJob` whose task's process died is closed `abandoned` by the mop-up, and the next start of its configuration is admitted. | |
| req-tap-cares-action-deadline-3 | Late Mutation Refused | Proposed | A batch submitted, a file stored or an effect announced through the context by a run already closed `abandoned` is refused and changes nothing. | A write that bypasses the context is not refused; the spec names that limitation. |
| req-tap-cares-action-deadline-4 | Clean-Up Hook | Proposed | An abandoned run with `effects_recorded > 0` whose class overrides `on_abort` gets one clean-up task, including a run whose only effect was a stored file; one that recorded none, or whose class does not override it, gets none. | |
| req-tap-cares-action-deadline-5 | Queue Wait Is Not Run Time | Proposed | A job that waited in the queue longer than its `DEADLINE` before its task started is not abandoned for it: `deadline_at` is `task_started_at + DEADLINE`. | |
| req-tap-cares-action-deadline-6 | Clean-Up Bound To The Run's Configuration | Proposed | With a run abandoned after an effect, changing the configuration's `secret_ref` or settings before the clean-up task runs leaves `cleanup_status = refused` and the hook uncalled; replacing the credential stored at the unchanged `secret_ref` does not refuse it. | The emitter's rule, `req-tap-cares-v0-emitter-23`. |
| req-tap-cares-action-deadline-7 | Slot Held Only While The Task Is Claimed | Proposed | A run abandoned for its deadline counts as occupying its configuration's capacity while its task is still claimed by a live process, and no longer once the task has finished; the next start is then admitted. | The emitter's rule, `req-tap-cares-runconfig-concurrency-9`. A run abandoned because its worker died holds no slot (`-deadline-2`). |

## Runs Of One Configuration Are A Series
----
RID: `req-tap-cares-action-series`

Status: `Implemented`

Many actions continue from where the last run ended: a report covers the period since the last report, a sync considers what changed since the last sync. The series is the configuration's, as it is for a collector (`req-tap-cares-runconfig-series`). `ctx.previous_run()` returns the most recently finished `ActionJob` of the same configuration with `status = complete` and `conclusion = complete`, that ran at or after the configuration's most recent change of `secret_ref`, other than this run, and `None` when there is none. The lookup is evaluated as of the revision this run pinned at its start (`req-tap-cares-action-execution`), never from the configuration's live history: a run still in flight when the configuration is pointed at another envelope keeps its own series and is never handed a run of the new one. The boundary is the revision that last changed `secret_ref`: a run recorded at an earlier revision is never returned, even when a later revision names the same envelope again. A changed `secret_ref` therefore starts a new series every time, including a change back to an earlier value: an action never continues from a cursor or a period boundary that another account's run left. A `self_test_only` run is never a previous run.

Core carries nothing else between runs. An action that needs more (a cursor, a period boundary) reads it from what the previous run wrote to the grid: its report, or its run-minted nodes, found by their `tap_run_id`. Two configurations of one action are two series, and neither reads the other's.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-action-series-1 | Previous Run Of The Same Configuration | Implemented | With two configurations of one action, `ctx.previous_run()` returns the latest complete run of the run's own configuration, never the other's, and `None` on a first run. | |
| req-tap-cares-action-series-2 | Only Complete Runs | Implemented | A run that ended `failed`, `abandoned` or concluded `partial`, and a `self_test_only` run, is never returned. | |
| req-tap-cares-action-series-3 | New Credential, New Series | Implemented | After a revision changes a configuration's `secret_ref`, the next run's `ctx.previous_run()` is `None`, although earlier complete runs of that configuration exist; this holds when the change restores a `secret_ref` an earlier revision named (A, then B, then A again). | `req-tap-cares-runconfig-series-3`. Stricter than the collector lookup, which matches on the ref alone. |
| req-tap-cares-action-series-4 | Bound To The Run's Own Revision | Implemented | With a run in flight under one `secret_ref`, a revision changes the configuration's `secret_ref` and a second run completes under it; the first run's `ctx.previous_run()` still returns only runs of its own series. | |

## Scheduling
----
RID: `req-tap-cares-action-schedule`

Status: `Proposed`

A `Schedule` targets an action's `RunConfiguration` through `SCHEDULED_TARGET`, exactly as it targets a collector's (`req-tap-cares-runconfig-selection`). At a due slot the scheduler calls `run_action` with that configuration and writes a `TRIGGERED_ACTION` edge from the `ScheduleFire` to the job, in the fire's one batch. A fire at an overlap limit is recorded `skipped` naming the blocking run. The scheduler's own rules (slot dedupe, missed count, `max_active_runs`) are unchanged.

A plugin bundle may seed a schedule for an action's configuration, as it may for a collector's. The schedule-grift guard accepts an action's configuration as a target.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-action-schedule-1 | A Schedule Runs An Action | Proposed | A schedule whose target is an action's configuration starts one `ActionJob` at its due slot, with a `TRIGGERED_ACTION` edge from the fire, written in the fire's batch. | |
| req-tap-cares-action-schedule-2 | Skipped At The Limit | Proposed | A fire for a configuration at its overlap limit is recorded `skipped` naming the blocking run and is not caught up later. | |
| req-tap-cares-action-schedule-3 | Bundles May Schedule Actions | Proposed | The schedule-grift guard passes a bundle `SCHEDULED_TARGET` to a seeded configuration that `CONFIGURES` a registered action. | |

## Capabilities And The Program Actor
----
RID: `req-tap-cares-action-capabilities`

Status: `Implemented`

| Capability | Gates |
| --- | --- |
| `cares.run_actions` (new) | Running any action with a chosen configuration, manually or as a self-test-only run |
| `cares.reconcile_actions` (new) | Materializing `Action` nodes from the registry (`reconcile_action_nodes`). Held by the bootloader, as `cares.reconcile_emitters` is; distinct from running an action |
| `cares.configure` (existing) | Creating, editing and deleting an action's configurations |
| `cares.manage_schedules`, `cares.toggle_schedules` (existing) | Scheduling an action's configuration, and enabling or disabling that schedule |

All are grid-wide. There is no per-action gate in the first version; grants scoped to one component are Issue# 1204 - tap for all three kinds (owner ruling 2026-12-04).

**The `tap_cares.action` program actor** is a built-in, program-only actor, and every action run executes as it. Its role holds `grid.read`, `grid.read_history`, `grid.write`, `grid.import_grift`, `grid.delete`, `files.create`, `files.update` and `files.read`. It does not hold `grid.reconcile`, any arming capability, or any scheduling capability. Like the collector's role, the grant is global and interim: any installed action can do anything in that list. The scheduler's role gains `cares.run_actions` so a schedule can fire an action, and the bootloader's gains `cares.reconcile_actions`.

**Who can cause an action to run.** A holder of `cares.run_actions`, directly. A holder of `cares.manage_schedules` or `cares.toggle_schedules`, by creating or enabling a schedule the scheduler then fires. A plugin, by seeding a schedule in its bundle. All three are intended (owner rulings 2026-12-04), and their consequence for an action that makes outbound calls is stated under `req-tap-cares-action-secrets`.

**What the action actor cannot write.** `grid.write` does not open the CARES control records. Creating or changing a `Schedule` or its `SCHEDULED_TARGET` needs the schedule capabilities, and writing a `RunConfiguration` needs `cares.configure`; both are checked when a batch closes, on every write path, and the action actor holds neither. The arming fields are written only by `arm_emitter`. So an action cannot schedule itself or another component, edit a configuration, or arm an emitter.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-action-capabilities-1 | Run Is Gated | Implemented | An actor with `cares.run_actions` can run any configuration of any action; one without it can run none. | |
| req-tap-cares-action-capabilities-2 | Existing Gates Cover Configuration And Schedules | Implemented | Writing an action's configuration requires `cares.configure`; scheduling it requires `cares.manage_schedules`; pausing it requires `cares.toggle_schedules`; no new capability gates either. | |
| req-tap-cares-action-capabilities-3 | Actor Role As Listed | Implemented | The `tap_cares.action` role holds exactly the capabilities listed, is assignable to programs only, and its description states that the grant is global and interim. | |
| req-tap-cares-action-capabilities-4 | Control Records Stay Closed | Implemented | A batch written as the `tap_cares.action` actor that creates or changes a `Schedule`, writes a `SCHEDULED_TARGET` edge, writes a `RunConfiguration` or its `CONFIGURES` edge, or sets an arming field is refused whole. | Enforced today for any actor without the capability by the batch-close checks in `tap_cares/schedule_consistency.py` and `tap_cares/run_configuration_consistency.py`. |
| req-tap-cares-action-capabilities-5 | Reconcile Is Gated | Implemented | `reconcile_action_nodes` is refused for an actor without `cares.reconcile_actions`; the bootloader's role holds it and the action actor's does not. | Mirrors `cares.reconcile_emitters`. Owner ruling 2026-12-04. |

## Operator Surfaces
----
RID: `req-tap-cares-action-surfaces`

Status: `Proposed`

- **Command.** `manage.py run_action <scope:key> [--configuration <entity id>] [--self-test-only] --as <username>` starts a run as the named operator, who must hold `cares.run_actions`, and prints the job's id.
- **Configuration.** The generic configuration list, page and typed editor serve an action's configurations with no action-specific code (`req-tap-cares-runconfig-web`).
- **Runs.** Core's own reads report an action run as they report the others: the run inspection tool and the status feed the run pages draw from. The run list and run detail pages themselves are in the administrivia plugin, a separate repository; showing `ActionJob` rows there, and a Run button for an action on the CARES landing page, is that plugin's change and is tracked there.
- **Inspection.** The run inspection tool reports an action run as it reports the others.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-action-surfaces-1 | Command Starts A Run | Proposed | `manage.py run_action` with a registered key and an operator holding `cares.run_actions` opens one `ActionJob` marked `manual_run`; without the capability it is refused. | |
| req-tap-cares-action-surfaces-2 | Generic Editor Works | Proposed | A configurable action's configuration can be created, edited and validated in the generic editor; a not-configurable action shows its seeded configuration as "Not configurable". | |
| req-tap-cares-action-surfaces-3 | Runs Are Readable | Proposed | The run inspection tool and the run status feed return an action run with its status, conclusion, configuration revision and report. | The run list and detail pages are the administrivia plugin's and are not a criterion of this spec. |

## The Sample Action
----
RID: `req-tap-cares-action-sample`

Status: `Implemented`

Core's in-tree test plugin, `validation_sample`, which already holds a sample collector and a sample emitter, ships one small action that is the reference an author copies. It exercises the parts of this spec a grid-only action uses: the declared class, registration, a configuration with one setting, the run phases, scopes, `ctx.submit_grift` with a run-minted node and a persistent one, a version-conditional write, the series, and a schedule. It does not exercise a secret or a self-test (it declares `NO_SECRETS` and `NO_SELF_TEST`), `ctx.files`, `ctx.record_effect`, the abort clean-up hook, or cancellation, which is not built; those are shown by the test actions in `tap_cares/tests/action_kit.py`. It has one setting (a greeting), declares `NO_SECRETS` and `NO_SELF_TEST`, and on each run writes one run-minted node holding the greeting and the previous run's id, maintains one persistent node marked with its configuration's id, declares one scope and completes it. Its tests are where "safe to run again" is shown, not asserted. A test profile seeds its configuration. Its schedule is created by an operator, on the stack and in the tests: the sample has a setting, so it is configurable, and no bundle may seed or schedule a configurable component's configuration (`req-tap-cares-runconfig-seed-guard-2`). Seeding a schedule for it from a profile is not built (owner ruling 2026-12-04: operator-created for now).

**As built.** The action is registered as `validation_sample:hello` (`actions/hello.py` in the plugin). Its run-minted type is `validation_sample__sample_greeting`, which inherits `RunMinted` and is keyed on `tap_run_id`, with the greeting and a nullable `previous_run_id`. Its persistent type is `validation_sample__sample_standing_greeting`, keyed on `run_configuration_id`, holding the greeting that configuration stands at: the sample reads it through Gryphon, writes nothing when it already agrees, creates it by natural key when it is absent, and otherwise updates it conditional on the version it read. The first write, when the node is absent, is not conditional: GRIFT's precondition is an expected version of a row that exists, and it has none for "must not exist". If another writer creates the node for the same configuration between the sample's read and its import, the import finds that row by its natural key and updates it to the sample's greeting; it does not refuse and it does not make a second row. Two runs of one configuration cannot do this to each other, because the sample declares no overlap within a configuration; a writer that is not a run of it can. Nothing is lost that the next run would not rewrite, since the node holds only what the configuration says, but an action whose first write must not overwrite needs a check of its own after the write, and authors copying the sample should know it. The two writes are two batches, the run's own result first. The greeting is a setting with no upper bound and is kept whole in each node's `greeting` field; a node's name is the greeting's leading characters, as many as `Entity.name` holds (255 today, read off the field), because that column refuses a longer value and does not shorten it. The test profile is `boot/core_ci.boot.json`, the one profile that installs the plugin: its `configurations` section carries the sample's one configuration, and no step of it schedules or fires the action.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-action-sample-1 | Runs From A Schedule | Implemented | On a stack booted with the test profile, a schedule an operator creates for the sample's configuration produces a `complete` `ActionJob` with one result node stamped with the job's id, and a second run's node names the first run as its previous run. | The done-test for the subsystem. It is proven in two halves, each by an automated check. **The boot half:** the cold-boot gate (`manage.py cold_boot_gate`, the required `cold-boot` check, which boots `core_ci` from an empty database) fails its `seed:boot-profile` step unless every run configuration the profile states is on the grid after the boot, configuring the component named, with the settings stated (`missing_profile_configurations`); the sample's is the one `core_ci` states. **Everything after the boot:** `tap_plugins/tests/test_sample_action.py` applies that same entry with the function boot applies it with, creates the schedule with `manage.py create_schedule` as an operator holding `cares.manage_schedules`, and drives two scheduler ticks. No single test does both; the two were also seen together by hand on a booted stack on 2026-12-06, which is an observation and not what the status rests on. |
| req-tap-cares-action-sample-2 | Not In A Production Profile | Implemented | No shipped production boot profile enables the sample action. | |
| req-tap-cares-action-sample-3 | Converges After A Half Run | Implemented | A run of the sample made to fail after its first batch commits leaves that batch visible and the job `failed`; the next run completes and leaves the grid as a single clean run would, apart from run records and run-minted results. | |
| req-tap-cares-action-sample-4 | Stale Write Conflicts | Implemented | With the sample's persistent node changed by another writer between the sample's read and its write, the sample's version-conditional batch is rejected and nothing of it is written. | |
| req-tap-cares-action-sample-5 | Two Configurations Keep Apart | Implemented | With two configurations of the sample, a run of one neither changes nor removes the persistent node the other maintains. | |

## Amendments To Other Specs
----
RID: `req-tap-cares-action-amendments`

Status: `Proposed`

The change that lands this spec amends, in the same pull request:

| Spec | Amendment |
| --- | --- |
| `spec-tap-cares-v0.md` | `req-tap-cares-v0-action` points here and its three earlier criteria are `Deprecated`; the system scope's "producing actions from processed data" becomes "running actions against the grid"; the scheduler requirement names actions |
| `spec-tap-cares-run.md` | An owner job may be an `ActionJob` (`-node-2`); `ActionJob` owns itself (new `-node-6`); the mop-up, the overlap rule and the abort clean-up hook name actions |
| `spec-tap-cares-run-configuration.md` | `CONFIGURES` may target an `Action`; a new requirement, `req-tap-cares-runconfig-action`, extends every component rule to actions and states where an action follows the collector |
| `spec-tap-cares-scheduler.md` | A schedule's target may be an action's configuration (`-scope-1`, new `-scope-6`); `TRIGGERED_ACTION` joins the edges; "schedule targets beyond collectors and emitters" in the Backlog now reads "collectors, emitters and actions" |

Criteria in those specs that are already built keep their text, and the new criteria extend them, so nothing is marked built for actions before the action build lands. The capability, the `tap_cares.action` role and the scheduler's grant are code, and land with the build (`req-tap-cares-action-capabilities`).

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-action-amendments-1 | Amended Together | Proposed | The pull request that lands this spec carries each amendment in the table, and each amended spec states that an action has runs, configurations and schedules under its rules. | |

## Deferred Action Work
----
RID: `req-tap-cares-action-backlog`

Status: `Backlog`

- **Declared write and read scope.** An action declaring the node and edge types it writes and reads, checked by core. Deferred as one housekeeping sweep with collectors and emitters declaring their outbound endpoints (owner ruling 2026-12-04).
- **Arming for outbound actions**, and a send record, on the emitter's model.
- **Dry run.** A mode that shows what a run would write without committing it.
- **A step journal.** Recording each step's result so a long or model-driven run can resume after a crash without repeating finished steps, bound to the code that started it.
- **Recording what a run read**, beyond what its batches and report already say.
- **A cooperative stop signal** (`req-tap-cares-run-backlog`).
- **Scoped grants** per action and per configuration (Issue# 1204 - tap), and a narrower actor than the shared `tap_cares.action`.
- **Chains between components.** Edges on the grid by which one component's run starts another's. Specified separately; this spec leaves one seam for it, the inbound edge that records what started a run (`req-tap-cares-action-job`).
- **The requester on the other jobs.** `CollectionJob` and `EmissionJob` record how a run was started but not who started it; `requested_by` should be added to both.
- **Retention** of failed and abandoned action runs (`req-tap-cares-run-backlog`).

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-action-backlog-1 | Deferred Work Named | Backlog | Each item above is tracked here and is not partly specified elsewhere in this spec. | |

## Prior Art

- **Kubernetes resource versions.** An update conditional on the version read is how a controller avoids acting on stale state; `entity_expected_version` is the grid's form of it.
- **Kubernetes controllers.** The reconcile pattern (read the current state, work out the desired state, write the difference) is why "safe to run again" recommends that form: a trigger then only wakes the action, and a missed or repeated one does no harm.
- **Temporal, AWS Step Functions, Zeebe.** None offers exactly-once effects; each runs a step at least once and relies on idempotent, keyed writes. The grid's natural keys play that part here. Their journals of step results are the model for the deferred step journal. Temporal also separates timing out an activity from stopping its code, which is the distinction the abandonment rules here keep.
- **ServiceNow Identification and Reconciliation.** It separates "is this the same thing" from "whose value wins", decides authority per attribute, and keeps each source's record. That is the basis of the guidance on writing a value another component also writes.
- **GitHub Actions and StackStorm.** Declarations that are not enforced (`required` inputs, output schemas off by default) are documented regrets, which is why every declaration here is required and checked at registration.
- **dbt and GitHub Actions.** Confinement that was conventional and not structural eroded in both. This spec says so plainly and does not claim a boundary it does not enforce.
