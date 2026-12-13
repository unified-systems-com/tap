# tap-cares Run Cancellation Specification

## Philosophy

A run that has started can only end three ways today: its code finishes, its code fails, or something outside closes its record because the worker died or the deadline passed. Nobody can ask a run to stop. A collection that is hammering a vendor, an emission started by mistake, an action looping on a model call: each runs until it ends by itself or until someone restarts the worker and takes every other run down with it.

This spec gives every run, of a collector, an emitter or an action, one way to be stopped, in two tiers, and a third, blunter tool for an operator who cannot wait for either.

**Cancel** is a request. It is written on the run's record, and the run's own code honours it the next time it reaches a checkpoint. Nothing is torn: the code stops between steps, its report is sealed from what it recorded, and its clean-up can run. A cancel cannot reach code that is blocked in a network read or spinning in a loop that never touches its context, and this spec does not pretend it can. Until the run honours the request, its record says the cancel was requested and not yet confirmed.

**Terminate** is force. CPython cannot stop a thread, and injecting an exception into one can corrupt a process that goes on serving other runs. So a run can be terminated only where it is the only run in its worker process, or where every other run in that process is an inline nested workflow run of it (`req-tap-cares-workflow-nested-wait`), and terminating it means killing that process. It promises that the run stops. It does not promise clean-up, and it does not undo what the run already did elsewhere.

The spec adds a fifth run status, `cancelled`, so that a cancelled or terminated run is never confused with "it broke" (`failed`) or "its worker died" (`abandoned`). The stop tier is the exception by design: it ends a run by ending its worker, so the run closes `abandoned`, and `failure_kind = stopped` with the operator's name says why. Everything else is the run convention's (`spec-tap-cares-run.md`): the conditional close, the sealed report, the mop-up, the clean-up outbox.

## Goals

