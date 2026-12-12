# tap-cares Workflow Specification

**Status: DRAFT for design review. No implementation code until George approves this spec.**

Each `Decision` point below is marked, and is open until George rules on it through atc2 (Q68a to Q68g, plus the three new points N1 to N3 that the design read surfaced). A decision point states the recommended choice and the alternative. Where the spec says "Proposed", the requirement is not built.

## Philosophy

A workflow is a CARES component that runs other CARES components in an order it decides. It is an action in every way that matters to the run machinery: it has a run record, a run configuration, a schedule, a deadline, an overlap rule, a self-test and secrets, and it is written against the same declaration contract (`tap_cares/actions/base.py`). The difference is that its work is to start runs, not to read or write the grid directly.

The design keeps three things true:

1. **A workflow declares every choice.** Which components it may start, what configuration each child gets, and what each child's failure means are all written in its class body or at the call site. Nothing is inferred from absence (`Explicit over silent defaults`).
2. **Every run knows its parent.** The run tree can be read back from the grid with an ordinary search, without any second record.
3. **Nothing is more powerful than its declaration.** A workflow starts only what it declares, under an actor that holds only the run capabilities the declaration needs, and a requester cannot use a workflow to gain a capability they lack.

## Goals

| | | |
| :---: | --- | --- |
| 1. | Reuse the action machinery | The run record, configuration, schedule, deadline, overlap, self-test and secrets are the action machinery unchanged |
| 2. | A readable run tree | Every child run names its parent on the grid; a workflow's whole run is one query |
| 3. | Finite by construction | A start that would repeat a component already on the ancestry is refused; no numeric limit is needed to stop runaway nesting |
| 4. | Honest endings | A parent records what each child did, including failed, cancelled and missed deadline, and never reports `complete` over an unfinished child |
| 5. | Declared reach | A workflow can start only the components it declares, and no requester can use it to exceed their own run capabilities |
| 6. | Shipped views | A workflow can ship the view that shows its runs, in progress and finished, through the viz extension point |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-cares-workflow-kind | [A Fifth Kind](#a-fifth-kind) | Proposed | Workflow is a CARES component kind beside collector, emitter, action and receiver |
| req-tap-cares-workflow-declaration | [Declared Choices](#declared-choices) | Proposed | A workflow declares its version, deadline, configuration, secrets, self-test, overlap and reach in its class body |
| req-tap-cares-workflow-start | [Starting A Child Run](#starting-a-child-run) | Proposed | `ctx.start_run` starts one child run with an explicit configuration and an explicit `on_child_failure` |
| req-tap-cares-workflow-parent | [Parent Link](#parent-link) | Proposed | Each child run records its parent as a plain indexed field; the run tree is a search |
| req-tap-cares-workflow-cycle | [Refused Re-Entry](#refused-re-entry) | Proposed | A start that would repeat a `(kind, key)` already on the ancestry is refused before any run is created |
| req-tap-cares-workflow-reach | [Declared Reach](#declared-reach) | Proposed | A start of a component not in the workflow's declared reach is refused |
| req-tap-cares-workflow-authority | [No Escalation](#no-escalation) | Proposed | The workflow's actor and the requester each need the run capability for the child's kind; the effective authority is the lesser of the two |
| req-tap-cares-workflow-wait | [Waiting For Children](#waiting-for-children) | Proposed | A parent waits for each child it starts and records each child's ending before it closes |
| req-tap-cares-workflow-child-failure | [Child Failure Policy](#child-failure-policy) | Proposed | Each start names what a child's failure, cancel or missed deadline means for the parent |
| req-tap-cares-workflow-cancel-fanout | [Cancel Reaches Children](#cancel-reaches-children) | Proposed | A cancel of a parent sends a cooperative cancel request to each running child; terminate never reaches a child |
| req-tap-cares-workflow-status | [Status Of A Parent](#status-of-a-parent) | Proposed | A parent's conclusion follows its own code and the policy of each child, and never reads `complete` over an unfinished child |
| req-tap-cares-workflow-view | [Shipped View](#shipped-view) | Proposed | A workflow may ship a run view: a projection, a layout and an elevation bound to its run kind |
| req-tap-cares-workflow-view-live | [Live Run Tree](#live-run-tree) | Proposed | The run view reads run nodes through search and refreshes on input change; live counts are a separate capability |

## A Fifth Kind

RID: `req-tap-cares-workflow-kind`

A workflow is a `WorkflowBase` subclass registered with `register_workflow` at app `ready()`, the way an action registers with `register_action`. Its job row is a new run model (`WorkflowJob`) that carries `RunMixin`, so it has the same status, conclusion, `closed_by`, report and deadline fields as the other three.

**Reused as-is:** `RunMixin`, the run lifecycle and conditional close, the sealed report, the mop-up, the run configuration (`RunConfiguration`, selection and delivery), `Schedule` and `ScheduleFire`, the deadline, the overlap rules, self-test phase, secret envelopes, and the declaration checks in `actions/base.py`. The declaration checks are shared by moving them into a function both kinds call, not by making a workflow an action.

**New:** the workflow registry, the `WorkflowJob` model, the child-start call on the context, the parent link on each run model, and the run view binding.

Sites that branch on kind are listed and tested one by one. This spec does not add a shared registry of kinds (`no-component-kind-table`): `kinds_holding` in `tap_cares/registry.py` gains a fifth branch, `run_record.py` gains a branch for `WorkflowJob`, and each is covered by its own test.

**Decision Q68a (kind shape).** Recommended: a separate `WorkflowBase` and registry sharing the declaration checks. Alternative: an `ActionBase` subclass with a `WORKFLOW = True` flag. The flag would put workflow branches inside the action job machinery, which is the path the no-component-kind-table rule warns against.

## Declared Choices

RID: `req-tap-cares-workflow-declaration`

A workflow declares, in its class body, everything an action declares (`ACTION_VERSION`, `DEADLINE`, configuration, secrets, self-test, overlap) and one more:

- `STARTS`: the reach. A set of `(kind, key)` pairs the workflow may start, for example `{("collector", "vendor_x"), ("action", "reconcile")}`. The set is the whole reach. A kind or key not in it is refused at start (see `req-tap-cares-workflow-reach`).

Registration refuses a class that is missing `STARTS`. An empty set is allowed and declares a workflow that starts nothing; it must say so. The self-test checks that every declared pair is registered and that its configuration is valid, so a broken reach fails before a run starts.

## Starting A Child Run

RID: `req-tap-cares-workflow-start`

The workflow's context offers one call:

    child = ctx.start_run(
        kind="collector",            # collector | emitter | action | workflow
        key="vendor_x",              # a key in STARTS
        configuration=cfg_id,        # named explicitly; never inherited from the parent
        on_child_failure="fail_parent",   # required; see Child Failure Policy
    )

`configuration` is a `RunConfiguration` the workflow names. A child never inherits its parent's configuration, and a missing `configuration` is a refused call, not a default (`Explicit over silent defaults`). `on_child_failure` has no default. The call returns a child handle whose outcome the workflow reads after the wait (see `req-tap-cares-workflow-wait`).

The call runs the same checks the scheduler runs for a configured run: the configuration is live and of the right kind, the envelope resolves, and the component's run capability is held (`req-tap-cares-workflow-authority`). It then creates the child run row with its parent link and enqueues it.

## Parent Link

RID: `req-tap-cares-workflow-parent`

Each run model gains `parent_run_id`, a nullable plain UUID, indexed, with no foreign key, the same convention as `run_id` on run-minted nodes: the child may outlive a row it names, and a parent is never deleted under a running child. A top-level run has it null.

The run tree is then a search: runs whose `parent_run_id` is a given run id, recursively. The run view reads the tree this way, so no second record of "who started whom" exists.

## Refused Re-Entry

RID: `req-tap-cares-workflow-cycle`

A start is refused when the target `(kind, key)` already appears on the ancestry of the starting run: the starting run, its parent, its parent's parent, and so on to the top. The check walks `parent_run_id` from the starting run and compares each run's `(kind, key)`. It runs before any row is created, so a refused start leaves nothing behind.

This is a correctness rule. Because every start that would repeat a `(kind, key)` on its ancestry is refused, every ancestry chain holds each pair at most once, so its length is at most the number of installed components. No depth limit is needed, and none is proposed.

**Decision Q68c (what identifies a cycle).** Recommended: the component `(kind, key)`, not the run configuration. The reason is that a configuration changes from one run to the next. If the identity were the configuration, workflow W with configuration c1 could start W with c2, which starts W with c3, and so on: each step has a new configuration, so no cycle would be seen, and the chain would be unbounded. Keyed on `(kind, key)`, the second start of W is refused at once, whatever its configuration.

The cost is stated plainly: a workflow may not start itself, even for legitimate data-parallel fan-out with different configurations. If George wants that, the identity must become `(kind, key, configuration)`, and the finite-length argument above no longer holds. A separate limit would then be needed, which the spec would have to justify on its own terms with the failure it prevents.

## Declared Reach

RID: `req-tap-cares-workflow-reach`

A start of a `(kind, key)` not in the workflow's `STARTS` is refused before any row exists. A reach check does not consult the run configuration, so a configuration cannot widen what a workflow may start.

## No Escalation

RID: `req-tap-cares-workflow-authority`

This answers what "all the permissions to run all the other CARES components" means in code. Two checks apply to every child start:

1. **The workflow's actor** holds the run capability for the child's kind (`cares.run_collectors`, `cares.run_emitters`, `cares.run_actions`, and the workflow capability for a nested workflow). The actor is a named service actor, granted only the capabilities the workflow's declared reach needs, and it is checked at start and at self-test.
2. **The requester** who started the parent holds the run capability for the child's kind too. A human who cannot run an emitter cannot start a workflow that emits, even if the workflow's actor could.

The child then runs as its own component, under its own declared secret kinds. The workflow never reads another component's envelope with its own actor, so a workflow cannot read a credential it did not declare.

**Decision N1 (requester check, not in the handoff).** The design read adds the second check. Without it, anyone who can start a workflow inherits the workflow actor's reach. Recommended: both checks, and the effective authority is the lesser of the two. Alternative: the workflow actor alone, which is simpler and makes a workflow a privilege grant to anyone allowed to start it.

**Decision Q68e (who may start what).** Recommended: the per-component reach in `STARTS` is the grant, declared in code and reviewed with the workflow. Alternative: any workflow may start any component its actor can run. The recommended choice is the only one under which escalation is impossible by construction.

## Waiting For Children

RID: `req-tap-cares-workflow-wait`

`ctx.start_run` waits: the parent does not continue past the call until the child has closed, and then the workflow reads the child's conclusion. A workflow that wants a child to run alongside another starts both and waits on each, so parallel children are a later addition, not a v1 feature.

**Decision Q68b (waiting).** Recommended: wait only in v1. Alternative: fire-and-forget, which needs a rule for when the parent closes while a child is still running. That rule is open and the spec does not invent one.

**Decision N2 (worker pool).** The default queue runs three worker threads (`spec-tap-cares-task-backend.md`). A parent that waits holds its thread. If three parents are waiting and each child is queued on the same default queue, none can run: the pool deadlocks. The recommended fix is that workflow runs use their own queue, so a waiting parent holds a workflow thread and never a collector thread, and children run on the default queue as they do now. This adds one worker configuration and no limit. The pool sizes are George's call.

## Child Failure Policy

RID: `req-tap-cares-workflow-child-failure`

`on_child_failure` names what the parent does when the child ends other than `complete`:

- `fail_parent`: the parent stops at once and closes `failed`, with the child named.
- `continue`: the parent records the child's ending and goes on; the parent's conclusion is decided by its own code and by the report it seals.
- `cancel_parent`: the parent stops at once and closes `cancelled`, as for a requested cancel.

A child that ends `cancelled`, `failed`, or `abandoned` (a missed deadline, found by mop-up) is treated as a child failure. Every policy records the child's id, status and `failure_kind` on the parent's report, so the view shows it.

**Decision Q68d (child failure).** Recommended: the explicit per-start choice with no default, as above. Alternative: a workflow-wide setting, which would be a default and so is refused by the explicit-over-silent-defaults rule.

## Cancel Reaches Children

RID: `req-tap-cares-workflow-cancel-fanout`

A cancel of a parent writes a cooperative cancel request on the parent, and the parent's code, at its next checkpoint, writes a cancel request on each running child it started. A child honours it at its own checkpoints (`spec-tap-cares-run-cancel.md`, `req-tap-cares-cancel-request`). The parent does not close `cancelled` until each child has closed or been recorded as unconfirmed; it never closes over a child still running.

Terminate is one run per process, and a child is never terminated by its parent. A terminated parent's children keep running, each under its own cancel and deadline, and the view shows them as still running until they close. A terminate of a parent is therefore a request to the operator to look at the children, not a stop for them.

The cancel spec is still `Proposed` (`req-tap-cares-cancel-*`), and no cancel code exists in `tap_cares`. The workflow cancel fan-out depends on it.

**Decision Q68g (cancel dependency).** Recommended: the cancel implementation (`spec-tap-cares-run-cancel.md`) lands on the 0.8 path ahead of any workflow code, because fan-out cannot be built on a request that does not exist.

## Status Of A Parent

RID: `req-tap-cares-workflow-status`

A workflow's conclusion is decided by its own code, and every child is accounted for in its report: each child is a declared scope with its status. A workflow whose code returns normally while a child is unfinished, unconfirmed or failed, under a policy that does not stop the parent, closes `complete` only if the workflow's own code says so and every child's ending is `complete`. Otherwise its conclusion is `failed` with reason `child_not_complete`. A parent never reads `complete` over an unfinished child.

## Shipped View

RID: `req-tap-cares-workflow-view`

The extension point is general, not workflow-bespoke. A workflow plugin ships, in its GRIFT bundle, a Projection, an Elevation and a Layout bound to a run kind. A run view binding names the run kind it shows, here `WorkflowJob`, and the projection that displays it. Any component kind can bind a view the same way, so collectors and emitters can ship views later without a second mechanism.

The layout module lives in the plugin under `static/<plugin>/js/projections/`, and it configures the tap_viz runtime (`create-layout`). Its placement is data-driven: a run's stage is its depth in the parent-link tree, and its order is its `started_at`. The layout reads typed fields on `node.data("fields")` and never a label.

A projection reads run nodes through a search, so a page mounts the view on a graph panel and binds one panel input, `run_id`, to the run being viewed (`req-viz-panel-inputs`).

The view's ending is shown from the sealed report of each run: status, `closed_by`, `failure_kind`, the declared scopes with their status, and the counts the report holds. A failed child names its failure. Nothing in the view is inferred from a label.

## Live Run Tree

RID: `req-tap-cares-workflow-view-live`

Run status is a row on the grid: `status`, `started_at`, `finished_at` and `closed_by` live on the job model, which is a grid node, and the view reads them through search. The view refreshes when its inputs change, as `req-viz-panel-inputs-3` requires. A run that has not closed shows as `running`, and its sealed report is absent until it closes.

**Decision N3 (live counts are not on the grid).** The live progress written by `run_progress.py` is advisory and lives in the cache, keyed by run id. A search cannot read it, so the view cannot show scope completions or counts for a run still in flight through the grid. This corrects my earlier reply to atc2, which said v1 would ride on progress: it would not, as things stand.

Options:

- **(a) v1 shows status only, live, from the grid.** The tree, statuses, timing and the sealed report at close. No in-flight counts. Needs nothing new in tap_viz beyond the panel input and the refresh.
- **(b) v1 also shows in-flight counts,** which needs a new read source in tap_viz that serves the cached progress for a run id. That is a new viz capability with its own spec requirement, and it reads a store the spec calls advisory.

Recommended: (a) for 0.8, with (b) as a separate tap_viz requirement. A tree whose statuses are correct and current is useful; in-flight counts are a convenience.

**Decision Q68f (live data).** Recommended: (a). Alternative: (b) is the tap_viz capability above, which George should weigh against the 0.8 date. The job-logs requirement (`req-tap-cares-collector-job-logs`) is not needed for either option.

## Non-Requirements

- No depth limit and no fan-out limit. Refused re-entry (`req-tap-cares-workflow-cycle`) is the rule that makes the length finite. Any limit added later is a new limit and needs George's approval with its failure stated.
- No timer, grace period or automatic escalation, as in the cancel spec.
- No parallel children in v1 (see `req-tap-cares-workflow-wait`).
- No write capability for the run tree in this spec. Starting a workflow from an agent is a write and belongs to the AI affordance wishlist (see below).

## AI Affordances

Candidates, recorded on tap#1870 rather than built here (`docs/misc/doc-ai-wishlist.md` on origin/main, tap#1890 merged):

- **W1 (run status):** the run tree of a workflow, with each child's status and conclusion, is the read this spec makes possible. It fits phase 1 as a read over the run nodes and their `parent_run_id`, under `grid.read`.
- **W2 (kill a running job):** a cancel of a workflow run fans out as specified above. It is a write and needs the write phase, and the cancel design built first.
- **W5 (start runs with a configuration):** starting a workflow is W5 for workflows. It is a write, runs as the delegated human, and needs the write phase. A workflow's own reach limits what it can start, so the agent gets no more than the workflow declares.
- The `ctx.start_run` call is not an agent tool. It exists only inside a workflow.

## Open Items For The Review

- **Q68a** Kind shape: separate `WorkflowBase` and registry (recommended) or an action flag.
- **Q68b** Waiting: wait only in v1 (recommended) or fire-and-forget.
- **Q68c** Cycle identity: `(kind, key)` (recommended) or `(kind, key, configuration)`. Only the first gives a finite chain without a limit.
- **Q68d** Child failure: explicit per start, no default (recommended).
- **Q68e** Reach: per-component grant in `STARTS` (recommended) or any component the actor can run.
- **Q68f** Live data: status only from the grid (recommended) or a new tap_viz read source for progress.
- **Q68g** Cancel dependency: cancel implementation before workflow code (recommended).
- **N1** Requester check in addition to the workflow actor's check (recommended).
- **N2** A separate workflow queue so a waiting parent never holds a collector thread (recommended).
- **N3** Live counts are not on the grid: option (a), status only, for 0.8 (recommended), with (b) as a separate tap_viz requirement.

## Traceability

The traceability fragment `specs/traceability/tap-cares-workflow.md` is generated by `manage.py guards --sync-accounting` (not hand-edited). It is produced after this spec is approved, because the requirement set is still being decided.
