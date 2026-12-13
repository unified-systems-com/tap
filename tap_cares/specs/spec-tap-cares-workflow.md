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
| req-tap-cares-workflow-manifest | [Manifest Of Reach](#manifest-of-reach) | Proposed | Entries name kind, key and a required version range; checked at self-test and start; collector entries refused until `COLLECTOR_VERSION` exists (Q71, Q72a) |
| req-tap-cares-workflow-start | [Starting A Step Run](#starting-a-step-run) | Proposed | `ctx.start_run` starts one step with a name and an explicit configuration and waits for it |
| req-tap-cares-workflow-parent | [Parent Link](#parent-link) | Proposed | Each step run records its parent and its step name |
| req-tap-cares-workflow-authority | [Run Capability Checked](#run-capability-checked) | Proposed | The start checks the workflow actor and the requester each hold the step kind's run capability |
| req-tap-cares-workflow-status | [Parent Ending](#parent-ending) | Proposed | A parent never closes `complete` over a step that did not complete |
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

**`on_step_failure` method.** A method on the workflow class, `on_step_failure(self, step)`, where the workflow's own handling of a step that ends other than `complete` lives (Q68d, option a). It is called once for each such step, after the step has closed. It is declared, not inherited: a base-class no-op would be a silent default, which Q85c forbids, so a workflow that wants no handling writes an empty method.

**Decision point (flagged, George to confirm):** this spec reads "declared" as "defined on the workflow class" with no inherited body. If George meant an inherited no-op, this conflicts with Q85c and the wording changes.

## Manifest Of Reach

RID: `req-tap-cares-workflow-manifest`

Status: `Proposed`

The manifest is a declared set of entries. Each entry names a step's target by three things: its `kind`, its `key`, and a required version range `(min, max)`, both integers and both inclusive, checked against the target's own declared version constant. Example:

    {("collector", "vendor_x", (1, 3)), ("action", "reconcile", (2, 2))}

Version constants by kind, as they stand today:

- **action:** `ACTION_VERSION`, built.
- **emitter:** `EMITTER_VERSION`, built.
- **workflow:** `WORKFLOW_VERSION`, this spec.
- **collector:** none. `COLLECTOR_VERSION` is a Proposed requirement (`req-tap-cares-collector-version`, `spec-tap-cares-collector.md`), and no collector declares one. An entry naming a collector cannot be declared until it lands: registration refuses it and names the missing constant. This spec does not invent one (Q72a).

Checks:

- **At self-test:** each entry's target is registered, its version is within the range, and the step's configuration is valid.
- **At start:** the same version check, because a target can be redeployed between self-test and start.
- **On mismatch:** the start is refused, naming the declared range and the target's actual version.

No default range is allowed (Q85c): an entry without a range is refused at registration. The manifest is still the grant, reviewed with the workflow in code. The version range itself is proposed, pending George's confirmation (Q71).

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

A workflow with no shipped layout gets a generic viewer page, generated from its declaration and its runs. This is a first pass: its contents are a starting list, not a frozen design, and will be changed once real workflows exist.

**Job.** An operator opens a workflow to learn whether its latest run worked, where it failed if it did not, and what it is allowed to start.

**Shape.** A profile (one object in full), not a board.

**Contents (starting list):**

- **Header:** the workflow's name, its `WORKFLOW_VERSION`, and its latest run's status as a badge. A failed latest run is the one loud element on the page.
- **Summary tiles:** latest status, step count, steps that did not complete, and manifest entries.
- **Steps:** each step's name, kind, key, the manifest entry it came from, and the entry's version range against the target's actual version.
- **How the steps connect:** the parent-link tree, drawn as a graph with steps as nodes and parent-to-step links as edges.
- **Latest run, per step:** status, start and finish times (viewer-local), `closed_by`, `failure_kind`, and the errors in the sealed report.
- **Recent runs:** the latest runs of this workflow, newest first, with status, timing and an error summary. How many to show by default is a number George sets (Q72d); the page pages through the rest rather than refusing (`paginate, don't refuse`).
- **Provenance, collapsed:** the manifest source, the run sources, and the time basis.

**Reuse, not new.** It is built the way the generic viewer is built: a synthetic page from a GRIFT subgraph, served by the route pattern of `object_view` (`tap_web/views.py`, with `tap_web/data/entity-viewer.grift.json` as the model). It uses a Search over the workflow's run tree, the graph panel (`tap_viz/panels/graph_panel`) for the steps, and the viewer panel (`tap_web/panels/viewer_panel.html`) for the field and table sections. The graph's backdrop is the graph panel's existing one, whatever that is (Q72b). No new projection engine and no new layout engine.

**Layout.** The steps graph is placed by data: stage is a step's depth in the parent-link tree and order is `started_at`, both stamped by the search. Whether the graph runtime can place by a stamped stage without new JavaScript is not verified. If it cannot, the gap is a tap_viz capability, not a viewer-local layout (Q72c).

**Design (design-page).** A profile. The header answers "what is this and should I worry" in two seconds. The subject block holds the facts a reader would otherwise scroll for: name, version, latest status, and the latest run's start and finish. The steps and their connections come next. The recent-runs table is the widest section and what a return visit scrolls to. Every section opens with a meaning line. Three states stay distinct: a step not observed in any run (not observable), a step observed with no errors (observed empty), and a step that failed. Times are viewer-local. The workflow's own `ENTITY_ICON` sits beside the title (`tap_grid/specs/spec-grid-icon.md`).

## Decisions

These were open in the draft and are now ruled by George (Q68, Q69, 2026-12-12) unless marked **Decision point**.

- **Q68d (step failure): ruled ii, refined by option a.** No per-call policy parameter. The start call returns the step's final status. The workflow's own handling lives in the `on_step_failure` method on the class, which is required (Declared Choices). Alternative (i), a declared per-call policy (`fail_parent`, `continue`, `cancel_parent`), is kept in Future if real workflows need one.
- **Q69a (requester check): ruled yes.** Whoever starts a workflow must also hold the run capability of each step kind it starts.
- **Q69b (worker queue): ruled yes, with the number open.** Workflow runs use a separate queue, so a waiting parent never holds a collector thread. **Decision point:** the worker pool size for that queue is George's to set. It is an explicit, required deployment setting with no default (Q85c), and this spec picks no number.
- **Q69c (live view): ruled status only for v1.** The view shows status, timing and errors from the run rows. The progress read source is in Future.
- **Q71 (reach version): proposed yes, George to confirm.** Each manifest entry carries a required version range checked against the target's declared version constant, at self-test and at start. Mismatches refuse, naming both versions. No default range (Q85c).
- **Q72a (collector version): new question.** Collectors declare no version constant today (`req-tap-cares-collector-version` is Proposed). Recommended: a collector entry is refused until that requirement lands. The alternative is to add a constant now, which would be inventing one before its rules exist.
- **Q72b (viz backdrop): new question.** The note said the viz uses dots in the background. On origin/main the graph backdrop is a 40px grid (`tap_viz/static/tap_viz/css/panel-graph.css`, `.tap-cy-static-grid`), and no dot pattern exists in the repo, specs or branches checked. Is the dot version on a branch not yet merged, or is the note wrong? This spec names no pattern and reuses whatever the graph panel uses.
- **Q72c (generic viewer model): new question.** The only generic viewer on main is the entity viewer (`object_view`, `tap_web/data/entity-viewer.grift.json`). No plugin-specific viewer page was found. Is the entity viewer the page meant? Also: can the graph runtime place steps by a stamped stage with no new JavaScript? If not, that is a tap_viz capability to ask for.
- **Q72d (recent runs page size): new question.** The generic viewer shows recent runs one page at a time. The page size is a limit George must set (no arbitrary limits without asking); the spec picks none.

## Known Gaps

Stated so that the next design starts from them. Each is accepted for v1.

- **Cycles are not refused.** A workflow may start itself or a chain that returns to itself. Avoiding cycles is the author's job in v1. The analysis that was drafted (refusing re-entry on `(kind, key)`, which makes ancestry chains finite without a limit, and the cost that a workflow may not fan out to itself) is recorded in **Future**.
- **Force-stopping a parent leaves its started steps running.** A parent is stopped with the existing stop processes (`cares.stop_runs`, `tap_cares/services/stop.py`, `req-tap-cares-cancel-stop`), which kill the worker process running it. Steps it already started are separate runs in their own processes, so they keep running until they close or their own deadline ends them. The operator must stop them separately. Cooperative cancel fan-out is not in v1.
- **No cooperative cancel for a workflow.** Cooperative cancel (`spec-tap-cares-run-cancel.md`) is not built, so a workflow is stopped the way any run is stopped today.
- **Waiting holds a thread.** A waiting parent holds a worker thread on its own queue (Q69b).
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