|    |              |                                                                 |
| :---: | ---       | ---                                                             |
| 1. | One Mechanism | Cancelling works the same way for a collection, an emission and an action, through one service and one record |
| 2. | Honest       | A request and its outcome are separate facts; a cancel that has not been honoured is shown as unconfirmed, never as done |
| 3. | Nothing Torn | A cancel stops code only at a checkpoint; terminate uses force only where it ends exactly one run, or a run together with its inline nested workflow runs (`req-tap-cares-workflow-nested-wait`); stop names every run it ends and needs an explicit force to end more than one |
| 4. | Attributed   | Every request records who asked, when and why |
| 5. | A Distinct Ending | A cancelled or terminated run ends `cancelled`, apart from `failed` and `abandoned`; a run ended by the stop tier ends `abandoned` with `failure_kind = stopped` |
| 6. | No New Numbers | No grace period, timer or automatic escalation; a person decides to terminate |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-cares-cancel-vocabulary | [The Verbs](#the-verbs) | Proposed | Cancel is the cooperative request and terminate the forced end; stop names only the blunt tier; halt, abort and kill are not used as names |
| req-tap-cares-cancel-status | [The `cancelled` Status](#the-cancelled-status) | Proposed | A fifth terminal run status; `closed_by` says how the run was closed; conclusion `failed` with reason `cancelled` |
| req-tap-cares-cancel-request | [The Cancel Request](#the-cancel-request) | Proposed | `cancel_run` writes the request on the run under its row lock: when, who, why; idempotent; refused on a terminal run |
| req-tap-cares-cancel-queued | [Cancelling Before The Start](#cancelling-before-the-start) | Proposed | A run whose task has not started is closed `cancelled` at once; the start claim refuses a run with a request on it |
| req-tap-cares-cancel-checkpoints | [Checkpoints](#checkpoints) | Proposed | Every context call that mutates, and `ctx.check_cancel()`, raises `RunCancelled` once a request is on the run; core catches it and closes the run |
| req-tap-cares-cancel-threads | [A Component's Own Threads](#a-components-own-threads) | Proposed | `ctx.cancel_event`, an in-memory event core sets when it observes a request; the one context member a component's thread may read |
| req-tap-cares-cancel-parallel-import | [Cancel During A Parallel Import](#cancel-during-a-parallel-import) | Proposed | Core observes the request inside `ctx.submit_grift_batches`, ends in-flight workers by the collector spec's rules, folds every outcome, then raises |
| req-tap-cares-cancel-outcome | [The Ending Follows What The Code Did](#the-ending-follows-what-the-code-did) | Proposed | Acknowledged request ends `cancelled`; a run that finished without seeing it ends as it finished; a swallowed cancel cannot end `complete` |
| req-tap-cares-cancel-unconfirmed | [Requested, Not Confirmed](#requested-not-confirmed) | Proposed | Until a checkpoint acknowledges the request the run stays `running`, keeps its slot and is shown as unconfirmed; the deadline still applies |
| req-tap-cares-cancel-effects | [What A Cancelled Run Leaves](#what-a-cancelled-run-leaves) | Proposed | Committed batches stay; no reconcile; never a previous run; the schedule is not paused; the clean-up hook is dispatched after a recorded effect |
| req-tap-cares-cancel-cleanup-timing | [Clean-Up Waits For The Code To Stop](#clean-up-waits-for-the-code-to-stop) | Proposed | The clean-up hook is not dispatched while the run's task is still claimed by a live process, so it cannot finish before an effect the run had already announced lands |
| req-tap-cares-cancel-shutdown | [Worker Shutdown Is A Cancel](#worker-shutdown-is-a-cancel) | Proposed | A stopping worker makes each of its runs see a cancel at its next checkpoint, with the reason recorded as a shutdown |
| req-tap-cares-cancel-blocking | [Blocked Calls](#blocked-calls) | Proposed | The wall-clock ceiling helper gives up when a cancel is requested; this bounds the wait, not the remote effect |
| req-tap-cares-cancel-terminate | [Terminate](#terminate) | Proposed | Forced end by killing the run's worker process, allowed only where that process holds exactly that run; compare-and-kill; no clean-up promised |
| req-tap-cares-cancel-stop | [Stop: The Blunt Tier](#stop-the-blunt-tier) | Implemented | `manage.py stop_run` kills the shared queue worker holding a run through a handle bound to it, then closes each run it held `abandoned` with the operator and reason; any other claim on the worker needs `--force` |
| req-tap-cares-cancel-capabilities | [Capabilities](#capabilities) | Proposed | `cares.cancel_runs` for all three kinds; `cares.terminate_runs` for the forced tier |
| req-tap-cares-cancel-surfaces | [Operator Surfaces](#operator-surfaces) | Proposed | `manage.py cancel_run`; the run list and run detail show the request, its requester and whether it is confirmed |
| req-tap-cares-cancel-amendments | [Amendments To Other Specs](#amendments-to-other-specs) | Proposed | The run convention gains a fifth state and the request fields; the cooperative stop signal leaves its backlog |
| req-tap-cares-cancel-backlog | [Deferred Cancellation Work](#deferred-cancellation-work) | Backlog | Sizing of one-run-per-process workers, timed escalation, cancelling a database query from outside, cancelling from a schedule or a chain |

## The Verbs
----
RID: `req-tap-cares-cancel-vocabulary`

Status: `Proposed`

| Verb | Meaning | Ends the run as |
| --- | --- | --- |
| **cancel** | Ask the run to stop. Its own code stops at the next checkpoint | `cancelled`, `closed_by = run` (or `cancel` when it had not started) |
| **terminate** | End the run by ending its process | `cancelled`, `closed_by = terminate` |
| **stop** | End the worker process that holds the run, and every run in it, now | `abandoned`, `closed_by = mop_up`, `failure_kind = stopped` |

Cancel is always tried first. Terminate is for a run that did not honour a cancel. The words halt, abort, revoke, interrupt and kill are not used for any of these acts in TAP's interfaces, specs or records; "kill" names only the operating-system signal. "Stop" names only the blunt tier (owner ruling 2026-12-06, Q64a, which named the command `stop_run`), never cancel or terminate.

The failure kind `cancelled`, which core gives today to a run ended by an interpreter interrupt (`req-tap-cares-run-helper`), is renamed `interrupted`, so that the word `cancelled` means one thing.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-cancel-vocabulary-1 | One Name Per Act | Proposed | The service functions, management commands, capabilities and status values for cancel and terminate use `cancel` and `terminate` and no other verb; the stop tier's use `stop` and no other. | |
| req-tap-cares-cancel-vocabulary-2 | Interrupt Renamed | Proposed | A run whose code raised a `BaseException` that is neither an `Exception` nor `RunCancelled` closes `failed` with `failure_kind = interrupted`; no run records `failure_kind = cancelled`. | |

## The `cancelled` Status
----
RID: `req-tap-cares-cancel-status`

Status: `Proposed`

`status` takes five values: `running`, `complete`, `failed`, `abandoned`, `cancelled`. `cancelled` is terminal and sticky like the others, and is written only by the conditional close from `running` (`req-tap-cares-run-lifecycle`).

`closed_by` gains two values and says how a cancelled run was closed:

| `closed_by` | When |
| --- | --- |
| `run` | The run's own task honoured a cancel at a checkpoint and closed itself |
| `cancel` | The cancel service closed a run whose task had not started |
| `terminate` | The run's process was terminated |

A cancelled run's `conclusion` is `failed` with `conclusion_reason = cancelled`, so the three conclusions and everything that waits on `conclusion = complete` are unchanged. Every scope the run declared and had not finished is marked `failed` with reason `run_cancelled`. The report is sealed from the live context when the run closed itself, so it keeps the run's diagnostics and counts; a run closed by `cancel` or `terminate` gets a core-written report, as an abandoned run does.

There is no `cancelling` status. A run with a request on it that has not yet closed is `running`; the request fields say the rest.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-cancel-status-1 | Five States | Proposed | `status` accepts exactly the five values; a `cancelled` run cannot be closed again, and reads back `cancelled` after a later `complete` close is attempted. | Amends `req-tap-cares-run-lifecycle-2`. |
| req-tap-cares-cancel-status-2 | Conclusion Is Failed, Reason Cancelled | Proposed | A cancelled run has `conclusion = failed`, `conclusion_reason = cancelled`, and every unfinished declared scope `failed` / `run_cancelled`; `latest_complete_runs` never returns it. | |
| req-tap-cares-cancel-status-3 | Report Kept When The Run Closed Itself | Proposed | A run cancelled at a checkpoint seals a report holding the diagnostics and counts it recorded before the checkpoint. | |

## The Cancel Request
----
RID: `req-tap-cares-cancel-request`

Status: `Proposed`

```python
def cancel_run(run, *, caller_context, note: str = "") -> CancelResult: ...
```

`cancel_run` takes any run job (`CollectionJob`, `EmissionJob`, `ActionJob`). It authorizes the caller, then, under the run's row lock:

- if the run is terminal, it changes nothing and says so;
- if the run already carries a request, it changes nothing and returns the first request: the first requester and time are kept;
- otherwise it writes the request.

The request is five fields on `RunMixin`:

| Field | Meaning |
| --- | --- |
| `cancel_requested_at` | When the request was written |
| `cancel_requested_by` | The id of the authenticated user who asked; a user is not a grid entity, so this is the user's own id, a plain integer |
| `cancel_reason` | An open list. Core uses `operator` and `worker_shutdown` |
| `cancel_note` | Free text from the requester, redacted before it is stored |
| `cancel_acknowledged_at` | When a checkpoint first saw the request; empty until then |

Terminate adds four more, written only by `terminate_run` (`req-tap-cares-cancel-terminate`): `terminate_requested_at`, `terminate_requested_by`, `terminate_target` and `terminate_outcome`. The start claim adds the two that say which execution ran the code: the worker process that claimed the start, and when that execution finished (`req-tap-cares-cancel-cleanup-timing`).


The request is a write on a batch of its own, labelled, under the requester's actor, so the history shows who cancelled what.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-cancel-request-1 | Written Once, Attributed | Proposed | A cancel of a running run writes the four request fields with the caller as requester; a second cancel by another caller leaves them unchanged and returns the first. | |
| req-tap-cares-cancel-request-2 | Terminal Run Unchanged | Proposed | A cancel of a `complete`, `failed`, `abandoned` or `cancelled` run writes nothing and reports the run's status. | |
| req-tap-cares-cancel-request-3 | All Three Kinds | Proposed | The same call cancels a `CollectionJob`, an `EmissionJob` and an `ActionJob`. | |

## Cancelling Before The Start
----
RID: `req-tap-cares-cancel-queued`

Status: `Proposed`

A run whose task has not claimed its start (`task_started_at` empty) has run no component code. `cancel_run` closes it `cancelled` in the same transaction that writes the request, with `closed_by = cancel`.

The start claim is the other half. Before any component code, the task locks its job and decides in this order:

1. the job is terminal: exit;
2. `task_started_at` is already set: exit and change nothing. Another execution owns this run, and only that execution or the mop-up may close it. A task the queue delivers a second time never closes a run that has started, whether or not a cancel has been requested since;
3. the job carries a cancel request: close it `cancelled` with `closed_by = cancel` and exit;
4. otherwise claim the start.

So a cancel that lands between the queue handing the task over and the claim is honoured, and a task the queue releases and hands to a second worker (`req-tap-cares-cancel-shutdown`) neither restarts a cancelled run nor closes a live one.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-cancel-queued-1 | Closed At Once | Proposed | Cancelling a run whose task has not started leaves it `cancelled` with `closed_by = cancel`, and its task, when delivered, exits without constructing the component. | |
| req-tap-cares-cancel-queued-2 | Claim Refuses A Requested Run That Has Not Started | Proposed | A task whose job is `running`, has an empty `task_started_at` and carries a cancel request closes it `cancelled` at the claim and runs no component code. | |
| req-tap-cares-cancel-queued-3 | Redelivery Never Closes A Started Run | Proposed | A task delivered for a job that is `running` with `task_started_at` already set exits without writing, with or without a cancel request on the job; the run stays `running` and keeps its slot until its own execution or the mop-up closes it. | |

## Checkpoints
----
RID: `req-tap-cares-cancel-checkpoints`

Status: `Proposed`

A checkpoint is a place where a run's code asks whether it should go on. There are two kinds.

- **Every context call that mutates.** Submitting a batch, recording a send, storing a file, announcing an effect. Each already locks the run's row and refuses a run that is no longer `running` (`req-tap-cares-run-helper`, `req-tap-cares-v0-emitter`, `req-tap-cares-action-context`). Each now also reads the request under that lock.
- **`ctx.check_cancel()`.** A call with no other effect, for loops that go a long time between mutations: once per page fetched, per item evaluated, per model turn. It costs one read of the run's row.

When a checkpoint finds a request, it marks the run's context acknowledged, sets `ctx.cancel_event` (`req-tap-cares-cancel-threads`), writes `cancel_acknowledged_at` if it is empty and raises `RunCancelled`. Core's task body catches it and closes the run.

**The acknowledgement does not depend on that write surviving.** A checkpoint can run inside a transaction the component opened, and `RunCancelled` rolls that transaction back, the acknowledgement's write with it. So the fact is held in core's own context object first, which no rollback touches. The close reads it from there, decides the ending from it (`req-tap-cares-cancel-outcome`), and writes `cancel_acknowledged_at` in the close's own write if the earlier one was lost.

**One family of exceptions.** `RunEnded` derives from `BaseException`, so a component's `except Exception` does not swallow it. It has two subclasses: `RunCancelled`, raised at a checkpoint that finds a cancel request, and `RunNotRunning`, raised by a context call on a run that was closed from outside (a passed deadline, a dead owner). A component that needs to release something on the way out catches `RunEnded` once and re-raises it.

**After the acknowledgement.** Every later context call raises `RunCancelled` again and changes nothing. A component that needs to clean up what it left elsewhere does that work in its clean-up hook (`req-tap-cares-cancel-effects`), not through the context of a run that is closing.

**The authoring rule.** A component calls `ctx.check_cancel()` at least once per unit of its outermost loop, and gives every blocking call a timeout. The time a cancel takes to be honoured is the longest stretch the component goes between checkpoints.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-cancel-checkpoints-1 | Mutating Calls Check | Proposed | With a request on the run, a batch submission, a send record, a file store and an effect announcement each raise `RunCancelled` and change nothing. | |
| req-tap-cares-cancel-checkpoints-2 | Explicit Check | Proposed | `ctx.check_cancel()` returns with no request on the run and raises `RunCancelled` with one; it writes nothing but the acknowledgement. | |
| req-tap-cares-cancel-checkpoints-3 | Not Swallowed By `except Exception` | Proposed | A component that wraps its loop in `except Exception` still ends `cancelled` when a checkpoint raises. | |
| req-tap-cares-cancel-checkpoints-4 | Acknowledged Once | Proposed | `cancel_acknowledged_at` is written by the first checkpoint that sees the request and not changed by later ones. | |
| req-tap-cares-cancel-checkpoints-5 | Acknowledgement Survives A Rollback | Proposed | A checkpoint that raises inside a transaction the component opened, whose rollback discards the acknowledgement's write, still leaves the run closed `cancelled` with `cancel_acknowledged_at` set, including when the component swallows `RunCancelled` and returns. | |

## A Component's Own Threads
----
RID: `req-tap-cares-cancel-threads`

Status: `Proposed`

A component that fetches on threads of its own must not call the grid, the ORM or the run context from them (`req-tap-cares-collector-parallel`). Those threads still need to learn that the run was cancelled, or they go on fetching for a run that has stopped.

`ctx.cancel_event` is a `threading.Event`. Core sets it the moment any checkpoint observes a cancel request, and when the worker begins to stop. Reading it touches no database and no context state, so it is the one member of the run context a component's own thread may use, and only to read.

The event is set by a checkpoint, and a checkpoint runs on the run's thread. A run thread that is only waiting for its fetch threads makes no context call, so nothing would set the event. The authoring rule is therefore that a run thread waiting on its own threads waits in a loop that calls `ctx.check_cancel()` each time round.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-cancel-threads-1 | Set At The First Observation | Proposed | `ctx.cancel_event` is unset on a run with no request, and set once a checkpoint has observed one, before that checkpoint raises. | |
| req-tap-cares-cancel-threads-2 | Readable From A Component Thread | Proposed | A thread the component started reads `ctx.cancel_event` without tripping the harness check that refuses context access from such a thread; every other context member stays refused there. | The collector spec names this exception beside its thread rules. |

## Cancel During A Parallel Import
----
RID: `req-tap-cares-cancel-parallel-import`

Status: `Proposed`

`ctx.submit_grift_batches` (`req-tap-cares-collector-parallel`) imports documents on worker processes while the run's thread waits inside the call. The component cannot reach a checkpoint from there, so core observes the request for it.

- **When core looks.** Each time a document completes and each time it would take the next one, core reads the run's row. This adds no interval. Its cost is latency: with every worker inside a long import, a request is noticed when the first of them finishes. The deadline needs no polling either, because it is a time core already knows: the wait on the workers is a timed wait that ends at the deadline.
- **What core does.** It stops taking documents, ends the in-flight workers and their database sessions and resolves each document exactly as the collector spec's rules for an early stop say, folds every outcome into the report in input order, and then raises `RunCancelled`. A deadline does the same and raises `RunNotRunning`. Both carry the outcomes, and the call's own record of why it stopped says `cancelled` or `deadline_exceeded`.
- **A result already received is kept.** A document whose result had reached the parent before the request was observed keeps it. A cancel never turns a `committed` document into `committed_unreported`.
- **A cancel or a deadline wins over a draining rejection.** If either arrives while a rejection under `on_rejection="abort"` is draining, the caller receives `RunCancelled` for a cancel and `RunNotRunning` for a deadline, not the rejection error. In both cases the rejection stays in the per-document outcomes and as a `GRIFT_BATCH_REJECTED` diagnostic.
- **How long "not confirmed" can last.** Ending a worker's database session means waiting for the database to roll its batch back, and that wait has no timeout of its own. A run cancelled during a large import therefore stays "cancel requested, not confirmed" until the rollback finishes.

A cancel never leaves part of a batch: each document is one transaction, and `RunCancelled` raised inside a batch's transaction rolls it back whole.

This is the one place a cancel ends work in flight. It is sound for the reason terminate is: the work being ended is alone in its own process.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-cancel-parallel-import-1 | Observed On Completion | Proposed | A cancel requested while documents are in flight is observed by core when the next document completes; core takes no further document from the iterable. | No poll interval (owner ruling 2026-12-04). A faster path (an interval, or a database notification) is Backlog, Issue# 1631 - tap. |
| req-tap-cares-cancel-parallel-import-2 | Outcomes Folded, Then Raised | Proposed | After a cancel during the call, every document core took has an outcome in the report in input order, and the caller receives `RunCancelled` carrying those outcomes; a document whose result had already been received keeps that result. | |
| req-tap-cares-cancel-parallel-import-3 | Cancel Or Deadline Wins Over A Draining Rejection | Proposed | With a rejection draining under `on_rejection="abort"`, a cancel makes the call raise `RunCancelled` and a passed deadline makes it raise `RunNotRunning`; in both cases the rejected document's outcome and its `GRIFT_BATCH_REJECTED` diagnostic are still recorded. | |
| req-tap-cares-cancel-parallel-import-4 | Deadline Carries Outcomes Too | Proposed | A deadline that passes during the call raises `RunNotRunning` carrying the outcomes of the documents core took. | |

## The Ending Follows What The Code Did
----
RID: `req-tap-cares-cancel-outcome`

Status: `Proposed`

The close is the conditional write of the run convention, and the request never overrides what happened:

| What the code did | Ending |
| --- | --- |
| A checkpoint raised `RunCancelled` and it reached core | `cancelled`, `closed_by = run` |
| The code returned normally and no checkpoint had acknowledged the request | As it finished, usually `complete`. The request stays on the record with no acknowledgement: it arrived too late |
| The code raised an ordinary failure and no checkpoint had acknowledged the request | `failed`, with the request on the record |
| A checkpoint acknowledged the request, the component swallowed `RunCancelled`, and the code then returned or raised something else | `cancelled`. An acknowledged run never closes `complete` |

The last row is what makes the acknowledgement mean something: once a run has been told to stop, nothing it does afterwards counts as finishing.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-cancel-outcome-1 | Late Request, Normal Ending | Proposed | A run that returns normally with an unacknowledged request closes `complete`, keeps the request fields, and has no `cancel_acknowledged_at`. | |
| req-tap-cares-cancel-outcome-2 | Acknowledged Never Completes | Proposed | A component that catches `RunCancelled` and returns normally closes `cancelled`. | |
| req-tap-cares-cancel-outcome-3 | Failure Before Acknowledgement Stays Failed | Proposed | A run that raises an ordinary exception with an unacknowledged request closes `failed`. | |

## Requested, Not Confirmed
----
RID: `req-tap-cares-cancel-unconfirmed`

Status: `Proposed`

Between the request and the close, the run is `running` with a request on it. Core claims nothing more than that:

- It keeps its overlap slot, by the one occupancy predicate (`req-tap-cares-runconfig-concurrency`): the code may still be running.
- Every surface that shows the run shows "cancel requested, not confirmed" with the requester and the time, and "acknowledged" once a checkpoint has seen it.
- Nothing escalates on a timer. There is no grace period after which core terminates the run (`req-tap-cares-cancel-backlog`).
- The deadline still applies. A run that never reaches a checkpoint is closed `abandoned` / `deadline_exceeded` by the mop-up when its deadline passes, as today, and keeps its request fields. Its record then says both things truly: someone asked, and the run never answered.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-cancel-unconfirmed-1 | Still Occupies | Proposed | A run with an unacknowledged request blocks a second start of a configuration that forbids overlap. | |
| req-tap-cares-cancel-unconfirmed-2 | No Timed Escalation | Proposed | No code path closes or terminates a run because a cancel request has been outstanding for some time. | |
| req-tap-cares-cancel-unconfirmed-3 | Deadline Still Closes It | Proposed | A run with an unacknowledged request that passes its deadline is closed `abandoned` / `deadline_exceeded` and keeps its request fields. | |

## What A Cancelled Run Leaves
----
RID: `req-tap-cares-cancel-effects`

Status: `Proposed`

- **Its writes stay.** Every batch the run committed before the checkpoint is visible, as for any partial run (`req-tap-cares-run-partial`). Core reverts nothing.
- **No reconcile.** A cancelled run's conclusion is not `complete`, so it retires nothing (`req-tap-cares-run-report`).
- **Not a previous run.** A cancelled run is no run's previous run and moves no watermark (`req-tap-cares-runconfig-series`).
- **The schedule is untouched.** Cancelling a run does not disable its schedule, and the next due slot fires. Pausing a schedule is its own act (`cares.toggle_schedules`).
- **No retry.** Core does not start a cancelled run again.
- **Clean-up.** A cancelled run that recorded an effect and whose class overrides `on_abort` gets the clean-up hook, through the same pending-row outbox and under the same refusals as after an abandonment (`req-tap-cares-run-abort-cleanup`). This widens that hook's trigger from "closed from outside" to "closed from outside, or cancelled". The hook already has to be safe when the run's code may still be alive.
- **Requests in flight.** A request the component had already sent when the checkpoint raised may still complete on the far side. An emitter's late-evidence rule applies to an outcome that arrives afterwards (`req-tap-cares-v0-emitter`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-cancel-effects-1 | Committed Batches Stay | Proposed | A node written by a batch the run committed before it was cancelled remains readable. | |
| req-tap-cares-cancel-effects-2 | No Reconcile, No Series | Proposed | A cancelled collection retires nothing and is not returned as a previous run; a cancelled action is not returned by `ctx.previous_run()`. | |
| req-tap-cares-cancel-effects-3 | Schedule Fires Again | Proposed | After a scheduled run is cancelled, its schedule stays enabled and its next due slot starts a run. | |
| req-tap-cares-cancel-effects-4 | Clean-Up After A Cancel | Proposed | A cancelled run with a recorded effect whose class overrides `on_abort` gets one clean-up task; one with no recorded effect gets none. | Amends `req-tap-cares-run-abort-cleanup-2`. |

## Clean-Up Waits For The Code To Stop
----
RID: `req-tap-cares-cancel-cleanup-timing`

Status: `Proposed`

A run closed from outside, or cancelled, may still have code running: a thread that has not reached a checkpoint, or a mutation it announced before the close and is allowed to finish (`req-tap-cares-action-context`). If the clean-up hook ran at once it could find nothing to clean, succeed, and never run again, and the announced effect would land afterwards.

So a pending clean-up is dispatched only on evidence that the execution which ran the code has ended. At the start claim the task records on the job which worker process is executing it, and on its way out it records that it finished. A clean-up is dispatched when the job shows that execution finished, or when the recorded process is no longer alive by the queue's own liveness evidence (it has deregistered, or its heartbeat is older than the queue's alive threshold).

**A released queue claim is not that evidence.** A worker that is stopping releases its claims while its threads may still be running (`req-tap-cares-cancel-shutdown`), so "no live process claims the task" can be true while the code is still finishing a write. The rule reads the execution recorded on the job, not the queue's claim.

**What the liveness evidence cannot prove.** A process that has deregistered, or whose exit the queue's supervisor recorded, is gone. A heartbeat older than the alive threshold is weaker: it is the queue's judgement that the process is dead, and the judgement the mop-up already acts on when it abandons a run. A process that is alive but could not heartbeat for that long would be judged dead while its code could still finish an announced write, and the clean-up could then run first. This is a named limitation. Core adds no stronger proof, because the only one available is waiting without bound for a process that may never report. The hook's own contract covers the rest: it is idempotent and safe when the run's code is still alive (`req-tap-cares-run-abort-cleanup`).

It reads at the same two moments the dispatch already uses and adds no timer or threshold. A run whose thread never stops keeps its clean-up `pending` until its worker process ends, and the run detail says why.

This amends `req-tap-cares-run-abort-cleanup` for all three component kinds. The hook must still be idempotent.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-cancel-cleanup-timing-1 | Not While The Execution Is Live | Proposed | With a run abandoned or cancelled after an announced effect, and the process recorded at its start claim still alive without having recorded its finish, the tick dispatches no clean-up and the row stays `pending`; once the execution records its finish or that process is gone, the next tick dispatches it. | Owner ruling 2026-12-04. "Gone" on heartbeat evidence alone is the named limitation above. |
| req-tap-cares-cancel-cleanup-timing-2 | Late Effect Is Seen | Proposed | A file write announced before the abandonment and completed after it exists when the clean-up hook runs. | |
| req-tap-cares-cancel-cleanup-timing-3 | A Released Claim Is Not Enough | Proposed | With a deadline-abandoned run whose worker is stopping and has released its queue claim while the run's thread is still writing, no clean-up is dispatched until that process has exited. | |

## Worker Shutdown Is A Cancel
----
RID: `req-tap-cares-cancel-shutdown`

Status: `Proposed`

When a worker process is told to stop, its task threads are not signalled, and the queue releases their jobs for another worker to pick up (`req-tap-cares-run-graceful-close`). A run is left `running` until the mop-up finds its worker dead.

With checkpoints, a stopping worker can tell its runs. The worker process sets a process-local flag when it begins to stop. Every checkpoint reads that flag, with no database read. On finding it set, it writes a cancel request for its own run with `cancel_reason = worker_shutdown` and core's program actor as requester, but only if the run carries no request already: an operator's earlier request is kept exactly as it was written (`req-tap-cares-cancel-request`), and the checkpoint acknowledges that one. Either way it then raises `RunCancelled` as for any request. A request written this way is held in core's context as well, with its time and reason, for the same cause the acknowledgement is (`req-tap-cares-cancel-checkpoints`): if the checkpoint ran inside a transaction the component opened and that transaction rolls back, the close writes the request and its acknowledgement together. The run closes itself `cancelled` on the way out, and the released task finds a terminal job at its claim (`req-tap-cares-cancel-queued`).

A run that does not reach a checkpoint before the process exits is closed by the mop-up as today. Core adds no shutdown grace period.

This delivers the cooperative stop signal the run convention listed as deferred work.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-cancel-shutdown-1 | Stopping Worker Cancels Its Runs | Proposed | After a worker begins to stop, the next checkpoint of each run in it raises `RunCancelled` and the run closes `cancelled`: with `cancel_reason = worker_shutdown` when it carried no request, and with its existing request unchanged, requester and reason included, when it did. | Depends on reading the queue worker's stop state from a task thread; to be confirmed against the queue library at build. |
| req-tap-cares-cancel-shutdown-2 | Released Task Does Not Rerun | Proposed | A task the queue releases during shutdown and delivers to another worker exits at the claim when its job is terminal or requested. | |
| req-tap-cares-cancel-shutdown-3 | No Grace Period | Proposed | No TAP setting makes a stopping worker wait for its runs. | `req-tap-cares-run-graceful-close-2` stands. |
| req-tap-cares-cancel-shutdown-4 | Shutdown Request Survives A Rollback | Proposed | A shutdown request written at a checkpoint inside a transaction the component opened, and discarded by that transaction's rollback, is on the closed run with `cancel_reason = worker_shutdown`, its requester and its acknowledgement. | |

## Blocked Calls
----
RID: `req-tap-cares-cancel-blocking`

Status: `Proposed`

A cancel cannot reach a thread inside a blocking call. What core can do is stop the caller waiting. `run_with_ceiling` (`req-tap-cares-collector-call-ceiling`) accepts the run's context and, while it waits for the wrapped call, also watches for a cancel; when one arrives it disowns the attempt and raises `RunCancelled`, as it raises `CeilingExceeded` at the ceiling.

Everything that helper's contract says still holds: the disowned attempt keeps running on its own thread until its call returns, and a request already sent may complete on the far side. Giving up the wait bounds how long the run goes on, not what the remote system already did.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-cancel-blocking-1 | Ceiling Helper Honours A Cancel | Proposed | A call wrapped in `run_with_ceiling` with the run's context raises `RunCancelled` soon after a cancel is requested, without waiting for the ceiling or for the wrapped call to return. | How often it looks is set at build from a measurement, with the owner's approval. |

## Terminate
----
RID: `req-tap-cares-cancel-terminate`

Status: `Proposed`

Terminate ends a run by ending the worker process that executes it.

**Only where the process exists for exactly that run.** A run can be terminated when its worker process executes that one run and then exits, taking no other task in its lifetime. The one exception is an inline nested workflow run (`req-tap-cares-workflow-nested-wait`): a parent's terminate also ends its inline children, because they share its process and cannot be ended apart from it. Any other run sharing the process still refuses the terminate. A process that merely runs one task at a time is not enough: between the check and the signal it could finish this run and start another, and the signal would end the wrong one. In a worker with a thread pool, killing the process fails every other run in it, so `terminate_run` refuses there and names the other runs. Ending such a worker, with that collateral, is the stop tier's job (`req-tap-cares-cancel-stop`), not terminate's.

**One request.** `terminate_run` on a run that already carries a terminate request whose outcome is `pending` or `signalled` changes nothing and returns that request, as `cancel_run` does for a repeated cancel. Only a request that ended `signal_failed` or `not_signalled` may be followed by a new one.

**Two transactions, and the signal inside the second.**

1. *Record the intent.* Under the run's row lock, `terminate_run` checks that the run is still `running`, that a cancel was requested first, that the process recorded at the start claim still claims this run's task, and that the process is one that exits after this run. It writes the terminate request: `terminate_requested_at`, `terminate_requested_by` (the terminating principal, who need not be the one who cancelled), `terminate_target` (the identity of that process as the queue's supervisor holds it: a handle the operating system binds to that one process, never its process number, which the operating system reuses) and `terminate_outcome = pending`. It commits. The intent is now durable whatever happens to the caller.
2. *Signal and record the outcome.* It takes the run's row lock again, repeats the checks, and while holding the lock signals the process through that handle, so the signal cannot reach a process that later took the same number; the signal is one the process cannot handle, because a graceful stop would release the task to be run again. It writes `terminate_outcome`: `signalled` when the operating system accepted the signal, `signal_failed` with the error when it did not, or `not_signalled` when the repeated checks no longer held. It commits. The signal is sent from the host that runs the worker.

The mop-up needs the same row lock to close the run, so it cannot observe the process's death between the signal and the outcome: it waits for the second transaction and then reads a settled outcome.

**What follows.** The database rolls back the run's open transaction. The queue's supervisor marks the task failed and starts a replacement worker. The mop-up, finding the run's process gone, reads the run's row:

| Terminate request on the run | The mop-up closes the run |
| --- | --- |
| target is the dead process, outcome `signalled` | `cancelled`, `closed_by = terminate`, core-written report |
| target is the dead process, outcome `pending` (the caller died during the second transaction, so whether the signal was sent is unknown) | `abandoned`, with a core diagnostic `TERMINATE_OUTCOME_UNRECORDED` and the request left on the record |
| outcome `signal_failed` or `not_signalled`, or a target that is another process, or no request | `abandoned`, as today, with any requests left on the record |

An inline nested workflow run (`req-tap-cares-workflow-nested-wait`) of a terminated run shares its process, so the mop-up closes each such run with its parent's outcome, as `cancelled` with `closed_by = terminate` when the parent's terminate was signalled, and as `abandoned` otherwise. The same rules as the parent apply to each of them.

Core claims a termination only where it knows the signal was delivered to the process that died; it does not claim to know the signal was the cause. A terminate request whose process is still alive leaves the run `running` and is shown as "terminate requested, not confirmed". If the run recorded an effect, its clean-up hook is dispatched through the outbox as after an abandonment.

**What terminate does not do.** It runs none of the run's own clean-up, it does not stop work the run started elsewhere (a vendor job, a model call, a child process), and it does not revert committed batches.

**Not built until it is sized.** Running one run per process costs memory for each concurrent run. Which runs get such workers, and how many, is decided from a measurement with the owner's approval (`req-tap-cares-cancel-backlog`). Until then no worker qualifies, `terminate_run` refuses every run, and the criteria below stay `Proposed`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-cancel-terminate-1 | Refused In A Shared Worker | Proposed | `terminate_run` on a run whose worker process holds other runs is refused, naming them, and signals nothing. Inline nested workflow runs of the run are not other runs: they end with it. | Amended by `req-tap-cares-workflow-nested-wait-4`. |
| req-tap-cares-cancel-terminate-2 | Cancel First | Proposed | `terminate_run` on a run with no cancel request is refused. | |
| req-tap-cares-cancel-terminate-3 | Compare And Kill | Proposed | When the recorded process no longer claims the run's task, `terminate_run` signals nothing and reports why; when it does, exactly that process is signalled and no other run ends. A test finishes the run after the terminate request commits and before the signal: the process has exited or is exiting and no other run is affected. | Holds because an eligible process takes no second task. |
| req-tap-cares-cancel-terminate-4 | Closed As Cancelled By Terminate | Proposed | A run whose process is gone and whose terminate request names that process closes `cancelled` with `closed_by = terminate` and its open transaction rolled back; the terminating principal is the one on the terminate request. | |
| req-tap-cares-cancel-terminate-5 | Intent Committed, Then Signal Under The Lock | Proposed | `terminate_run` commits the request with `terminate_outcome = pending` in one transaction, then signals and writes the outcome in a second that holds the run's row lock; a mop-up pass started after the signal and before the outcome is written waits on the lock and then closes the run from the settled outcome. | |
| req-tap-cares-cancel-terminate-6 | Only A Delivered Signal Is A Termination | Proposed | With outcome `signal_failed` or `not_signalled` the run stays `running`, and if its process later dies it is closed `abandoned`; with outcome still `pending` when the process is found dead it is closed `abandoned` with `TERMINATE_OUTCOME_UNRECORDED`; a run whose process dies with a cancel request and no terminate request is closed `abandoned`. | |
| req-tap-cares-cancel-terminate-7 | Identity Survives Number Reuse | Proposed | The signal is sent through a handle bound to the recorded process, not by process number: when the recorded worker has exited and another process has taken its number, that other process is not signalled and the outcome is `not_signalled`. | Comparing a number and start time and then signalling by number would leave a gap; the handle closes it. |
| req-tap-cares-cancel-terminate-8 | Repeat Request Changes Nothing | Proposed | `terminate_run` on a run that already carries a terminate request with outcome `pending` or `signalled` writes nothing, signals nothing and returns the first request; a recorded `signalled` is never replaced. | |

## Stop: The Blunt Tier
----
RID: `req-tap-cares-cancel-stop`

Status: `Implemented`

Stop ends a run now, by ending the steady-queue worker process that holds its task, whatever else that process holds. It is the tier an operator reaches for when a run must end and cooperative cancel is not built or not honoured, and terminate's one-run-per-process worker does not exist. It formalises what was already the last resort, restarting the worker by hand, and adds what that lacked: the lookup, the named collateral, and a record of who did it and why (owner rulings 2026-12-06, Q64a-c, Issue# 1833 - tap). Terminate's rules are unchanged by it.

**What it does.** `stop_run(run_id, reason=..., force=...)`, gated on `cares.stop_runs` and reached through `manage.py stop_run`:

1. Finds the run, a collection, emission or action job, and through its `task_result_id` the steady-queue claim on its task and the `Process` holding it.
2. Refuses, writing and signalling nothing, when the run is not `running`; when its task has no claim (not started, or already ended); when the claiming process records another host or none; or when no reason is given.
3. Lists every other claim the same process holds: a running collection, emission or action job by its job, and any other queue task by its id and task class. If there is one, it refuses unless `force` is given, and names them either way.
4. Opens a handle bound to the process (a pidfd), then checks the process runs `steady_queue` and is the child of the supervisor steady-queue recorded for that worker. A process id of 0 or 1, the command's own process, a process with no recorded supervisor, one already gone, one that is not a steady-queue process, or one whose parent is not that supervisor is refused, signalling nothing. The handle means the signal reaches the process that was checked or fails; it can never reach a process that took the number later.
5. Reads again. The run must still be `running` and its task still claimed by that worker, or the stop is refused. This is also what proves the opened process is the recorded worker: steady-queue's supervisor fails a dead worker's claims before it starts a replacement, so a number reused by the replacement holds no claim on the run's task. A claim taken since the first read is named, and without `force` the stop is refused.
6. Writes a log line naming the operator, the process, every run and the reason, then sends `SIGKILL` through the handle. A signal that finds the process gone is refused and writes nothing.
7. Only then closes each run the process held through the mop-up's conditional close (`run_lifecycle.abandon`), `abandoned` with `failure_kind = stopped` and a failure text naming the operator and the reason. A run that closed itself in the meantime is left as it closed, and the result names only the runs this call closed. Other queue tasks the process held are named as ended; steady-queue records their claims failed.

**What follows.** steady-queue's supervisor sees its worker exit, fails the claimed executions it held (it does not release them, so no task runs twice; read in steady-queue 0.3.0, `Supervisor.handle_claimed_jobs_by`) and starts a replacement. The database rolls back each run's open transaction. The abort clean-up outbox follows the mop-up's rule for each closed run. Only the checked worker process is signalled; the scheduler's worker and the web server are other processes. Windows remain and are stated, not closed, because nothing in steady-queue lets a caller freeze a worker's claims: a run the worker claims between step 5 and the signal ends with it and is closed by the mop-up from steady-queue's failed claim, without the operator's name; the target may itself finish in that interval, and the worker is still killed; a mop-up pass that runs between the signal and step 7 may close a run first, from the failed claim and without the operator's name; and if the command itself dies between the signal and step 7, the mop-up closes the runs the same way. In each case the log line from step 6 keeps who and why. The identity checks rest on steady-queue failing a worker's claims before it replaces that worker under the same supervisor (read in 0.3.0); claims left by a supervisor that itself crashed stay until steady-queue's maintenance prunes the dead process, and a stop in that interval is refused by the parent check unless the new supervisor took the old one's process number.

**What stop does not do.** It promises nothing about work a run started elsewhere, it does not revert committed batches, and it signals within its own process namespace, so it runs only inside the container that runs the queue (`scripts/dc exec web …`). It takes the recorded host name as proof that the worker shares its process namespace, which holds while each queue container has its own host name, as Docker and Kubernetes give by default; a deployment that gives two containers one host name must not run it. A run whose code has already closed is never reopened.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-cancel-stop-1 | A Command With A Reason | Implemented | `manage.py stop_run <job> --reason <text> --as <username>` stops the run and prints the process it ended; a stop with no reason is refused and signals nothing. | |
| req-tap-cares-cancel-stop-2 | Refused When There Is Nothing To Kill Here | Implemented | A run that is not `running`, a run whose task has no claim, a run claimed by a process recording another host or none, and a run whose task is no longer claimed by that worker at the last check are each refused, with nothing written and the process not signalled. | |
| req-tap-cares-cancel-stop-3 | Collateral Named, Then Forced | Implemented | Without `force`, when the claiming process holds any other claim (a running job, or another queue task named by its class), at the first read or at the second just before the signal, the stop is refused naming each, nothing is written and the process is not signalled; the command's refusal names them too. With `force` those claims end with the target (`-4`). | |
| req-tap-cares-cancel-stop-4 | Killed, Then Closed | Implemented | With `force` (or no other runs), the process is killed and then every run it held is closed `abandoned` with `failure_kind = stopped`; a test observes the real process exit by `SIGKILL`; a signal that finds the process gone writes nothing. | |
| req-tap-cares-cancel-stop-5 | Who And Why On The Run | Implemented | A stopped run's failure text names the operator and the reason, and a run stopped as collateral names the run that was the target; the result reports as stopped only the runs this call closed. | |
| req-tap-cares-cancel-stop-6 | Gated Apart | Implemented | An actor without `cares.stop_runs` is refused before anything is read or signalled. No program actor holds it. | |
| req-tap-cares-cancel-stop-7 | Only The Checked Worker | Implemented | The signal goes through a handle bound to the process; a process id of 0 or 1, a process that is not a steady-queue process, a process whose parent is not the supervisor steady-queue recorded for that worker, and a process that no longer holds the run's claim after the handle is opened are refused with nothing written or signalled. | |

## Capabilities
----
RID: `req-tap-cares-cancel-capabilities`

Status: `Proposed`

| Capability | Gates |
| --- | --- |
| `cares.cancel_runs` (new) | Cancelling a run of any collector, emitter or action |
| `cares.terminate_runs` (new) | Terminating a run |
| `cares.stop_runs` (new, built) | Stopping a run by ending its worker process (`req-tap-cares-cancel-stop`) |

All three are grid-wide. They are separate from the run capabilities on purpose: someone who may end work need not be able to start it, as `cares.toggle_schedules` is separate from `cares.manage_schedules`. No program actor holds any of them; the shutdown path writes its request as core, with no capability check, because no caller asked.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-cancel-capabilities-1 | Cancel Is Gated | Proposed | An actor without `cares.cancel_runs` is refused before any write; one with it can cancel a run of any of the three kinds without holding a run capability. | |
| req-tap-cares-cancel-capabilities-2 | Terminate Is Gated Apart | Proposed | An actor holding `cares.cancel_runs` and not `cares.terminate_runs` cannot terminate. | |

## Operator Surfaces
----
RID: `req-tap-cares-cancel-surfaces`

Status: `Proposed`

- `manage.py cancel_run <job entity id> --as <username> [--note <text>]` cancels a run as the named operator and prints the outcome: closed at once, requested, already requested by whom, or already terminal.
- `manage.py stop_run <job entity id> --reason <text> --as <username> [--force]` stops a run by ending its worker process (`req-tap-cares-cancel-stop`).
- The run list and run detail show the `cancelled` status, and for a run with a request: the requester, the time, the reason, the note, and whether it is acknowledged.
- A Cancel control on the run detail page follows in the same surface.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-cancel-surfaces-1 | Command Cancels | Proposed | `manage.py cancel_run` with a running job and an operator holding `cares.cancel_runs` writes the request and prints its outcome; without the capability it is refused. | |
| req-tap-cares-cancel-surfaces-2 | Request Is Visible | Proposed | The run detail of a run with an unacknowledged request shows it as requested and not confirmed, with the requester and time. | |

## Amendments To Other Specs
----
RID: `req-tap-cares-cancel-amendments`

Status: `Proposed`

| Spec | Amendment |
| --- | --- |
| `spec-tap-cares-run.md` | A pointer to the fifth state as new `-lifecycle-5`, with the built four-state criterion left as it is until the cancel build; the two new `closed_by` values named; a pointer on `failure_kind` to its coming rename (`cancelled` to `interrupted`); the clean-up hook also follows a cancel and waits for the run's execution to end; "a cooperative stop signal" leaves the deferred list. The request fields join the mixin's table with the build |
| `spec-tap-cares-action.md` | `ctx.check_cancel()` and `ctx.cancel_event` join the context; the start claim also refuses a run with a cancel request; `ctx.previous_run()` is evaluated as of the revision the run pinned at its start, never from the configuration's live history |
| `spec-tap-cares-scheduler.md` | The overlap count treats a `cancelled` run as terminal and a run with a request on it as live |
| `spec-tap-cares-run-configuration.md` | A correction unrelated to cancelling, carried here because it was found while this change was open: `req-tap-cares-runconfig-action` said a plugin bundle may seed a configuration of a configurable action. `req-tap-cares-runconfig-seed-guard-2` already refuses that for every configurable component, so the sentence was wrong when it merged. It now says only a boot profile may, and `-action-4` says the guard refuses it. No behaviour changes |

The collector spec already says core ends import workers when "the run is cancelled" (`req-tap-cares-collector-parallel`); this spec is what defines that. Its thread rules gain the `ctx.cancel_event` exception in a change of their own. The emitter's `record_send` and the collector's context calls become checkpoints under `req-tap-cares-cancel-checkpoints` here; their own sections, and the run list in `spec-tap-cares-administrivia.md`, are amended with the build, when the behaviour exists.

Every reader of run status moves in the same build change, as when `CollectionJob` adopted the convention (`req-tap-cares-run-collection-job`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-cancel-amendments-1 | Amended Together | Proposed | The pull request that lands this spec carries each amendment in the table, and no criterion already built in another spec is restated before the cancel build lands. | |

## Deferred Cancellation Work
----
RID: `req-tap-cares-cancel-backlog`

Status: `Backlog`

- **Sizing one-run-per-process workers**, so that terminate can be built: which runs, how many processes, measured memory per process.
- **Timed escalation** from cancel to terminate. It needs a grace period, which is a number to choose from measurement with the owner's approval.
- **Cancelling a database query from outside**, for a run blocked in a long statement.
- **Cancelling from a schedule or a chain**, for example a later run that supersedes an earlier one.
- **A component-declared maximum time between checkpoints**, checked in tests.
- **Noticing a cancel sooner during a parallel import**, by a poll interval (a number for the owner to approve) or a database notification on the parent's connection (Issue# 1631 - tap).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-cancel-backlog-1 | Deferred Work Named | Backlog | Each item above is tracked here and is not partly specified elsewhere in this spec. | |

## Prior Art

- **Temporal, Argo Workflows, PostgreSQL.** Each has two verbs with the advice to prefer the first: cancel and terminate, stop and terminate, `pg_cancel_backend` and `pg_terminate_backend`. The forced one never promises clean-up.
- **.NET cancellation tokens, Go contexts, asyncio.** Cancellation is a request the running code observes at points it chooses. .NET removed `Thread.Abort` and Java deprecated `Thread.stop` because stopping a thread from outside corrupts state.
- **Sidekiq, GoodJob, Solid Queue.** Thread-pool job systems offer no forced stop of one job; Sidekiq's stated reason is that an injected exception corrupts pooled connections.
- **RQ, Celery prefork, Kubernetes.** A forced stop exists where the unit of work is a process. Celery warns that terminating a pool process may hit a different task than intended, which is why terminate here compares before it kills.
- **Prefect and Dagster.** The requested state and the terminal state are separate and durable, and Prefect says plainly that a run can be marked cancelled where cancellation cannot be enforced. This spec keeps the request as fields and shows it as unconfirmed.
- **Oban.** A job that completes before the cancel lands stays completed; the ending follows what happened.
