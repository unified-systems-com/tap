# tap-cares Workflow Specification

**Status: approved for the MVP build. George ruled the build's open points on 2027-01-01 (Q496, Q497, Q498): steps are ordered by sequential `ctx.start_run` calls in `act()`, a step that does not complete fails the parent, the nested-wait decision below is confirmed, a workflow run takes a run configuration, and the `Workflow` node that configuration points at is built with the start call (Q500).**

Tracked by tap#1894. The decisions below are George's rulings (Q68, Q69, 2026-12-12; Q496 to Q500, 2027-01-01).

## Philosophy

A workflow is a CARES component that starts other CARES components and waits for them. It is the first version of "an action that can call other CARES components": it reuses most of the action machinery (run record, run configuration, schedule, deadline, overlap, self-test, secrets) and diverges from it in the places listed under A Separate Kind. Those divergences are the design, not an accident of copying.

Version 1 is lean by design. The aim is a workflow that works end to end. Anything the first few workflows do not need is in **Future** or **Known Gaps**, and the design is revisited once those workflows exist.

## Goals

| | | |
| :---: | --- | --- |
| 1. | Reuse, then diverge deliberately | The run record, configuration, schedule, deadline, overlap, self-test and secrets are the existing ones; there is no operator stop for a workflow run in the MVP (Known Gaps); a workflow's own kind, job model, start call, manifest, parent link and queue are where it differs |
| 2. | A plain call | A workflow calls a step run with an explicit configuration and waits for it |
| 3. | Declared reach | A workflow starts only the components its manifest names |
| 4. | A readable run tree | Each step run names its parent, so the run tree is one search |
| 5. | Honest endings | A parent never reports `complete` over a step that did not complete |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-cares-workflow-kind | [A Separate Kind](#a-separate-kind) | Proposed | Workflow is its own kind with its own copy of the action checks; actions are untouched |
| req-tap-cares-workflow-declaration | [Declared Choices](#declared-choices) | Proposed | `WORKFLOW_VERSION`, deadline, configuration, secrets, self-test, overlap, manifest and `on_step_failure` declared in the class body |
| req-tap-cares-workflow-manifest | [Manifest Of Reach](#manifest-of-reach) | Proposed | Entries name kind, key and a required version range; checked at self-test and start; collector entries use `COLLECTOR_VERSION`, built with workflows (Q71, Q72a) |
| req-tap-cares-workflow-entry | [Starting A Workflow Run](#starting-a-workflow-run) | Proposed | `run_workflow` is the one way a workflow run starts: capability, requester, configuration, admission, one lifecycle batch, one task on the workflow queue |
| req-tap-cares-workflow-schedule | [Scheduling](#scheduling) | Proposed | A schedule targets a workflow's run configuration and starts it through `run_workflow`, with a `TRIGGERED_WORKFLOW` edge from the fire |
| req-tap-cares-workflow-start | [Starting A Step Run](#starting-a-step-run) | Proposed | `ctx.start_run` starts one step with a name and an explicit configuration; the call waits for the step to close and returns its job row |
| req-tap-cares-workflow-parent | [Parent Link](#parent-link) | Proposed | Each step run records its parent and its step name |
| req-tap-cares-workflow-authority | [Run Capability Checked](#run-capability-checked) | Proposed | The start checks the workflow actor and the requester each hold the step kind's run capability |
| req-tap-cares-workflow-status | [Parent Ending](#parent-ending) | Proposed | A parent never closes `complete` over a step that did not complete |
| req-tap-cares-workflow-nested-wait | [Nested Waits](#nested-waits) | Proposed | A workflow step runs inline on its parent's thread; collector, emitter and action steps run on the default queue |
| req-tap-cares-workflow-view | [Shipped View](#shipped-view) | Proposed | An optional run layout a workflow may ship; administrivia uses it when present |
| req-tap-cares-workflow-admin-list | [Administrivia Workflow List](#administrivia-workflow-list) | Proposed | The CARES page lists each workflow with its version; its latest-run column is Deferred with node-2 (Q127) |
| req-tap-cares-workflow-generic-viewer | [Generic Workflow Viewer](#generic-workflow-viewer) | Proposed | A workflow with no shipped layout gets a generic profile page built from its declaration and runs |
| req-tap-cares-workflow-queue | [Workflow Queue](#workflow-queue) | Proposed | The workflow queue's pool is a required boot setting, 4 (Q128a), outside the queue thread table |
| req-tap-cares-workflow-node | [Workflow Node And Reach Edge](#workflow-node-and-reach-edge) | Proposed | A registered workflow has a `Workflow` node, reconciled at boot (its `HAS_WORKFLOW_JOB` edge is deferred, node-2) |
| req-tap-cares-workflow-reach-edge | [Workflow Node And Reach Edge](#workflow-node-and-reach-edge) | Proposed | A `REACHES` edge from the workflow node to each registered manifest target, reconciled from `MANIFEST` |

## A Separate Kind

RID: `req-tap-cares-workflow-kind`

Status: `Proposed`

A workflow is a `WorkflowBase` subclass registered with `register_workflow` at app `ready()`. Its job row is a `WorkflowJob` carrying `RunMixin`, so it has the status, conclusion, `closed_by`, report and deadline fields of the other kinds.

**Workflows copy the action checks; they do not share them.** The declaration checks an action passes at registration (`tap_cares/registry.py`, the action block) are copied into the workflow's own module, and the workflow owns that copy from there. The workflow does not import from the action module, and this spec does not change actions. An action is the place a workflow's design starts from, not a dependency the workflow reaches back into: a change to an action's checks leaves the workflow's checks alone, and the reverse holds too.

Where a workflow diverges from an action (this list is the whole of it):

- **Base class and registry:** `WorkflowBase` and `register_workflow`, not `ActionBase` and `register_action`.
- **Job model:** `WorkflowJob`, carrying `RunMixin`.
- **Declaration:** its own copy of the checks, `WORKFLOW_VERSION` where an action has `ACTION_VERSION`, the manifest with version ranges, and the `on_step_failure` method.
- **Start call:** `ctx.start_run`, which starts a step and waits for it. An action has no equivalent.
- **Parent link:** each step run stores its parent and its step name.
- **Queue:** workflow runs use their own worker queue, a required setting (Q69b; pool size Q128a).

Sites that branch on kind (`kinds_holding` in `tap_cares/registry.py`, the run-kind branch in `run_record.py`) each gain a branch with its own test. No shared kind registry is added. The run record shape, the lifecycle, the deadline, overlap, self-test and secrets are not divergences. The stop processes do not reach a workflow run in the MVP: it ends when its code returns or at its deadline through the mop-up, and its steps can be stopped one by one (Known Gaps; George, Q502 a, 2027-01-01).

## Declared Choices

RID: `req-tap-cares-workflow-declaration`

Status: `Proposed`

A workflow declares in its class body: `WORKFLOW_VERSION` (an integer of 1 or more), `DEADLINE`, configuration, secrets, self-test, overlap, its manifest (below) and its `on_step_failure` method. Its declaration checks are its own copy (A Separate Kind). Registration refuses a class missing any of them. Nothing is inferred from absence.

**The shared choices are declared as an action declares them.** Configuration is `CONFIG_SCHEMA` with `CONFIG_SCHEMA_VERSION`, or `RUN_CONFIGURATION = NOT_CONFIGURABLE`. Overlap is `OVERLAP_WITHIN_CONFIGURATION` and `OVERLAP_ACROSS_CONFIGURATIONS`, each a stated boolean. Secrets are `SECRET_KINDS`, or `SECRETS = NO_SECRETS`. Self-test is a `self_test(cls, config)` classmethod, or `SELF_TEST = NO_SELF_TEST`; a class that states both is refused. Registration checks each of these in this version. What this version does with two of them is narrower than the declaration, and is stated in Known Gaps: a workflow's `self_test` is not run, and a workflow's code is handed no secret envelope.

**`on_step_failure` method (required, Q70 ruled).** A method on the workflow class, `on_step_failure(self, step)`, where the workflow's own handling of a step that ends other than `complete` lives (Q68d, option a). It is called once for each such step, after the step has closed. It is required on every workflow. There is no inherited default: a workflow without its own `on_step_failure` is refused at registration. A workflow that wants no handling writes an empty method, so the choice is always visible in the class.

## Manifest Of Reach

RID: `req-tap-cares-workflow-manifest`

Status: `Proposed`

The manifest is a declared set of entries. Each entry names a step's target by three things: its `kind`, its `key`, and a required version range `(min, max)`, both integers and both inclusive, checked against the target's own declared version constant. Example:

    {("collector", "validation_sample:vendor_x", (1, 3)), ("action", "validation_sample:reconcile", (2, 2))}

Version constants by kind, as they stand today:

- **action:** `ACTION_VERSION`, built.
- **emitter:** `EMITTER_VERSION`, built.
- **workflow:** `WORKFLOW_VERSION`, this spec.
- **collector:** `COLLECTOR_VERSION`, built as part of this workflow work (Q72a, ruled: build it now). It is the collector's own class-body integer, with the rules of `req-tap-cares-collector-version` (`spec-tap-cares-collector.md`), which are in scope here. Once it exists, collector reach entries are allowed and check against it like the others. Until then an entry naming a collector is refused at registration, naming the missing constant.

Checks:

- **At self-test:** each entry's target is registered, its version is within the range, and the step's configuration is valid.
- **At start:** the same version check, because a target can be redeployed between self-test and start.
- **On mismatch:** the start is refused, naming the declared range and the target's actual version.

No default range is allowed (Q85c): an entry without a range is refused at registration. The manifest is still the grant, reviewed with the workflow in code. The required version range is ruled yes (Q71).

## Starting A Workflow Run

RID: `req-tap-cares-workflow-entry`

Status: `Proposed`

`run_workflow(workflow, run_configuration=…, idempotency_key=…)` in `tap_cares/services/workflow.py` is the one way a workflow run starts, and the only code that creates a `WorkflowJob`. It follows `run_action` (`req-tap-cares-action-entry`), and differs only where this section says so.

A workflow run takes a run configuration (George, Q498, 2027-01-01: "yes it takes a run configuration. note that it will also need to define configurations for the components that it calls too, which is expected and fine."). The configuration is chosen as for every kind (`req-tap-cares-runconfig-selection`): the workflow's only configuration, or the one the caller names. It points at the workflow's `Workflow` node by a `CONFIGURES` edge (`req-tap-cares-workflow-node`; George, Q500, 2027-01-01).

**Where the steps' configurations live.** *This paragraph is atc2's reading of the second sentence of Q498, not George's words, recorded for George to see at approval.* The workflow's own configuration carries the run-configuration id of each step, in the settings its `CONFIG_SCHEMA` declares. The runner pins the configuration's current revision when the task starts and gives the workflow that revision's settings, read-only, as `ctx.settings`. The workflow passes each id to `ctx.start_run(configuration=…)` itself. A step never inherits the parent's configuration, and core resolves nothing on the workflow's behalf.

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-workflow-entry-1 | One Entry Point | Proposed | Only `run_workflow` creates a `WorkflowJob` and only it enqueues `run_workflow_job`. The task runs nothing and writes nothing for a payload `run_workflow` did not write: the job must have been created in the named lifecycle batch, that batch's source must be `tap_cares.workflow`, the named workflow node must exist, and the job's configuration must not configure a different workflow. A job whose configuration was retired by the time its task is delivered is not left queued: it closes `misconfigured` (entry-7). | Replaces the inert guard (PR 4 to 5a). |
| req-tap-cares-workflow-entry-2 | Capability And Requester | Proposed | The caller must hold `cares.run_workflows`, and must be a named user: a start with no user is refused before any read or write. The user's id is recorded as `requested_by`, and each step start is checked against that user (`req-tap-cares-workflow-authority`). The run itself executes as the `tap_cares.workflow` program actor, which does not hold `cares.run_workflows`. A request made with a scoped access token is refused before any read or write, whatever its scopes (Known Gaps). | |
| req-tap-cares-workflow-entry-3 | One Transaction | Proposed | The lifecycle batch, the admission check, the `WorkflowJob` and the enqueue commit together or not at all. The job opens `running` through `open_run` as its own owner job. | |
| req-tap-cares-workflow-entry-4 | Refused At The Limit | Proposed | A start at the workflow's declared overlap limit is recorded as one closed `failed` job with `refusal_reason` `overlap_refused` and `blocked_by_job_id`, and no task is enqueued. | Same record as an action's. |
| req-tap-cares-workflow-entry-5 | Idempotency Key | Proposed | A repeated start of the same configuration with the same non-empty `idempotency_key` returns the run the first one opened. A non-empty key is unique within its configuration in the database, so two starts at once with one key cannot both commit. | The same constraint as the other run kinds. |
| req-tap-cares-workflow-entry-6 | The Workflow Queue | Proposed | The task is enqueued on the workflow queue (`req-tap-cares-workflow-queue`), never the default queue. | Q69b. |
| req-tap-cares-workflow-entry-7 | Claim, Pin And Code Identity | Proposed | The first execution to claim the job writes `task_started_at`, `deadline_at` (task start plus `DEADLINE`) and the code identity (`workflow_version`, plugin slug, release, commit, source hash) in one write; a second delivery runs nothing. The task then pins `run_configuration_history_id` and `run_configuration_version`. A class that does not load, a configuration that cannot be read, was retired or no longer configures the workflow, or a requester that no longer exists closes the run `failed` with reason `misconfigured` before any workflow code runs. | |
| req-tap-cares-workflow-entry-8 | Lifecycle Batch Holds Only The Run | Proposed | The run's lifecycle batch carries the `WorkflowJob` and its own writes and nothing else. Each step run rides its own lifecycle batch. The batch is closed when the run concludes `complete` and failed otherwise, by the execution that claimed the start, or by the mop-up when no execution is left to do it. | |

A workflow run has no self-test phase and no secret envelope in this version (Known Gaps). A workflow run is not linked to its node by an edge (`req-tap-cares-workflow-node-2`, deferred): a run names its configuration, and the configuration's `CONFIGURES` edge names the node.

## Scheduling

RID: `req-tap-cares-workflow-schedule`

Status: `Proposed`

A `Schedule` targets a workflow's `RunConfiguration` through `SCHEDULED_TARGET`, exactly as it targets an action's (`req-tap-cares-action-schedule`). At a due slot the scheduler calls `run_workflow` with that configuration and writes a `TRIGGERED_WORKFLOW` edge from the `ScheduleFire` to the `WorkflowJob`, in the fire's one batch. `TRIGGERED_WORKFLOW` is the workflow twin of `TRIGGERED_ACTION`: internal-only and keyless. A fire at an overlap limit is recorded `skipped` naming the blocking run. The scheduler's own rules (slot dedupe, missed count, `max_active_runs`) are unchanged, and a schedule's active runs count its live workflow runs.

**The scheduler is the requester.** The scheduler's program actor starts the run, so it is recorded as `requested_by`, as for a scheduled action, and the scheduler role holds `cares.run_workflows`. Each step start is then checked against the scheduler actor (Q69a, `req-tap-cares-workflow-authority`), which holds the collector and action run capabilities. Who may create a schedule is the scheduler's own rule (`cares.manage_schedules`), unchanged.

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-workflow-schedule-1 | A Schedule Runs A Workflow | Proposed | A schedule whose target is a workflow's configuration starts one `WorkflowJob` at its due slot through `run_workflow`, requested by the scheduler actor, with a `TRIGGERED_WORKFLOW` edge from the fire, written in the fire's batch. | Mirrors `req-tap-cares-action-schedule-1`. |
| req-tap-cares-workflow-schedule-2 | Skipped At The Limit | Proposed | A fire for a configuration at its overlap limit is recorded `skipped` naming the blocking run, writes no `TRIGGERED_WORKFLOW` edge, and is not caught up later. | |

## Starting A Step Run

RID: `req-tap-cares-workflow-start`

Status: `Proposed`

The workflow's context offers one call:

    step = ctx.start_run(
        name="fetch_vendor",           # required; unique within this parent run
        kind="collector",              # collector | emitter | action | workflow
        key="validation_sample:vendor_x",   # the full registry key; must be in the manifest
        configuration=cfg_id,          # named explicitly; never inherited
    )

`name` is required. It identifies the step while it runs: the step's run record stores it beside the parent link, so a live view can say which step is running, not only that one is. A name is unique within its parent: a start whose name is already used under the same parent is refused before a row is created. There is no default name.

**A workflow's own configuration stamps nothing.** A workflow imports nothing: each step writes under its own configuration and is stamped by it. A workflow's configuration that sets `stamp_dimensions` must therefore be refused, as an emitter's is, and not silently ignored. The rule and its refusal are `req-tap-cares-runconfig-stamp-dimensions` (`spec-tap-cares-run-configuration.md`), which owns them. That refusal is built with stamped dimensions (tap#907) and is not enforced by the workflow code here (Known Gaps).

`configuration` is required, and the step never inherits the parent's. The call waits: the parent does not continue until the step has closed, and the call then returns the step's job row with its final status and conclusion (`req-tap-cares-workflow-nested-wait`). A step is started only while its parent run is still running: a parent closed meanwhile, such as one abandoned at its deadline while it waited, starts nothing more, and the call is refused. The call does not handle a step that did not complete. The workflow's handling lives in `on_step_failure` on the class (Declared Choices), which core calls for that step. There is no per-call policy parameter (Q68d, ruled ii, refined by option a). The call runs the same checks as a scheduled run of that step (configuration live and of the right kind, envelope resolves), then creates the step row with its parent link and runs it.

**Manifest keys are full registry keys (`scope:key`).** A manifest key, and the `key` a start names, is the registry key of the target, `scope:key` (for example `validation_sample:fetch`). A bare key is refused at registration and at the start, so a workflow reaches only what its manifest names. *This is atc2's concurrence, not a George ruling, recorded here as a choice for George to see at approval:* it is explicit, and it fits Q85c (no guessing).

**Authority at the start (Q69a).** Before any row is written, the start checks that the workflow's own actor (`tap_cares.workflow`) and the requester each hold the run capability for the step's kind: `cares.run_collectors` for a collector, `cares.run_actions` for an action. The emitter and the nested workflow capabilities are added with their slices. A failed check refuses, names the actor that lacks the capability, and creates no row.

Version 1 has no parallel steps. A workflow that wants two steps at once starts them one after another, with a known cost, recorded in Known Gaps.

## Nested Waits

RID: `req-tap-cares-workflow-nested-wait`

Status: `Proposed`

A workflow may start a workflow. Where the child runs is part of this requirement, because a child on the workflow queue can deadlock its parent.

**Decision (ruled by design review, confirmed by George, Q497e, 2027-01-01).** A step of kind `workflow` runs *inline* on its parent's worker thread, as its own run row, linked by `parent_run_id`. A step of kind `collector`, `emitter` or `action` is enqueued on the `default` queue, and the parent waits on it while holding its workflow-queue thread.

**Why no deadlock.** A workflow-queue thread waits only on default-queue steps. Those are leaf jobs: an action cannot start a run, so a default-queue job never waits on another job. The waits-for graph therefore has edges only from workflow threads to default jobs, and it cannot cycle. An inline child shares its parent's thread and adds no edge. A chain of nested workflows costs one thread, whatever its depth.

**Why not suspend and resume.** The task backend is Steady Queue on `django.tasks`, which runs each task to completion. A workflow's `act()` calls `ctx.start_run` and expects the step's status back. Suspending a parent would mean replaying workflow code or rewriting the authoring model as continuations.

**Costs, stated so George approves them with the design.**

1. *Throughput is bounded by the pool.* Workflow concurrency is the workflow queue's thread count. George ruled the pool, "Q128 a set to 4" (Q128a, 2026-12-14; superseding the starting value 2 of Q81): a required boot setting with no code default, kept out of the `QUEUE_THREADS` code table, declared as `TAP_WORKFLOW_POOL` in each deployment's compose or deploy declaration (not in `boot/*.boot.json`, whose records do not carry queue settings), and adjusted from measurement. Nesting does not add threads, so a deep chain holds one thread, and a wide set of parents waits for threads.
2. *Terminating a parent ends its inline children.* An inline child runs in its parent's process, so `terminate` of the parent ends it too. The run-cancel spec's one-run-per-process rule is amended to match (see `req-tap-cares-cancel-terminate` in `spec-tap-cares-run-cancel.md`). A cooperative cancel still reaches an inline child at its own checkpoints.
3. *A child keeps its own run record.* The inline child has its own run row, its own deadline, and its own sealed report, linked by `parent_run_id`. Only where it runs changes.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-workflow-nested-wait-1 | Workflow Child Runs Inline | Proposed | A `workflow` step runs on its parent's thread as its own run row, with `parent_run_id` set. | |
| req-tap-cares-workflow-nested-wait-2 | Other Kinds On Default Queue | Proposed | A `collector`, `emitter` or `action` step is enqueued on the default queue. | |
| req-tap-cares-workflow-nested-wait-3 | Deeper Than The Pool Completes | Proposed | A workflow nesting deeper than the workflow queue's thread count completes. | Test target for PR 5. |
| req-tap-cares-workflow-nested-wait-4 | Terminate Covers Inline Children | Proposed | `terminate` of a parent ends its inline children; a run whose process holds an unrelated run is still refused. | Amends `spec-tap-cares-run-cancel.md`. |

## Inert Job Model (PR 4, history)

PR 4 merged the `WorkflowJob` model and its migration as a plain `BaseModel`, and nothing created one. That is history: PR 5a (see "PR 5a" below) makes it a run type with `RunMixin`, and the start call in PR 5b is the first code that creates a row. The rule for that first creator is the start call's (PR 5b, Q113 conditions) and it was enforced until then by the guard `tap_cares/tests/test_workflow_job_inert.py`, which allowed only the PR 5a wiring lines by exact text. The first creator retired that guard in full. `tap_cares/tests/test_workflow_job_one_creator.py` holds the rule that stays true: only `tap_cares/services/workflow.py` creates a `WorkflowJob`.

## PR 5a: The Run Type And Its Actor

`WorkflowJob` carries `RunMixin` from PR 5a, so the mop-up sweep enrols it, and `run_lifecycle._as_owner` binds it to the workflow program actor `tap_cares.workflow` (group `tap_cares.workflow`, bundle `grid.read` and `grid.write`, seeded at boot). The model is at version 2 (migration 0026 for the fields, 0027 for the version step). PR 5a is inert: no code path creates a `WorkflowJob`. Its wiring allowance in the inert guard covers the owner branch, the model-link record and the actor description, and PR 5b, the first creator, removes that allowance with the start call. The role's start capabilities are staged (Q113b, George "yes"): PR 5b-2a seeds `cares.run_collectors` and `cares.run_actions`, the two kinds it starts. `cares.run_emitters` and the workflow run capability join the role in the slice that first starts an emitter or nested workflow step (tracked in tap#1959). The requester check (Q69a) is the real limit at every start. The inert-guard allowance grows by two exact read lines in the new workflow modules (the parent-row read, PR 5b-2a); the runner (5b-2b) is the first creator, and the creation allowance is removed there.

## Parent Link

RID: `req-tap-cares-workflow-parent`

Status: `Proposed`

Each run model gains `parent_run_id`: a nullable plain UUID, indexed, with no foreign key, the same plain-id convention as the run stamp on run-minted nodes (`req-tap-cares-run-id`). A top-level run has it null. A step run also stores `step_name`, the name given to `ctx.start_run`, beside it. The run tree is a search over `parent_run_id`, and `(parent_run_id, step_name)` identifies a step within its parent.

## First Creator Checklist

`run_workflow` (`req-tap-cares-workflow-entry`) is the first code that creates a `WorkflowJob`. The PR that adds it wires, and tests, each of these:

1. the run lifecycle's sweep and abandonment: the mop-up sweeps `WorkflowJob` as the workflow actor, abandons a run past its deadline or whose task is dead, and seals the lifecycle batch of a run no execution is left to seal. A workflow class has no `on_abort` hook, so an abandoned run queues no clean-up;
2. run-configuration status (`tap_cares/run_configuration_status.py`) and admission (`tap_cares/run_record.py`), so a workflow configuration's occupancy and counts are read and its overlap limits are judged;
3. model links: `workflow_job` 4, `run_configuration` 7, `CONFIGURES` 4 and `schedule_fire` 5, each an identity step, with migrations 0035 (schema) and 0036 (versions);
4. the target lists in `tap_cares/apps.py`: `CONFIGURES` may point at a `workflow`.

It does not write `HAS_WORKFLOW_JOB`: that edge is deferred with `req-tap-cares-workflow-node-2` (Q127). The inert guard's wiring allowance is retired with it (see "Inert Job Model"). Source: tap#1936 item 2.

## Run Capability Checked

RID: `req-tap-cares-workflow-authority`

Status: `Proposed`

The start checks that the workflow's actor holds the run capability for the step's kind (`cares.run_collectors`, `cares.run_emitters`, `cares.run_actions`, and the workflow capability for a nested workflow). The step then runs as its own component under its own declared secret kinds. The workflow never reads another component's envelope.

The requester who started the workflow must also hold the run capability for each step kind the workflow starts (Q69a, ruled yes). A start checks both the workflow's actor and the requester, and a step is refused unless both hold the capability.

## Parent Ending

RID: `req-tap-cares-workflow-status`

Status: `Proposed`

The workflow's own code decides its conclusion, and each step is recorded on the parent's report as a declared scope, `complete` for a step that completed and `failed` for one that did not. The scope does not carry the step's own conclusion: a step that concluded `partial` shows as `failed` on the parent, and its own run record holds the detail. A parent closes `complete` only when its own code says so and every step completed. Otherwise it closes `failed` with reason `step_not_complete`. A parent never reads `complete` over an unfinished or failed step. A step is counted from the moment it is admitted: one whose outcome could not be read, because the wait itself failed, counts as a step that did not complete, even when the workflow's code catches that failure and goes on.

A step completed only when its run closed `complete` and concluded `complete`. A step that concluded `partial` or `failed`, closed `failed` or `abandoned`, or whose start was recorded as refused, did not complete: it is handed to `on_step_failure` and the parent closes `step_not_complete`. This is the definition run-configuration status uses (`req-tap-cares-run-conclusion-9`: `status = complete` never means "did what it was asked"), stated once in code (`runner.step_completed`). That a `partial` step fails its parent is atc2's reading of George's Q497d ("d fail the parent"), 2027-01-01, not George's words.

## Shipped View

RID: `req-tap-cares-workflow-view`

Status: `Proposed`

A workflow may ship a run layout: a Projection, an Elevation and a Layout bound to the `WorkflowJob` run kind, in its GRIFT bundle, with its layout module under `static/<plugin>/js/projections/`. It is optional. Administrivia shows it when present (`req-tap-cares-workflow-admin-list`). When it is absent, the generic viewer is used (Generic Workflow Viewer).

The layout reads existing data only. Status, timing and errors come from the run rows (Q69c). In-flight counts are not on the grid and are not in v1. The view shows a run's report once the run has closed.

The extension point is general: any component kind may bind a run view the same way. Only the workflow kind is specified here.

## Administrivia Workflow List

RID: `req-tap-cares-workflow-admin-list`

Status: `Proposed`

The CARES page gains a Workflows section: a simple list, one row per registered workflow, showing its name, its `WORKFLOW_VERSION`, its latest run's status and time (the latest-run column is Deferred with node-2, Q127, so until then it shows name, key, version and manifest size), and a link to its viewer. It sits in the Future Subsystems area of the CARES homepage (`spec-tap-cares-administrivia.md`), beside receivers, emitters and actions. A more elegant listing is a later change.

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-workflow-admin-list-1 | One Row Per Workflow | Proposed | The Workflows section has one row per registered workflow, and shows its name, key, `WORKFLOW_VERSION` and manifest size. | Declared from `workflow_registry`. |
| req-tap-cares-workflow-admin-list-2 | Latest Run Shown | Deferred | Each row shows the latest run's status and start time, from its `WorkflowJob`, or "never run" when there is none. | Reads the workflow node (`req-tap-cares-workflow-node`) and its `HAS_WORKFLOW_JOB` edges. |
| req-tap-cares-workflow-admin-list-3 | Links To The Viewer | Proposed | Each row links to its generic viewer page (`req-tap-cares-workflow-generic-viewer`), or to its shipped layout when one exists (`req-tap-cares-workflow-view`). | |
| req-tap-cares-workflow-admin-list-4 | Empty State | Proposed | With no workflow registered, the section says so in words and shows no table. | |

## Generic Workflow Viewer

RID: `req-tap-cares-workflow-generic-viewer`

Status: `Proposed`

A workflow with no shipped layout gets a generic viewer page, generated from its declaration and its runs. It is modelled on the administrivia plugin system view (the page you get by clicking a plugin: its declared and used nodes and edges, `plugin_taxonomy.html` and `plugin_taxonomy.js` in the administrivia plugin). It is a first pass: its contents are a starting list, not a frozen design, and will be changed once real workflows exist.

**Job.** An operator opens a workflow to learn whether its latest run worked, where it failed if it did not, and what it is allowed to start.

**Shape.** A profile of one workflow, drawn as a graph with its tables beside it, as the plugin system view does. The graph and the tables come from the same server-side facts, so they cannot disagree.

**Graph (the plugin system view's model):**

- **Declared reach:** the workflow node, and one `REACHES` edge from it to each manifest target that is registered (`req-tap-cares-workflow-reach-edge`). A manifest entry whose target is not registered has no node and no edge.
- **Steps are not drawn.** Step rows are table-only, before and after PR 5b-2. A parent link is a field, not an edge, until grid hotlinks or a tap_viz capability can draw it (Future). So the graph has no step nodes and no parent-to-step edges.
- **Count states, two, as the plugin system view draws them:** a `REACHES` edge whose target no run has reached yet is dashed (declared, never observed); an edge whose target a run has reached is solid (observed). Before PR 5b-2 no run exists to reach anything, so every edge is dashed. The legend names both states.

**Contents (starting list, beside the graph):**

- **Header:** the workflow's name and its `WORKFLOW_VERSION`. The latest run's status badge is Deferred with node-2 (Q127); once node-2 lands, a failed latest run becomes the one loud element on the page.
- **Summary tiles:** latest status (Deferred with node-2), step count, steps that did not complete, and manifest entries.
- **Steps:** each step's name, kind, key, the manifest entry it came from, and the entry's version range against the target's actual version.
- **Latest run, per step (Deferred with node-2):** status, start and finish times (viewer-local), `closed_by`, `failure_kind`, and the errors in the sealed report.
- **Recent runs (Deferred with node-2):** the 25 most recent runs of this workflow per page, newest first, with status, timing and an error summary. The page pages through older runs rather than refusing them (`paginate, don't refuse`). The page size is 25 (Q72d, ruled).
- **Provenance, collapsed:** the manifest source, the run sources, and the time basis.

**Reuse.** The viewer is the standard graph panel (`tap_viz/panels/graph_panel`) with the viewer panel (`tap_web/panels/viewer_panel.html`) for the tables, on a synthetic page served the way `object_view` serves its pages. It does not roll its own graph. The panel's dot background is a panel option (`req-viz-panel-background`), not a viewer-local style (Q72b, ruled: the standard graph panel, with an option to draw dots). The graph's placement is data: the workflow node is stage 0, its registered `REACHES` targets are stage 1, and `_order` is the manifest's declaration order. The viewer's layout module stamps them (`data._stage`, `data._order`), and the ranked layout of `spec-viz-nested-projection.md` places by them. A Search cannot stamp them, so the stamping belongs to the layout module, not the search. If a stamped stage cannot be placed without new JavaScript, the gap is a tap_viz capability, asked for as a follow-on.

**Search binding (Q117a, ruled).** The graph panel binds a Search rooted at the workflow node (`req-tap-cares-workflow-node`). The Search returns the workflow node, its registered target nodes, and the `REACHES` edges between them (`req-tap-cares-workflow-reach-edge`). The count states are drawn on those edges. The viewer PR must confirm that the graph panel draws edges between the nodes a Search returns; if it cannot, the gap is a tap_viz capability. It returns no step rows, before or after PR 5b-2: the steps table reads step rows through the seam (`workflow_steps`), and the graph draws none. A declared target with no registered node is listed in the manifest table, not drawn (not observable).

**First-pass acceptance criteria.** The viewer's contents are the list above. Each is an acceptance criterion:

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-workflow-generic-viewer-1 | Declaration Header | Proposed | The page header shows the workflow's name and `WORKFLOW_VERSION`. The latest-run status badge is deferred with node-2 (Q127): it cannot be read until `HAS_WORKFLOW_JOB` exists. | Latest-run badge deferred with node-2. |
| req-tap-cares-workflow-generic-viewer-2 | Manifest Table | Proposed | The manifest table shows each entry's kind, key, required range, the target's actual version, and whether the target is registered. | |
| req-tap-cares-workflow-generic-viewer-3 | Declared Reach Graph | Proposed | The graph draws the workflow node and one `REACHES` edge per registered target, dashed until a run reaches the target and solid after, with a legend naming both states. | Through the search binding above. Before PR 5b-2 every edge is dashed. |
| req-tap-cares-workflow-generic-viewer-9 | Not Observable In The Table | Proposed | A manifest entry whose target is not registered is listed in the manifest table as not observable, and is not drawn. | Table only. |
| req-tap-cares-workflow-generic-viewer-4 | Recent Runs Paged | Deferred | Recent runs show 25 per page, newest first, with pagination to older runs. | Q72d. |
| req-tap-cares-workflow-generic-viewer-5 | Failure From The Sealed Report | Deferred | The latest run's errors come from its sealed report, `failure` and `failure_kind`. | |
| req-tap-cares-workflow-generic-viewer-6 | In-Progress Shown By Status | Deferred | A running or queued run shows its status, and no per-step progress beyond status. | Q69c: status only for v1. |
| req-tap-cares-workflow-generic-viewer-7 | Steps Table After 5b | Proposed | After PR 5b-2, each step's job row appears in the steps table with its name, kind, key and the range against the target's version. | Table only. The graph draws no steps in this version; a parent-to-step edge is Future (grid hotlinks). |
| req-tap-cares-workflow-generic-viewer-8 | Provenance Collapsed | Proposed | Provenance (manifest source, run sources, time basis) is collapsed at the foot of the page. | |

**Design (design-page).** A profile. The header answers "what is this and should I worry" in two seconds. The subject block holds the facts a reader would otherwise scroll for: name, version, latest status and the latest run's start and finish (both Deferred with node-2). The graph and its legend come next, then the steps table, then the recent-runs table, which is what a return visit scrolls to. Every section opens with a meaning line. Three states stay distinct: a declared edge never reached (dashed), an edge reached by a run (solid), and a manifest target not observable (listed in the table, never drawn). Times are viewer-local. The workflow's own `ENTITY_ICON` sits beside the title (`tap_grid/specs/spec-grid-icon.md`).

## Workflow Queue

RID: `req-tap-cares-workflow-queue`

Status: `Proposed`

Workflow runs run on their own queue, so a waiting parent never holds a collector thread (Q69b). The queue's pool is a required boot setting with no code default, outside the queue thread table, and is 4 (Q128a, George, 2026-12-14). It is declared as `TAP_WORKFLOW_POOL` (`docker-compose.yml`, `tap/serving.py` `workflow_pool()`); the settings and the entrypoint refuse a stack that does not declare it, and the connection budget counts it.

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-workflow-queue-1 | Pool Is Required | Proposed | `TAP_WORKFLOW_POOL` is required: a missing, zero, negative or non-integer value refuses, with no code default. | Built in PR 5d. |
| req-tap-cares-workflow-queue-2 | Pool Outside The Thread Table | Proposed | The workflow queue is not in `QUEUE_THREADS`; the connection budget and the production worker configuration both count it at the declared pool. | Built in PR 5d. |

## Workflow Node And Reach Edge

RID: `req-tap-cares-workflow-node`

Status: `Proposed`

**The one rule (Q127, 2026-12-14).** Q127 deferred one edge: `HAS_WORKFLOW_JOB`, which is `req-tap-cares-workflow-node-2`. It did not defer the node (node-1) or the `REACHES` edges (reach-edge-1 and -2). The node is built with the start call (George, Q500, 2027-01-01, option a): a workflow run takes a run configuration (Q498), and a run configuration must point at its component's node. The `REACHES` edges and `HAS_WORKFLOW_JOB` stay deferred (George, Q496b, 2027-01-01: "b yes to defer both") and follow in their own PR. Every item that reads a workflow's runs *by the workflow* needs node-2, because a `WorkflowJob` carries no workflow key, and is Deferred with it: the admin list's latest run (admin-list-2), the viewer's latest-run badge (generic-viewer-1), the latest run's sealed-report errors (generic-viewer-5), recent runs (generic-viewer-4), and in-progress by status (generic-viewer-6).

A registered workflow has an on-grid `Workflow` node, mirroring the `Action` node: its NATURAL_KEY is the workflow registry key, and it is reconciled from `workflow_registry` at boot, as `reconcile_action_nodes` does for actions. Its fields are `name`, `workflow_registry`, `workflow_version`, `deadline_seconds`, and `secret_kinds`. `register_workflow` takes the display `name`, which is required and never derived from the key. `reconcile_workflow_nodes` is the only writer of `Workflow` rows; it runs at boot beside the other kinds' reconciles under the capability `cares.reconcile_workflows`, which the bootloader role holds, and it never retires a row. A run configuration's `CONFIGURES` edge may point at a `Workflow` node. Each workflow run is linked to its node by `HAS_WORKFLOW_JOB`, which would be written at start, so "latest run of this workflow" is an edge query. That edge is deferred out of the start call (Q127, 2026-12-14; see node-2 and its Future note), so until it lands the latest-run items wait for it. Ruled by George as Q116 a.

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-workflow-node-1 | Node Per Registered Workflow | Proposed | Boot reconciles one `Workflow` node per registered workflow, keyed by the registry key. | Mirrors `req-tap-cares-action-node`. Built with the start call (Q500). |
| req-tap-cares-workflow-node-2 | Run Linked At Start | Deferred | Starting a run writes a `HAS_WORKFLOW_JOB` edge from the workflow node to the run's `WorkflowJob`. | Deferred out of the start call (Q127, 2026-12-14; see the Future note). Not built in 5b-2a. |

Future (George, Q127, 2026-12-14): the `HAS_WORKFLOW_JOB` edge is deferred out of the start call. Only the edge. The node (node-1) is built (Q500). The `REACHES` edges were not deferred by Q127 and are deferred by Q496b. Until node-2 lands, a run has no edge to its workflow, and the items listed in the one rule above wait for it.

RID: `req-tap-cares-workflow-reach-edge`

Status: `Proposed`

Each registered manifest target a workflow declares gets a `REACHES` edge from the workflow node to that target's collector, emitter, action or workflow node. Boot writes the edges from the workflow's `MANIFEST`, and removes an edge when its entry leaves the manifest. Targets with no registered node get no edge, and the viewer lists them as not observable. Ruled by George as Q117 a.

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-workflow-reach-edge-1 | Edge Per Registered Target | Proposed | Each manifest entry whose target is registered has one `REACHES` edge from the workflow node. | |
| req-tap-cares-workflow-reach-edge-2 | Edge Removed With Its Entry | Proposed | An edge whose manifest entry has left the workflow's `MANIFEST` is removed at the next boot reconcile. | |

## Decisions

These were open in the draft and are now ruled by George (Q68, Q69, 2026-12-12) unless marked **Decision point**.

- **Q68d (step failure): ruled ii, refined by option a.** No per-call policy parameter. The start call returns the step's final status. The workflow's own handling lives in the `on_step_failure` method on the class, which is required (Declared Choices). Alternative (i), a declared per-call policy (`fail_parent`, `continue`, `cancel_parent`), is kept in Future if real workflows need one.
- **Q69a (requester check): ruled yes.** Whoever starts a workflow must also hold the run capability of each step kind it starts.
- **Q69b (worker queue): ruled yes.** Workflow runs use a separate queue, so a waiting parent never holds a collector thread. The pool is 4 (Q128a, below): an explicit, required boot setting with no default (Q85c).
  - **Q128a (2026-12-14, George, "Q128 a set to 4"):** the pool is 4, a required boot setting with no code default, kept out of `QUEUE_THREADS`. It supersedes the starting value 2 of Q81. It is declared as `TAP_WORKFLOW_POOL` in the deployment's compose or deploy declaration (`docker-compose.yml` for the dev and CI stacks; `tap-deploy-aws` for the box). `boot/*.boot.json` records do not carry queue settings. The syntax is strict digits with no sign, padding or leading zero, at least 1 (`tap/serving.py` `workflow_pool()`, mirrored by `docker/entrypoint.sh`); the settings and the entrypoint refuse a stack that does not declare it.
- **Q69c (live view): ruled status only for v1.** The view shows status, timing and errors from the run rows. The progress read source is in Future.
- **Q70 (`on_step_failure`): ruled, required.** Every workflow declares its own `on_step_failure` method. There is no inherited default, and a workflow without one is refused at registration.
- **Q71 (reach version): ruled yes.** Each manifest entry carries a required `(min, max)` version range, checked against the target's declared version constant at self-test and at start. A mismatch refuses, naming both versions. No default range (Q85c).
- **Q72a (collector version): ruled, build now.** `COLLECTOR_VERSION` is built as part of this work, and the rules of `req-tap-cares-collector-version` are in scope. Collector reach entries are allowed once it exists. The question was framed as "build it as part of workflows, so reach entries can name collectors?" and George answered yes.
- **Q72b (viz background): ruled.** The viewer uses the standard graph panel. The graph panel gains a dot-background option (`req-viz-panel-background`), modelled on the administrivia plugin system view's dots, which that view draws with its own CSS rather than the graph panel. The option is general, not workflow-specific.
- **Q72c (viewer model): ruled.** The viewer is modelled on the administrivia plugin system view (declared and used nodes and edges), not the entity viewer.
- **Q72d (recent runs page size): ruled 25 per page.**
- **Q69c, Q68d and the rest:** as above.

## Known Gaps

Stated so that the next design starts from them. Each is accepted for v1.

- **Cycles are not refused.** A workflow may start itself or a chain that returns to itself. Avoiding cycles is the author's job in v1. The analysis that was drafted (refusing re-entry on `(kind, key)`, which makes ancestry chains finite without a limit, and the cost that a workflow may not fan out to itself) is recorded in **Future**.
- **An operator cannot stop a workflow run.** The stop service (`cares.stop_runs`, `tap_cares/services/stop.py`, `req-tap-cares-cancel-stop`) resolves collection, emission and action runs, and was not extended to a `WorkflowJob`. A workflow run ends when its code returns, or at its deadline, when the mop-up abandons it; a parent closed that way starts no further step (Starting A Step Run). A collector or action step is its own job on the default queue: the operator can stop it with the stop service, and otherwise it runs until it closes or its own deadline ends it. George ruled this for the MVP on 2027-01-01 (Q502: "q502 a", option a being no operator stop in the MVP); extending the stop service to a workflow run is the first item of the next slice. Cooperative cancel fan-out is not in v1.
- **No cooperative cancel for a workflow.** Cooperative cancel (`spec-tap-cares-run-cancel.md`) is not built for any run kind.
- **Waiting holds a thread.** A waiting parent holds a worker thread on its own queue (Q69b; pool size Q128a). Nested workflows run inline, so a chain costs one thread (`req-tap-cares-workflow-nested-wait`).
- **No parallel steps.** Steps run one after another.
- **A workflow's self-test is declared and not run.** Registration requires the choice (`self_test` or `SELF_TEST = NO_SELF_TEST`), and no code calls a workflow's `self_test` in this version: a run has no self-test phase, and nothing checks the manifest "at self-test" (Manifest Of Reach). The check at each step start is built and is the one that refuses.
- **A workflow's code is handed no secret envelope.** Registration requires the choice (`SECRET_KINDS` or `SECRETS = NO_SECRETS`) and the node records the declared kinds, and the runner resolves no envelope for the workflow and passes none to `act()`. Each step runs under its own configuration and its own envelope.
- **A bundle cannot yet seed a schedule for a workflow.** The schedule-grift guard accepts a seeded `SCHEDULED_TARGET` to a collector's, an emitter's or an action's configuration, and was not extended to a workflow's. A schedule for a workflow is created through the schedule service.
- **No formal ordering convention.** Steps are ordered by the sequence of `ctx.start_run` calls in `act()` (Q496a). A declared ordering call-out is part of the next slice (George, Q499, 2027-01-01: "it's part of the next slice").
- **`ctx.settings` is read-only at the top level only.** A nested object or list inside the settings can still be changed in memory by the workflow's own code during the run; nothing stored changes, and the next run reads the stored revision.
- **A request made with a scoped access token cannot start a workflow.** The runner checks each step against the requester in a worker, where the token's scopes are not known, so it would check the user's full grants. `run_workflow` therefore refuses such a request with a message that says so (atc2's ruling, 2027-01-01). Recording the request's scopes on the run, so that each step is checked within them, is built when a route or an agent tool first reaches `run_workflow`; today its callers are code and the scheduler.
- **A workflow configuration that sets `stamp_dimensions` is not yet refused here.** The refusal is `req-tap-cares-runconfig-stamp-dimensions`'s, built with stamped dimensions (tap#907).

## Future

Not needed for v1. Added after the first few workflows show what is needed.

- **Cycle protection.** Refuse a start whose `(kind, key)` is already on the ancestry of the starting run. This makes every chain finite by construction, with no numeric limit, because each pair appears at most once. Its cost: a workflow cannot start itself, even for fan-out with different configurations. If fan-out is needed, the identity becomes `(kind, key, configuration)`, which loses the finiteness, and a limit then needs its own justification.
- **Cooperative cancel fan-out.** A parent's cancel reaches its running steps at their checkpoints, and the parent closes `cancelled` only after each step has closed or been recorded as unconfirmed. Depends on `spec-tap-cares-run-cancel.md`, and on the graceful-kill design George has deferred.
- **Terminate semantics for a parent.** What a force stop of a parent should do to its steps, once the first workflows show whether that matters.
- **Grid hotlinks.** A parent-step relation as a hotlink on the grid, not only a field. Follows George's yes on e: manifest first.
- **Richer progress events.** Scope names and in-flight counts for the live view (`req-tap-cares-collector-job-logs`, and a tap_viz read source for progress, Q69c).
- **Declared failure policy.** The alternative (i) to Q68d: a per-call step-failure policy argument on each start call, if real workflows need one.
- **Parallel steps.** Start several steps and wait for all or any.

## Traceability

The traceability fragment `specs/traceability/tap-cares-workflow.md` is regenerated with `manage.py guards --sync-accounting --sync-evidence` after this spec is settled.
