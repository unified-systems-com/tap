# tap-cares Workflow Specification

**Status: DRAFT for design review. No implementation code until George approves this spec.**

Tracked by tap#1894. The decisions below are George's rulings (Q68, Q69, 2026-12-12), except the one marked **Decision point**, which is still open.

## Philosophy

A workflow is a CARES component that starts other CARES components and waits for them. It is the first version of "an action that can call other CARES components": it reuses most of the action machinery (run record, run configuration, schedule, deadline, overlap, self-test, secrets, the same stop processes) and diverges from it in the places listed under A Separate Kind. Those divergences are the design, not an accident of copying.

Version 1 is lean by design. The aim is a workflow that works end to end. Anything the first few workflows do not need is in **Future** or **Known Gaps**, and the design is revisited once those workflows exist.

## Goals

| | | |
| :---: | --- | --- |
| 1. | Reuse, then diverge deliberately | The run record, configuration, schedule, deadline, overlap, self-test, secrets and stop processes are the existing ones; a workflow's own kind, job model, start call, manifest, parent link and queue are where it differs |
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
| req-tap-cares-workflow-start | [Starting A Step Run](#starting-a-step-run) | Proposed | `ctx.start_run` starts one step with a name and an explicit configuration and waits for it |
| req-tap-cares-workflow-parent | [Parent Link](#parent-link) | Proposed | Each step run records its parent and its step name |
| req-tap-cares-workflow-authority | [Run Capability Checked](#run-capability-checked) | Proposed | The start checks the workflow actor and the requester each hold the step kind's run capability |
| req-tap-cares-workflow-status | [Parent Ending](#parent-ending) | Proposed | A parent never closes `complete` over a step that did not complete |
| req-tap-cares-workflow-nested-wait | [Nested Waits](#nested-waits) | Proposed | A workflow step runs inline on its parent's thread; collector, emitter and action steps run on the default queue |
| req-tap-cares-workflow-view | [Shipped View](#shipped-view) | Proposed | An optional run layout a workflow may ship; administrivia uses it when present |
| req-tap-cares-workflow-admin-list | [Administrivia Workflow List](#administrivia-workflow-list) | Proposed | The CARES page lists each workflow with its version and latest run |
| req-tap-cares-workflow-generic-viewer | [Generic Workflow Viewer](#generic-workflow-viewer) | Proposed | A workflow with no shipped layout gets a generic profile page built from its declaration and runs |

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
- **Queue:** workflow runs use their own worker queue, a required setting (Q69b).

Sites that branch on kind (`kinds_holding` in `tap_cares/registry.py`, the run-kind branch in `run_record.py`) each gain a branch with its own test. No shared kind registry is added. The run record shape, the lifecycle, the deadline, overlap, self-test, secrets and the stop processes are not divergences.

## Declared Choices

RID: `req-tap-cares-workflow-declaration`

Status: `Proposed`

A workflow declares in its class body: `WORKFLOW_VERSION` (an integer of 1 or more), `DEADLINE`, configuration, secrets, self-test, overlap, its manifest (below) and its `on_step_failure` method. Its declaration checks are its own copy (A Separate Kind). Registration refuses a class missing any of them. Nothing is inferred from absence.

**`on_step_failure` method (required, Q70 ruled).** A method on the workflow class, `on_step_failure(self, step)`, where the workflow's own handling of a step that ends other than `complete` lives (Q68d, option a). It is called once for each such step, after the step has closed. It is required on every workflow. There is no inherited default: a workflow without its own `on_step_failure` is refused at registration. A workflow that wants no handling writes an empty method, so the choice is always visible in the class.

## Manifest Of Reach

RID: `req-tap-cares-workflow-manifest`

Status: `Proposed`

The manifest is a declared set of entries. Each entry names a step's target by three things: its `kind`, its `key`, and a required version range `(min, max)`, both integers and both inclusive, checked against the target's own declared version constant. Example:

    {("collector", "vendor_x", (1, 3)), ("action", "reconcile", (2, 2))}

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

## Starting A Step Run

RID: `req-tap-cares-workflow-start`

Status: `Proposed`

The workflow's context offers one call:

    step = ctx.start_run(
        name="fetch_vendor",           # required; unique within this parent run
        kind="collector",              # collector | emitter | action | workflow
        key="vendor_x",                # must be in the manifest
        configuration=cfg_id,          # named explicitly; never inherited
    )

`name` is required. It identifies the step while it runs: the step's run record stores it beside the parent link, so a live view can say which step is running, not only that one is. A name is unique within its parent: a start whose name is already used under the same parent is refused before a row is created. There is no default name.

`configuration` is required, and the step never inherits the parent's. The call waits: the parent does not continue until the step has closed, then returns the step's final status. The call does not handle a non-complete step. The workflow's handling lives in `on_step_failure` on the class (Declared Choices), which core calls for that step. There is no per-call policy parameter (Q68d, ruled ii, refined by option a). The call runs the same checks as a scheduled run of that step (configuration live and of the right kind, envelope resolves), then creates the step row with its parent link and runs it.

Version 1 has no parallel steps. A workflow that wants two steps at once starts them one after another, with a known cost, recorded in Known Gaps.

## Nested Waits

RID: `req-tap-cares-workflow-nested-wait`

Status: `Proposed`

A workflow may start a workflow. Where the child runs is part of this requirement, because a child on the workflow queue can deadlock its parent.

**Decision (ruled by design review, to be confirmed by George with this PR).** A step of kind `workflow` runs *inline* on its parent's worker thread, as its own run row, linked by `parent_run_id`. A step of kind `collector`, `emitter` or `action` is enqueued on the `default` queue, and the parent waits on it while holding its workflow-queue thread.

**Why no deadlock.** A workflow-queue thread waits only on default-queue steps. Those are leaf jobs: an action cannot start a run, so a default-queue job never waits on another job. The waits-for graph therefore has edges only from workflow threads to default jobs, and it cannot cycle. An inline child shares its parent's thread and adds no edge. A chain of nested workflows costs one thread, whatever its depth.

**Why not suspend and resume.** The task backend is Steady Queue on `django.tasks`, which runs each task to completion. A workflow's `act()` calls `ctx.start_run` and expects the step's status back. Suspending a parent would mean replaying workflow code or rewriting the authoring model as continuations.

**Costs, stated so George approves them with the design.**

1. *Throughput is bounded by the pool.* Workflow concurrency is the workflow queue's thread count. George ruled its starting value 2 (Q81): a required setting with no code default, adjusted from measurement. Nesting does not add threads, so a deep chain holds one thread, and a wide set of parents waits for threads.
2. *Terminating a parent ends its inline children.* An inline child runs in its parent's process, so `terminate` of the parent ends it too. The run-cancel spec's one-run-per-process rule is amended to match (see `req-tap-cares-cancel-terminate` in `spec-tap-cares-run-cancel.md`). A cooperative cancel still reaches an inline child at its own checkpoints.
3. *A child keeps its own run record.* The inline child has its own run row, its own deadline, and its own sealed report, linked by `parent_run_id`. Only where it runs changes.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-workflow-nested-wait-1 | Workflow Child Runs Inline | Proposed | A `workflow` step runs on its parent's thread as its own run row, with `parent_run_id` set. | |
| req-tap-cares-workflow-nested-wait-2 | Other Kinds On Default Queue | Proposed | A `collector`, `emitter` or `action` step is enqueued on the default queue. | |
| req-tap-cares-workflow-nested-wait-3 | Deeper Than The Pool Completes | Proposed | A workflow nesting deeper than the workflow queue's thread count completes. | Test target for PR 5. |
| req-tap-cares-workflow-nested-wait-4 | Terminate Covers Inline Children | Proposed | `terminate` of a parent ends its inline children; a run whose process holds an unrelated run is still refused. | Amends `spec-tap-cares-run-cancel.md`. |

## Inert Job Model (PR 4)

The `WorkflowJob` model and its migration are in tap, and nothing creates one. The model is a plain `BaseModel` in PR 4 and does **not** carry `RunMixin`. That matters: the mop-up sweep enrols every `RunMixin` type (`tap_cares/run_lifecycle.py`, `run_types()`), and an enrolled type with no owner branch in `_as_owner` makes the scratch sweep refuse the whole instance (`tap_plugins/datadir/_scratch.py:262`). So the record stays a plain model here. **PR 5 adds `RunMixin` and makes `WorkflowJob` a run type, with its owner branch and the wiring below, in the same PR.**

**The first code that creates a `WorkflowJob` (PR 5's start call) must, in the same PR, wire it into:**

1. the run lifecycle's sweep and abandonment (`tap_cares/run_lifecycle.py`), so an abandoned workflow run is closed by the mop-up;
2. run-configuration status (`tap_cares/run_configuration_status.py`), so its occupancy and counts are read;
3. `model_links` (`tap_cares/model_links.py`);
4. the target lists in `tap_cares/apps.py`.

Each is one branch per site, each tested (no kind table). `tap_cares/tests/test_workflow_job_inert.py` fails the moment non-test code creates a `WorkflowJob`, so this cannot be skipped. Until then the rows that need the wiring stay Proposed.

## PR 5a: The Run Type And Its Actor

`WorkflowJob` carries `RunMixin` from PR 5a, so the mop-up sweep enrols it, and `run_lifecycle._as_owner` binds it to the workflow program actor `tap_cares.workflow` (group `tap_cares.workflow`, bundle `grid.read` and `grid.write`, seeded at boot). The model is at version 2 (migration 0026 for the fields, 0027 for the version step). PR 5a is inert: no code path creates a `WorkflowJob`. Its wiring allowance in the inert guard covers the owner branch, the model-link record and the actor description, and PR 5b, the first creator, removes that allowance with the start call. The start capabilities (`cares.run_collectors`, `cares.run_emitters`, `cares.run_actions`, the workflow run capability) join the role in PR 5b, with the requester check (Q69a) as the real limit.

## Parent Link

RID: `req-tap-cares-workflow-parent`

Status: `Proposed`

Each run model gains `parent_run_id`: a nullable plain UUID, indexed, with no foreign key, the same convention as `run_id` on run-minted nodes. A top-level run has it null. A step run also stores `step_name`, the name given to `ctx.start_run`, beside it. The run tree is a search over `parent_run_id`, and `(parent_run_id, step_name)` identifies a step within its parent.

## Run Capability Checked

RID: `req-tap-cares-workflow-authority`

Status: `Proposed`

The start checks that the workflow's actor holds the run capability for the step's kind (`cares.run_collectors`, `cares.run_emitters`, `cares.run_actions`, and the workflow capability for a nested workflow). The step then runs as its own component under its own declared secret kinds. The workflow never reads another component's envelope.

The requester who started the workflow must also hold the run capability for each step kind the workflow starts (Q69a, ruled yes). A start checks both the workflow's actor and the requester, and a step is refused unless both hold the capability.

## Parent Ending

RID: `req-tap-cares-workflow-status`

Status: `Proposed`

The workflow's own code decides its conclusion, and each step's conclusion is recorded on the parent's report as a declared scope. A parent closes `complete` only when its own code says so and every step completed. Otherwise it closes `failed` with reason `step_not_complete`. A parent never reads `complete` over an unfinished or failed step.

## Shipped View

RID: `req-tap-cares-workflow-view`

Status: `Proposed`

A workflow may ship a run layout: a Projection, an Elevation and a Layout bound to the `WorkflowJob` run kind, in its GRIFT bundle, with its layout module under `static/<plugin>/js/projections/`. It is optional. Administrivia shows it when present (`req-tap-cares-workflow-admin-list`). When it is absent, the generic viewer is used (Generic Workflow Viewer).

The layout reads existing data only. Status, timing and errors come from the run rows (Q69c). In-flight counts are not on the grid and are not in v1. The view shows a run's report once the run has closed.

The extension point is general: any component kind may bind a run view the same way. Only the workflow kind is specified here.

## Administrivia Workflow List

RID: `req-tap-cares-workflow-admin-list`

Status: `Proposed`

The CARES page gains a Workflows section: a simple list, one row per registered workflow, showing its name, its `WORKFLOW_VERSION`, its latest run's status and time, and a link to its viewer. It sits in the Future Subsystems area of the CARES homepage (`spec-tap-cares-administrivia.md`), beside receivers, emitters and actions. A more elegant listing is a later change.

## Generic Workflow Viewer

RID: `req-tap-cares-workflow-generic-viewer`

Status: `Proposed`

A workflow with no shipped layout gets a generic viewer page, generated from its declaration and its runs. It is modelled on the administrivia plugin system view (the page you get by clicking a plugin: its declared and used nodes and edges, `plugin_taxonomy.html` and `plugin_taxonomy.js` in the administrivia plugin). It is a first pass: its contents are a starting list, not a frozen design, and will be changed once real workflows exist.

**Job.** An operator opens a workflow to learn whether its latest run worked, where it failed if it did not, and what it is allowed to start.

**Shape.** A profile of one workflow, drawn as a graph with its tables beside it, as the plugin system view does. The graph and the tables come from the same server-side facts, so they cannot disagree.

**Graph (the plugin system view's model):**

- **Declared:** each manifest entry (its kind, key and version range) is a node, the workflow's reach.
- **Used:** each step is a node, and each parent-to-step link is an edge.
- **Count states, as the plugin system view draws them:** a declared entry no run has used yet is drawn dashed (never observed); a step that ran is drawn solid (observed); a target that cannot be observed is drawn ghosted (not observable). The legend names each state, as the plugin system view's legend does.

**Contents (starting list, beside the graph):**

- **Header:** the workflow's name, its `WORKFLOW_VERSION`, and its latest run's status as a badge. A failed latest run is the one loud element on the page.
- **Summary tiles:** latest status, step count, steps that did not complete, and manifest entries.
- **Steps:** each step's name, kind, key, the manifest entry it came from, and the entry's version range against the target's actual version.
- **Latest run, per step:** status, start and finish times (viewer-local), `closed_by`, `failure_kind`, and the errors in the sealed report.
- **Recent runs:** the 25 most recent runs of this workflow per page, newest first, with status, timing and an error summary. The page pages through older runs rather than refusing them (`paginate, don't refuse`). The page size is 25 (Q72d, ruled).
- **Provenance, collapsed:** the manifest source, the run sources, and the time basis.

**Reuse.** The viewer is the standard graph panel (`tap_viz/panels/graph_panel`) with the viewer panel (`tap_web/panels/viewer_panel.html`) for the tables, on a synthetic page served the way `object_view` serves its pages. It does not roll its own graph. The panel's dot background is a panel option (`req-viz-panel-background`), not a viewer-local style (Q72b, ruled: the standard graph panel, with an option to draw dots). The graph's placement is data: stage is a step's depth in the parent-link tree and order is `started_at`, both stamped by the search. Whether the graph runtime can place by a stamped stage without new JavaScript is not verified. If it cannot, the gap is a tap_viz capability, asked for as a follow-on.

**Design (design-page).** A profile. The header answers "what is this and should I worry" in two seconds. The subject block holds the facts a reader would otherwise scroll for: name, version, latest status, and the latest run's start and finish. The graph and its legend come next, then the steps table, then the recent-runs table, which is what a return visit scrolls to. Every section opens with a meaning line. Three states stay distinct: a declared entry never used, a step observed, and a target not observable. Times are viewer-local. The workflow's own `ENTITY_ICON` sits beside the title (`tap_grid/specs/spec-grid-icon.md`).

## Decisions

These were open in the draft and are now ruled by George (Q68, Q69, 2026-12-12) unless marked **Decision point**.

- **Q68d (step failure): ruled ii, refined by option a.** No per-call policy parameter. The start call returns the step's final status. The workflow's own handling lives in the `on_step_failure` method on the class, which is required (Declared Choices). Alternative (i), a declared per-call policy (`fail_parent`, `continue`, `cancel_parent`), is kept in Future if real workflows need one.
- **Q69a (requester check): ruled yes.** Whoever starts a workflow must also hold the run capability of each step kind it starts.
- **Q69b (worker queue): ruled yes, with the number open.** Workflow runs use a separate queue, so a waiting parent never holds a collector thread. **Decision point:** the worker pool size for that queue is George's to set. It is an explicit, required deployment setting with no default (Q85c), and this spec picks no number.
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
- **Force-stopping a parent ends its inline nested workflow steps, and leaves its other steps running.** A parent is stopped with the existing stop processes (`cares.stop_runs`, `tap_cares/services/stop.py`, `req-tap-cares-cancel-stop`), which kill the worker process running it. A nested workflow step runs inline in that process (`req-tap-cares-workflow-nested-wait`), so it ends with it. A collector, emitter or action step runs on the default queue as its own job, so it keeps running until it closes or its own deadline ends it. The operator stops those separately. Cooperative cancel fan-out is not in v1.
- **No cooperative cancel for a workflow.** Cooperative cancel (`spec-tap-cares-run-cancel.md`) is not built, so a workflow is stopped the way any run is stopped today.
- **Waiting holds a thread.** A waiting parent holds a worker thread on its own queue (Q69b). Nested workflows run inline, so a chain costs one thread (`req-tap-cares-workflow-nested-wait`).
- **No parallel steps.** Steps run one after another.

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
