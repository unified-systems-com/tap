# tap-cares Workflow Specification

**Status: DRAFT for design review. No implementation code until George approves this spec.**

Tracked by tap#1894. The decisions below are George's rulings (Q68, Q69, 2026-12-12), except the one marked **Decision point**, which is still open.

## Philosophy

A workflow is a CARES component that starts other CARES components and waits for them. It is the first version of "an action that can call other CARES components": it uses the action machinery unchanged (run record, run configuration, schedule, deadline, overlap, self-test, secrets, the same stop processes) and adds one capability, starting child runs.

Version 1 is lean by design. The aim is a workflow that works end to end. Anything the first few workflows do not need is in **Future** or **Known Gaps**, and the design is revisited once those workflows exist.

## Goals

| | | |
| :---: | --- | --- |
| 1. | Reuse the action machinery | The run record, configuration, schedule, deadline, overlap, self-test, secrets and stop processes are the existing ones |
| 2. | A plain call | A workflow calls a child run with an explicit configuration and waits for it |
| 3. | Declared reach | A workflow starts only the components its manifest names |
| 4. | A readable run tree | Each child run names its parent, so the run tree is one search |
| 5. | Honest endings | A parent never reports `complete` over a child that did not complete |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-cares-workflow-kind | [A Separate Kind](#a-separate-kind) | Proposed | Workflow is its own CARES component kind, sharing the action declaration checks |
| req-tap-cares-workflow-declaration | [Declared Choices](#declared-choices) | Proposed | Version, deadline, configuration, secrets, self-test, overlap and the manifest are declared in the class body |
| req-tap-cares-workflow-manifest | [Manifest Of Reach](#manifest-of-reach) | Proposed | The manifest names the `(kind, key)` pairs the workflow may start; a start outside it is refused; checked at start and at self-test |
| req-tap-cares-workflow-start | [Starting A Child Run](#starting-a-child-run) | Proposed | `ctx.start_run` starts one child with an explicit configuration and waits for it |
| req-tap-cares-workflow-parent | [Parent Link](#parent-link) | Proposed | Each child run records its parent in a plain indexed field |
| req-tap-cares-workflow-authority | [Run Capability Checked](#run-capability-checked) | Proposed | The start checks the workflow actor holds the child kind's run capability |
| req-tap-cares-workflow-status | [Parent Ending](#parent-ending) | Proposed | A parent never closes `complete` over a child that did not complete |
| req-tap-cares-workflow-view | [Shipped View](#shipped-view) | Proposed | A workflow may ship a run view through the viz extension point, reading existing run data |

## A Separate Kind

RID: `req-tap-cares-workflow-kind`

Status: `Proposed`

A workflow is a `WorkflowBase` subclass registered with `register_workflow` at app `ready()`. Its job row is a `WorkflowJob` carrying `RunMixin`, so it has the status, conclusion, `closed_by`, report and deadline fields of the other kinds.

The declaration checks in `tap_cares/actions/base.py` are moved into a shared function that both kinds call. A workflow is not an action with a flag. Sites that branch on kind (`kinds_holding` in `tap_cares/registry.py`, the run-kind branch in `run_record.py`) each gain a branch, and each branch has a test. No shared kind registry is added.

## Declared Choices

RID: `req-tap-cares-workflow-declaration`

Status: `Proposed`

A workflow declares in its class body everything an action declares: `ACTION_VERSION`, `DEADLINE`, configuration, secrets, self-test and overlap. It also declares its manifest (below). Registration refuses a class missing any of them. Nothing is inferred from absence.

## Manifest Of Reach

RID: `req-tap-cares-workflow-manifest`

Status: `Proposed`

The manifest is a declared set of `(kind, key)` pairs, for example `{("collector", "vendor_x"), ("action", "reconcile")}`. A start of any pair not in it is refused before a row is created. The self-test checks that each manifest pair is registered and that its configuration is valid, so a broken manifest fails before a run starts.

The manifest is the grant. It is reviewed with the workflow in code.

## Starting A Child Run

RID: `req-tap-cares-workflow-start`

Status: `Proposed`

The workflow's context offers one call:

    child = ctx.start_run(
        kind="collector",              # collector | emitter | action | workflow
        key="vendor_x",                # must be in the manifest
        configuration=cfg_id,          # named explicitly; never inherited
    )

`configuration` is required, and the child never inherits the parent's. The call waits: the parent does not continue until the child has closed, then returns the child's final status. What a non-complete child means is the workflow's own code's decision; there is no per-call policy parameter (Q68d, ruled ii). The call runs the same checks as a scheduled run of that child (configuration live and of the right kind, envelope resolves), then creates the child row with its parent link and runs it.

Version 1 has no parallel children. A workflow that wants two children at once starts them one after another, with a known cost, recorded in Known Gaps.

## Parent Link

RID: `req-tap-cares-workflow-parent`

Status: `Proposed`

Each run model gains `parent_run_id`: a nullable plain UUID, indexed, with no foreign key, the same convention as `run_id` on run-minted nodes. A top-level run has it null. The run tree is a search over that field.

## Run Capability Checked

RID: `req-tap-cares-workflow-authority`

Status: `Proposed`

The start checks that the workflow's actor holds the run capability for the child's kind (`cares.run_collectors`, `cares.run_emitters`, `cares.run_actions`, and the workflow capability for a nested workflow). The child then runs as its own component under its own declared secret kinds. The workflow never reads another component's envelope.

The requester who started the workflow must also hold the run capability for each child kind the workflow starts (Q69a, ruled yes). A start checks both the workflow's actor and the requester, and a child is refused unless both hold the capability.

## Parent Ending

RID: `req-tap-cares-workflow-status`

Status: `Proposed`

The workflow's own code decides its conclusion, and each child's conclusion is recorded on the parent's report as a declared scope. A parent closes `complete` only when its own code says so and every child completed. Otherwise it closes `failed` with reason `child_not_complete`. A parent never reads `complete` over an unfinished or failed child.

## Shipped View

RID: `req-tap-cares-workflow-view`

Status: `Proposed`

A workflow plugin ships in its GRIFT bundle a Projection, an Elevation and a Layout bound to the `WorkflowJob` run kind. The projection is a search over the run tree: job rows with their status, `started_at`, `finished_at`, `closed_by`, `failure_kind` and the sealed report. The layout is the plugin's module under `static/<plugin>/js/projections/`, placing runs by depth in the parent-link tree and by `started_at`, reading typed fields only.

The live view shows status, timing and errors from the run rows only (Q69c, ruled status only). Status and timing refresh on panel input change (`req-viz-panel-inputs-3`). In-flight counts are not on the grid and are not in v1. The view shows a run's report once the run has closed.

The extension point is general: any component kind can bind a run view the same way. Only the workflow kind is specified here.

## Decisions

These were open in the draft and are now ruled by George (Q68, Q69, 2026-12-12) unless marked **Decision point**.

- **Q68d (child failure): ruled ii.** No `on_child_failure` parameter. The start call returns the child's final status, and the workflow's own code decides what it means. Alternative (i), a declared per-call policy (`fail_parent`, `continue`, `cancel_parent`), is kept in Future if real workflows need one.
- **Q69a (requester check): ruled yes.** Whoever starts a workflow must also hold the run capability of each child kind it starts.
- **Q69b (worker queue): ruled yes, with the number open.** Workflow runs use a separate queue, so a waiting parent never holds a collector thread. **Decision point:** the worker pool size for that queue is George's to set. It is an explicit, required deployment setting with no default (Q85c), and this spec picks no number.
- **Q69c (live view): ruled status only for v1.** The view shows status, timing and errors from the run rows. The progress read source is in Future.

## Known Gaps

Stated so that the next design starts from them. Each is accepted for v1.

- **Cycles are not refused.** A workflow may start itself or a chain that returns to itself. Avoiding cycles is the author's job in v1. The analysis that was drafted (refusing re-entry on `(kind, key)`, which makes ancestry chains finite without a limit, and the cost that a workflow may not fan out to itself) is recorded in **Future**.
- **Force-stopping a parent leaves its started children running.** A parent is stopped with the existing stop processes (`cares.stop_runs`, `tap_cares/services/stop.py`, `req-tap-cares-cancel-stop`), which kill the worker process running it. Children it already started are separate runs in their own processes, so they keep running until they close or their own deadline ends them. The operator must stop them separately. Cooperative cancel fan-out is not in v1.
- **No cooperative cancel for a workflow.** Cooperative cancel (`spec-tap-cares-run-cancel.md`) is not built, so a workflow is stopped the way any run is stopped today.
- **Waiting holds a thread.** A waiting parent holds a worker thread on its own queue (Q69b).
- **No parallel children.** Children run one after another.

## Future

Not needed for v1. Added after the first few workflows show what is needed.

- **Cycle protection.** Refuse a start whose `(kind, key)` is already on the ancestry of the starting run. This makes every chain finite by construction, with no numeric limit, because each pair appears at most once. Its cost: a workflow cannot start itself, even for fan-out with different configurations. If fan-out is needed, the identity becomes `(kind, key, configuration)`, which loses the finiteness, and a limit then needs its own justification.
- **Cooperative cancel fan-out.** A parent's cancel reaches its running children at their checkpoints, and the parent closes `cancelled` only after each child has closed or been recorded as unconfirmed. Depends on `spec-tap-cares-run-cancel.md`, and on the graceful-kill design George has deferred.
- **Terminate semantics for a parent.** What a force stop of a parent should do to its children, once the first workflows show whether that matters.
- **Grid hotlinks.** A parent-child relation as a hotlink on the grid, not only a field. Follows George's yes on e: manifest first.
- **Richer progress events.** Scope names and in-flight counts for the live view (`req-tap-cares-collector-job-logs`, and a tap_viz read source for progress, Q69c).
- **Declared failure policy.** The alternative (i) to Q68d: an `on_child_failure` on each start call, if real workflows need one.
- **Parallel children.** Start several children and wait for all or any.

## Traceability

The traceability fragment `specs/traceability/tap-cares-workflow.md` is regenerated with `manage.py guards --sync-accounting --sync-evidence` after this spec is settled.
