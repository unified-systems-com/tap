"""Opening and closing runs, from inside and from outside (req-tap-cares-run-helper, -mopup, -abort-cleanup).

`open_run` (exported from `tap_cares.runs`) is the one opener of every run, owner jobs included,
and its handle's `close` is the one conditional close a run's own code writes; both are at the end
of this module. The rest of it is the mop-up and the abort clean-up.

The mop-up is the one sweep for every run type carrying `RunMixin`, `CollectionJob` included: the
job reaper keeps its derive steps but no status write of its own (req-tap-cares-run-collection-job-3).
It runs at the scheduler tick (before any overlap count is read) and when a run of a type opens, for
that type's rows. It adds no number: it reads the reaper's 30-minute flat-age fallback and
steady_queue's own `process_alive_threshold`, through the reaper's derive steps.

For each `running` run, in order (req-tap-cares-run-mopup):

1. its owner job resolves and is terminal: `abandoned`, `failure_kind = abandoned`;
2. it records a `deadline_at` that has passed: `abandoned`, `failure_kind = deadline_exceeded`;
3. its owner job is not terminal but the reaper's derive steps find its task dead: a run that is
   its own owner (a `CollectionJob`, an `EmissionJob` or an `ActionJob`) is closed directly; a
   collection's or an action's run has its owner job closed first, then the run as in 1
   (req-tap-cares-run-collection-job-3: the one sweep; req-tap-cares-action-job-3);
4. its owner job does not resolve at all, or it is a `ReceptionJob` (no task to judge; its worker
   died mid-request): the reaper's flat-age fallback from `started_at` (Q84a for receptions);
5. otherwise it is left alone.

The abandon is the conditional close from `running`, under a row lock, `closed_by = mop_up`, written
as the owning capability's program actor (the collector's, the emitter's or the action's; a kind
that is none of the three is refused) on a batch labelled `Run mop-up`. In the same transaction,
a run whose class overrides `on_abort` and that recorded an effect gets `cleanup_status = pending`:
the outbox row. `dispatch_cleanups` turns pending rows into `run_abort_cleanup` tasks and recovers
lost dispatches; the task claims under the row lock before it calls the hook, so exactly one task
ever calls it.

After the sweep of `ActionJob`, the mop-up also seals every action lifecycle batch a closed job left
open with no execution to seal it (`tap_cares.action_run.seal_closed_action_batches`).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal, cast

from django.apps import apps
from django.db import transaction
from django.tasks import task

from tap_cares import run_progress
from tap_cares.queue_boundary import QueueBoundary, at_queue_boundary
from tap_cares.run_report import abandoned_report
from tap_cares.runs import (
    FAILURE_ABANDONED,
    FAILURE_DEADLINE_EXCEEDED,
    CleanupStatus,
    ClosedBy,
    RunMixin,
    RunStatus,
    is_run_type,
)

logger = logging.getLogger(__name__)

CODE_CHANGED = "code_changed"
BINDING_CHANGED = "binding_changed"


def run_types() -> list[type[RunMixin]]:
    """Every installed concrete model carrying `RunMixin`, so a type is swept after a restart.

    Enumerated from the app registry, so a type no run of has opened in this process is swept all
    the same (req-tap-cares-run-helper-4). A type `open_run` registered is included while it is
    still installed; one removed from the app registry since (a test's own model) is not.
    """
    installed = [m for m in apps.get_models() if is_run_type(m)]
    for model in sorted(_REGISTERED, key=_label):
        if model not in installed and _installed(model):
            installed.append(model)
    return installed


def _installed(model: type[Any]) -> bool:
    return apps.all_models.get(model._meta.app_label, {}).get(model._meta.model_name) is model


def owner_job_types() -> list[type[RunMixin]]:
    """The run types that may own runs: those that own themselves (`RunMixin.SELF_OWNING`)."""
    return [m for m in run_types() if m.SELF_OWNING]


def owner_job(owner_job_id: Any) -> Any:
    """The owner job `owner_job_id` names, of whichever self-owning type, or None."""
    for model in owner_job_types():
        row = cast("Any", model).objects.filter(entity_id=owner_job_id).first()
        if row is not None:
            return row
    return None


def _label(model: type[Any]) -> str:
    return f"{model._meta.app_label}.{model._meta.model_name}"


def _model(label: str) -> type[Any]:
    app_label, model_name = label.split(".", 1)
    return apps.get_model(app_label, model_name)


# ---------------------------------------------------------------------------
# The owner and its capability class
# ---------------------------------------------------------------------------


def _owner(run: Any) -> Any:
    """The run's owner job (itself, for an owner job), or None."""
    if run.owner_job_id is None:
        return None
    if type(run).SELF_OWNING and run.owner_job_id == run.entity_id:
        return run
    return owner_job(run.owner_job_id)


def _owner_terminal(owner: Any) -> bool:
    return bool(owner.status != RunStatus.RUNNING.value)


def _capability_of(run: Any) -> tuple[str, str, type[Any] | None]:
    """(kind, registry key, class) of the collector, emitter or action whose job owns `run`.

    `("", "", None)` only when no owner job resolves. An owner job of any other type is refused:
    nothing here guesses a kind.
    """
    from tap_cares.models import (
        Action,
        ActionJob,
        CollectionJob,
        Collector,
        EmissionJob,
        Emitter,
        ReceptionJob,
        Workflow,
        WorkflowJob,
    )
    from tap_cares.registry import action_registry, collector_registry, emitter_registry
    from tap_grid.models import Edge

    owner = _owner(run)
    if isinstance(owner, ReceptionJob):
        # A reception is an API route's opt-in run: it has a label and no component class (ruling l1).
        return "receiver", owner.api_label, None
    if isinstance(owner, EmissionJob):
        source = cast("Any", Edge.objects.filter(to_entity_id=owner.entity_id, edge_type="HAS_EMISSION_JOB").first())
        row = cast("Any", Emitter.all_objects.filter(entity_id=source.from_entity_id).first() if source else None)
        key = row.emitter_registry if row else ""
        return "emitter", key, emitter_registry.get_optional(key) if key else None
    if isinstance(owner, CollectionJob):
        source = cast("Any", Edge.objects.filter(to_entity_id=owner.entity_id, edge_type="HAS_COLLECTION_JOB").first())
        row = cast("Any", Collector.all_objects.filter(entity_id=source.from_entity_id).first() if source else None)
        key = row.collector_registry if row else ""
        return "collector", key, collector_registry.get_optional(key) if key else None
    if isinstance(owner, ActionJob):
        source = cast("Any", Edge.objects.filter(to_entity_id=owner.entity_id, edge_type="HAS_ACTION_JOB").first())
        row = cast("Any", Action.all_objects.filter(entity_id=source.from_entity_id).first() if source else None)
        key = row.action_registry if row else ""
        return "action", key, action_registry.get_optional(key) if key else None
    if isinstance(owner, WorkflowJob):
        # A workflow run has no edge to its workflow yet (HAS_WORKFLOW_JOB is deferred, Q127): its
        # configuration's CONFIGURES edge names the Workflow node.
        from tap_cares.workflows.registry import workflow_registry

        source = cast(
            "Any",
            Edge.objects.filter(from_entity_id=owner.run_configuration_id, edge_type="CONFIGURES").first()
            if owner.run_configuration_id
            else None,
        )
        row = cast("Any", Workflow.all_objects.filter(entity_id=source.to_entity_id).first() if source else None)
        key = row.workflow_registry if row else ""
        return "workflow", key, workflow_registry.get_optional(key) if key else None
    if owner is not None:
        raise TypeError(
            f"owner job {owner.entity_id} is a {type(owner).__name__}, which is not a collection, an emission, "
            "an action, a workflow or a reception job; its capability cannot be resolved"
        )
    return "", "", None


def _overrides_on_abort(cls: type[Any] | None) -> bool:
    from tap_cares.actions.base import ActionBase
    from tap_cares.collectors.base import CollectorBase
    from tap_cares.emitters.base import EmitterBase

    # A reception has no class and no on_abort hook, so it is excluded from abort clean-up
    # (req-tap-cares-receiver-record; tap#1662 review).
    if cls is None:
        return False
    from tap_cares.workflows.base import WorkflowBase

    if issubclass(cls, WorkflowBase):
        # A workflow has no on_abort hook and writes nothing of its own to clean up: each step is its own run,
        # abandoned and cleaned up as that kind is (spec-tap-cares-workflow, "Parent Ending").
        return False
    for base in (EmitterBase, CollectorBase):
        if issubclass(cls, base):
            return getattr(cls, "on_abort", None) is not getattr(base, "on_abort", None)
    if issubclass(cls, ActionBase):
        return getattr(cls, "on_abort", None) is not ActionBase.on_abort
    raise TypeError(
        f"{cls.__name__} is not a collector, an emitter, an action or a workflow class; whether it supplies "
        "on_abort cannot be read"
    )


def _actor_for(kind: str) -> Any:
    """The program actor of the capability kind `_capability_of` named.

    `""` is a run whose owner job does not resolve (the mop-up's step 4): it has no owning
    capability, and it is closed by the collector's actor, as it was before an action existed. Any
    other kind is refused.
    """
    from tap_auth.actors import ACTION, COLLECTOR, EMITTER, RECEIVER, WORKFLOW, get_builtin_actor

    if kind == "collector":
        return get_builtin_actor(COLLECTOR)
    if kind == "emitter":
        return get_builtin_actor(EMITTER)
    if kind == "action":
        return get_builtin_actor(ACTION)
    if kind == "receiver":
        return get_builtin_actor(RECEIVER)
    if kind == "workflow":
        return get_builtin_actor(WORKFLOW)
    if kind == "":
        return get_builtin_actor(COLLECTOR)
    raise ValueError(
        f"{kind!r} is not a capability kind (collector, emitter, action, receiver or workflow); it has no program actor"
    )


# ---------------------------------------------------------------------------
# The abandon
# ---------------------------------------------------------------------------


def _as_owner(model: type[Any], capability: str = "grid.write") -> Any:
    """Bind the owning capability's program actor and record its authorization for this bookkeeping.

    The actor is the run type's: a collection, emission or action job's own. A plugin's run type
    (one that is not an owner job) is bound to the collector's actor, as before an action existed;
    each write to one of its rows is then made as its owner's actor (`_capability_of`). An owner job
    type that is none of the three is refused.
    """
    from contextlib import ExitStack

    from tap_auth.actors import acting_as
    from tap_auth.enforcement import authorized
    from tap_cares.models import ActionJob, CollectionJob, EmissionJob, ReceptionJob, WorkflowJob
    from tap_grid.caller_context import CallerContext

    if model is CollectionJob:
        actor = _actor_for("collector")
    elif model is EmissionJob:
        actor = _actor_for("emitter")
    elif model is ActionJob:
        actor = _actor_for("action")
    elif model is ReceptionJob:
        actor = _actor_for("receiver")
    elif model is WorkflowJob:
        actor = _actor_for("workflow")
    elif model.SELF_OWNING:
        raise TypeError(
            f"{_label(model)} is an owner job type that is not a collection, an emission or an action job; no "
            "program actor does its bookkeeping"
        )
    else:
        actor = _actor_for("collector")
    stack = ExitStack()
    stack.enter_context(acting_as(actor))
    stack.enter_context(authorized(CallerContext(user=actor), capability, operation="tap_cares.run.mop_up"))
    return stack


def abandon(model: type[Any], run_id: uuid.UUID | str, failure_kind: str, why: str) -> bool:
    """The conditional close from `running` by the mop-up, setting the clean-up outbox row."""
    from tap_auth.actors import acting_as
    from tap_grid.services import _patch_node_internal

    with _as_owner(model), transaction.atomic():
        run = model.objects.select_for_update().filter(entity_id=run_id).first()
        if run is None or run.status != RunStatus.RUNNING.value:
            return False
        kind, key, cls = _capability_of(run)
        fields: dict[str, Any] = {
            "status": RunStatus.ABANDONED.value,
            "closed_by": ClosedBy.MOP_UP.value,
            "finished_at": datetime.now(UTC).isoformat(),
            "failure_kind": failure_kind,
            "failure": f"Abandoned: {why}",
            # The mop-up writes the report of a run it abandons (req-tap-cares-run-report-5): the
            # run's own report died with its process, so `scopes_declared` is `lost`. The scopes
            # it declared were persisted at declare time (owner ruling 2026-12-01, Q112a), and each
            # is marked failed / run_abandoned.
            "conclusion": "failed",
            "conclusion_reason": failure_kind,
            "report": abandoned_report(
                failure_kind=failure_kind, visible_scopes=getattr(run, "declared_scopes", None) or []
            ),
        }
        if _overrides_on_abort(cls) and run.recorded_effects() and _cleanup_applies(run):
            fields["cleanup_status"] = CleanupStatus.PENDING.value
        with acting_as(
            _actor_for(kind),
            batch_name="Run mop-up",
            batch_description=f"The mop-up closed {_label(model)} {run_id} ({key or 'unknown owner'}): {why}",
        ):
            result = _patch_node_internal(  # TAP-AUTHZ-COV: inside _as_owner, which authorizes grid.write for the owning program actor
                str(run_id), fields
            )
        if not result.success:
            raise RuntimeError(f"mop-up of {run_id} failed: {[(e.code, e.message) for e in result.errors]}")
    run_progress.clear(str(run_id))
    _remove_scratch_on_commit(run_id)
    logger.error("[7d1c] mop-up: %s %s abandoned (%s): %s", _label(model), run_id, failure_kind, why)
    return True


def _remove_scratch_on_commit(run_id: Any) -> None:
    """Remove the run's scratch once its terminal status is committed (req-tap-plugin-datadir-scratch).

    TAP-IMPLEMENTS: req-tap-plugin-datadir-scratch@2921fe9dd444/eebb57da6507 (enforcement) — a run's
        scratch goes with the run, at its own close and at the mop-up's abandon alike.

    After the commit, so a rolled-back close never leaves a running run without its scratch. Never
    raises: scratch is not an effect, and the sweep removes whatever this misses.
    """

    def _remove() -> None:
        try:
            from tap_plugins.datadir import remove_run_scratch

            remove_run_scratch(run_id)
        except Exception as exc:  # noqa: BLE001 — the sweep is the backstop; a close must not fail here
            logger.warning("[5c21] run scratch: removing %s at its close failed: %s", run_id, type(exc).__name__)

    transaction.on_commit(_remove)


class RunTypeUnreadable(RuntimeError):
    """A run type the live-run read could not bind or read. The message names the type and the exception's
    class only, never its text: exception text can quote row values, and this one is logged and printed."""


def live_run_ids() -> set[str]:
    """Every run id whose row is ``running`` now, across every run type, each read as its owner's actor.

    Read exactly as the mop-up reads each type (`_as_owner`), not as one actor for all of them, so a run
    type another actor cannot see is never silently read as "nothing running" and its live scratch swept
    (PR #1857 review, Grok). Any failure raises, and the scratch sweep then removes no scratch (staging is swept as before).
    """
    from tap_auth.capabilities import READ_CAPABILITY

    live: set[str] = set()
    for model in run_types():
        try:
            with _as_owner(model, READ_CAPABILITY):
                running = (
                    cast("Any", model)
                    .objects.filter(status=RunStatus.RUNNING.value)
                    .values_list("entity_id", flat=True)
                )
                live.update(str(i) for i in running)
        except Exception as exc:  # noqa: BLE001 — re-raised naming the type; the text is never carried
            raise RunTypeUnreadable(f"{_label(model)} could not be read ({type(exc).__name__})") from None
    return live


def sweep_run_storage() -> dict[str, list[str]]:
    """The scratch and staging sweep: run at boot and by the scheduler's mop-up each tick. Never raises.

    TAP-IMPLEMENTS: req-tap-plugin-datadir-scratch@2921fe9dd444/68713bd3c247 (enforcement) — the backstop
        for a run whose process died: its scratch goes once its run is no longer running.
    """
    from tap_plugins.datadir import sweep_scratch, sweep_staging
    from tap_plugins.datadir._placement import declared_directories

    swept: dict[str, list[str]] = {"scratch": [], "staging": [], "warnings": []}
    refusals: list[str] = []

    def _live_or_refuse() -> set[str]:
        # The sweep refuses as a whole when any run type cannot be read (fail closed: a type left out of
        # the live set would have its live scratch removed). The refusal is kept on the report, naming the
        # type, so boot prints it and the scheduler's tick logs it; it is never only a log line.
        try:
            return live_run_ids()
        except Exception as exc:  # noqa: BLE001 — the refusal, with the type named, is reported below
            refusals.append(type(exc).__name__ if not isinstance(exc, RunTypeUnreadable) else str(exc))
            raise

    try:
        swept["scratch"] = sweep_scratch(_live_or_refuse)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[5c22] run scratch sweep failed: %s", type(exc).__name__)
    for reason in refusals:
        swept["warnings"].append(f"run scratch sweep refused as a whole, removing no scratch: {reason}")
        logger.warning("[5c24] %s", swept["warnings"][-1])
    try:
        swept["staging"] = sweep_staging(declared_directories())
    except Exception as exc:  # noqa: BLE001
        logger.warning("[5c23] staging sweep failed: %s", type(exc).__name__)
    return swept


def _cleanup_applies(run: Any) -> bool:
    """An emitter's clean-up fires once, for the EmissionJob; never for its own run nodes. An
    action's fires once, for the ActionJob, in the same way (req-tap-cares-run-abort-cleanup)."""
    from tap_cares.models import ActionJob, EmissionJob

    owner = _owner(run)
    if isinstance(owner, ActionJob) and owner is not run and owner.entity_id != run.entity_id:
        return False
    return not (isinstance(owner, EmissionJob) and owner is not run and owner.entity_id != run.entity_id)


def _mop_up_one(model: type[Any], run: Any) -> bool:
    from tap_cares.models import ActionJob, CollectionJob, EmissionJob, ReceptionJob
    from tap_cares.services.reaper import _dead_reason, _timeout_reason

    with _as_owner(model, "grid.read"):
        owner = _owner(run)
    if owner is not None and owner is not run and _owner_terminal(owner):
        return abandon(model, run.entity_id, FAILURE_ABANDONED, f"its owner job {owner.entity_id} is {owner.status}")
    deadline = getattr(run, "deadline_at", None)
    if deadline is not None and datetime.now(UTC) > deadline:
        return abandon(
            model, run.entity_id, FAILURE_DEADLINE_EXCEEDED, f"it passed its deadline {deadline.isoformat()}"
        )
    if owner is None:
        reason = _timeout_reason(run)
        return bool(reason) and abandon(model, run.entity_id, FAILURE_ABANDONED, f"no owner job resolves; {reason}")
    if isinstance(run, ReceptionJob):
        # A reception has no task to judge, and no deadline_at (step 2): a request deadline is not
        # specified (owner ruling 2026-12-05, Q70). It closes when its route's reception block exits;
        # one left running because its web worker died is closed by the reaper's
        # existing flat-age fallback from `started_at`, the same one step 4 applies, and no number
        # of its own (owner ruling 2026-12-05, Q84a).
        reason = _timeout_reason(run)
        return bool(reason) and abandon(model, run.entity_id, FAILURE_ABANDONED, f"its worker is gone; {reason}")
    if owner is run:  # an owner job (a collection, an emission or an action): the derive steps on its own task
        # Not yet started by its task: judged as the reaper judged a READY reservation, never by age
        # (req-tap-cares-runconfig-concurrency-12); a queued run waits its turn.
        reason = _dead_reason(run, ready=run.task_started_at is None)
        return bool(reason) and abandon(model, run.entity_id, FAILURE_ABANDONED, f"its task is dead: {reason}")
    if isinstance(owner, CollectionJob):
        reason = _dead_reason(owner, ready=owner.task_started_at is None)
        if reason and abandon(CollectionJob, owner.entity_id, FAILURE_ABANDONED, f"its task is dead: {reason}"):
            return abandon(
                model, run.entity_id, FAILURE_ABANDONED, f"its owner job {owner.entity_id} was abandoned: {reason}"
            )
        return False
    if isinstance(owner, EmissionJob):
        return False  # its job is closed by the sweep of its own type; this run then by step 1
    if isinstance(owner, ActionJob):
        # The owner is judged as the sweep of its own type judges it (its deadline, then its task),
        # so a plugin run is closed by the mop-up that abandons its ActionJob, whichever type is
        # swept first (req-tap-cares-action-job-3).
        if _mop_up_one(ActionJob, owner):
            return abandon(
                model, run.entity_id, FAILURE_ABANDONED, f"its owner job {owner.entity_id} was abandoned by this mop-up"
            )
        # The owner was not closed by this call. It may still have been closed since it was read
        # above, by its own task or by another sweep that won its row lock: read it again, and a
        # terminal owner closes the run in this pass, as step 1 would in the next.
        with _as_owner(ActionJob, "grid.read"):
            current = cast("Any", ActionJob.objects.filter(entity_id=owner.entity_id).first())
        if current is not None and _owner_terminal(current):
            return abandon(
                model, run.entity_id, FAILURE_ABANDONED, f"its owner job {current.entity_id} is {current.status}"
            )
        return False
    raise TypeError(
        f"owner job {owner.entity_id} is a {type(owner).__name__}, which is not a collection, an emission or an "
        "action job; the run it owns cannot be judged"
    )


def mop_up(only: type[Any] | None = None) -> list[str]:
    """Close every `running` run of `only` (or of every run type) the evidence says is over.

    Core's own housekeeping, run with no batch provenance open (req-grid-service-batch-request-provenance):
    a start that sweeps before admission may be serving a credentialed request, and its writes into the
    stale runs' existing batches are neither that request's nor refused as a foreign join.
    """
    from tap_grid.batch_provenance import reopened

    with reopened({}):
        closed = _mop_up(only)
    if only is None:
        # The full sweep (the scheduler's tick) also removes the scratch and staging left by runs and
        # refreshes that are over (req-tap-plugin-datadir-scratch, -staging): the existing cadence, no new one.
        sweep_run_storage()
    return closed


def _mop_up(only: type[Any] | None = None) -> list[str]:
    """`mop_up`'s sweep, with nothing open.

    Never raises: one bad row is logged and skipped (req-tap-cares-run-mopup-6). Then dispatches
    pending clean-ups for the same types, and after the sweep of `ActionJob` seals the action
    lifecycle batches a closed job left open. A sweep of a plugin's run type that saw a run whose
    `ActionJob` is now closed does both for `ActionJob` too, so the pass that abandons an owner job
    also dispatches its clean-up and seals its batch, whichever type was swept. A type no program
    actor sweeps (an owner job type that is not a collection, an emission or an action job) is
    logged and left as it is.
    """
    from tap_auth.actors import acting_as
    from tap_auth.capabilities import READ_CAPABILITY
    from tap_auth.enforcement import authorized
    from tap_cares.models import ActionJob, CollectionJob, EmissionJob, ReceptionJob, WorkflowJob
    from tap_grid.caller_context import CallerContext

    closed: list[str] = []
    models: list[Any] = [only] if only is not None else list(run_types())
    for model in models:
        if model is CollectionJob:
            actor = _actor_for("collector")
        elif model is EmissionJob:
            actor = _actor_for("emitter")
        elif model is ActionJob:
            actor = _actor_for("action")
        elif model is ReceptionJob:
            actor = _actor_for("receiver")
        elif model is WorkflowJob:
            actor = _actor_for("workflow")
        elif model.SELF_OWNING:
            logger.error(
                "[52c7] mop-up: %s is an owner job type that is not a collection, an emission, an action, a "
                "reception or a workflow job; "
                "no program actor sweeps it and its rows are left as they are",
                _label(model),
            )
            continue
        else:  # a plugin's run type: read as before an action existed; each abandon is its owner's actor's
            actor = _actor_for("collector")
        with acting_as(actor), authorized(CallerContext(user=actor), READ_CAPABILITY, operation="tap_cares.run.mop_up"):
            running = list(model.objects.filter(status=RunStatus.RUNNING.value))
        for run in running:
            try:
                if _mop_up_one(model, run):
                    closed.append(str(run.entity_id))
            except Exception:
                logger.exception(
                    "[4b9e] mop-up check failed for %s %s; leaving it running", _label(model), run.entity_id
                )
        try:
            with _as_owner(model):
                dispatch_cleanups(model)
        except Exception:
            logger.exception("[90f3] clean-up dispatch failed for %s", _label(model))
        if model is ReceptionJob:
            # A reception the mop-up abandoned has no handler left to seal its lifecycle batch
            # (#1741 review, round 3): the sweep seals it, as it does an action's.
            try:
                from tap_cares.receivers.reception import seal_abandoned_reception_batches

                seal_abandoned_reception_batches()
            except Exception as exc:
                logger.error(
                    "[3585] mop-up: sealing abandoned receptions' lifecycle batches failed: %s", type(exc).__name__
                )
        if model is WorkflowJob:
            # A workflow run abandoned while queued, or closed by a worker that died before its seal, has no
            # execution left to seal its lifecycle batch: the sweep seals it, as it does an action's.
            try:
                from tap_cares.workflows.runner import seal_closed_workflow_batches

                seal_closed_workflow_batches()
            except Exception:
                logger.exception("[7e1b] mop-up: sealing closed workflow jobs' lifecycle batches failed")
        if model is ActionJob:
            swept_action_jobs = True
        elif model is CollectionJob or model is EmissionJob or model is ReceptionJob or model is WorkflowJob:
            swept_action_jobs = False
        else:
            # A plugin's run type: a run this sweep read as running may be owned by an ActionJob
            # that is closed now, by this sweep (`_mop_up_one`) or by anyone else. That job's
            # clean-up and lifecycle batch are not left for a later sweep of `ActionJob`.
            swept_action_jobs = False
            try:
                owner_ids = {run.owner_job_id for run in running if run.owner_job_id is not None}
                with _as_owner(ActionJob, "grid.read"):
                    swept_action_jobs = bool(
                        owner_ids
                        and cast("Any", ActionJob.objects)
                        .filter(entity_id__in=owner_ids)
                        .exclude(status=RunStatus.RUNNING.value)
                        .exists()
                    )
                if swept_action_jobs:
                    # Not scoped to the owners met here, on purpose: this call and the seal below
                    # are the two calls every sweep of `ActionJob` makes after its rows (this same
                    # loop with `model is ActionJob`, at each tick and each action start), with the
                    # same arguments. They do nothing here that the next such sweep would not do.
                    with _as_owner(ActionJob):
                        dispatch_cleanups(ActionJob)
            except Exception:
                logger.exception(
                    "[6bae] clean-up dispatch failed for the action jobs that own runs of %s", _label(model)
                )
        if swept_action_jobs:
            # A job abandoned while queued, or closed by a worker that died before its seal, has no
            # execution left to seal its lifecycle batch (Issue# 1701 - tap, point 3).
            try:
                from tap_cares.action_run import seal_closed_action_batches

                seal_closed_action_batches()
            except Exception:
                logger.exception("[d240] mop-up: sealing closed action jobs' lifecycle batches failed")
    return closed


# ---------------------------------------------------------------------------
# The clean-up outbox (req-tap-cares-run-abort-cleanup)
# ---------------------------------------------------------------------------


def dispatch_cleanups(model: type[Any]) -> list[str]:
    """Recover lost dispatches, then enqueue one task per pending row of `model`."""
    from tap_cares.services.reaper import _dead_reason

    for run in list(model.objects.filter(cleanup_status=CleanupStatus.ENQUEUED.value)):
        probe = _Probe(run.cleanup_task_id, run.finished_at)
        reason = _dead_reason(probe)
        if reason is None:
            continue
        with transaction.atomic():
            row = model.objects.select_for_update().get(entity_id=run.entity_id)
            if row.cleanup_status != CleanupStatus.ENQUEUED.value:
                continue
            if row.cleanup_started_at is None:
                _patch_run(row, {"cleanup_status": CleanupStatus.PENDING.value}, f"clean-up task lost: {reason}")
            else:
                _patch_run(
                    row,
                    {
                        "cleanup_status": CleanupStatus.FAILED.value,
                        "cleanup_failure": f"the clean-up task died after it started the hook: {reason}",
                    },
                    "clean-up task died mid-hook",
                )
    enqueued: list[str] = []
    for run in list(model.objects.filter(cleanup_status=CleanupStatus.PENDING.value)):
        with transaction.atomic():
            row = model.objects.select_for_update().get(entity_id=run.entity_id)
            if row.cleanup_status != CleanupStatus.PENDING.value:
                continue  # deduplicated by run id under the lock
            result = run_abort_cleanup.enqueue(_label(model), str(row.entity_id))
            _patch_run(
                row,
                {"cleanup_status": CleanupStatus.ENQUEUED.value, "cleanup_task_id": str(result.id or "")},
                "clean-up dispatched",
            )
        enqueued.append(str(run.entity_id))
    return enqueued


class _Probe:
    """The reaper's derive steps read `task_result_id`, `started_at` and `entity`; a clean-up task has those."""

    def __init__(self, task_id: str, started_at: Any) -> None:
        self.task_result_id = task_id
        self.started_at = started_at
        self.entity = type("E", (), {"created_at": started_at})()


def _patch_run(row: Any, fields: dict[str, Any], why: str) -> None:
    from tap_auth.actors import acting_as
    from tap_grid.services import _patch_node_internal

    kind, _, _ = _capability_of(row)
    with acting_as(
        _actor_for(kind), batch_name="Run clean-up", batch_description=f"{_label(type(row))} {row.entity_id}: {why}"
    ):
        result = _patch_node_internal(  # TAP-AUTHZ-COV: every caller holds _as_owner, which authorizes grid.write for the owning program actor
            str(row.entity_id), fields
        )
    if not result.success:
        raise RuntimeError(
            f"clean-up bookkeeping on {row.entity_id} failed: {[(e.code, e.message) for e in result.errors]}"
        )


def _refusal(run: Any, cls: type[Any]) -> str:
    """Why a clean-up must not run (req-tap-cares-run-abort-cleanup, req-tap-cares-v0-emitter-23), or ""."""
    from tap_cares.models import ActionJob, EmissionJob, RunConfiguration
    from tap_cares.run_record import source_hash

    owner = _owner(run)
    recorded = getattr(owner, "source_hash", "") if owner is not None else ""
    if not recorded or source_hash(cls) != recorded:
        return f"{CODE_CHANGED}: the registered class's source hash differs from the one the run recorded"
    if isinstance(owner, EmissionJob):
        history = RunConfiguration.history.model.objects.filter(entity_id=owner.run_configuration_id)
        latest = history.order_by("-history_id").values_list("history_id", flat=True).first()
        config = cast("Any", RunConfiguration.objects.filter(entity_id=owner.run_configuration_id).first())
        if config is None or latest != owner.run_configuration_history_id or config.secret_ref != owner.secret_ref:
            return (
                f"{BINDING_CHANGED}: the configuration's current revision or secret_ref differs from what the run "
                "recorded; a clean-up never acts under a binding the operator did not arm for that run"
            )
    if isinstance(owner, ActionJob):
        # req-tap-cares-action-deadline-6: the revision and the envelope the run pinned, or nothing.
        # Replacing the credential stored at the same `secret_ref` changes neither.
        history = RunConfiguration.history.model.objects.filter(entity_id=owner.run_configuration_id)
        latest = history.order_by("-history_id").values_list("history_id", flat=True).first()
        config = cast("Any", RunConfiguration.objects.filter(entity_id=owner.run_configuration_id).first())
        if config is None or latest != owner.run_configuration_history_id or config.secret_ref != owner.secret_ref:
            return (
                f"{BINDING_CHANGED}: the configuration's current revision or secret_ref differs from what the run "
                "recorded; a clean-up never acts under settings or an envelope other than the run's own"
            )
    return ""


@task()
def run_abort_cleanup(model_label: str, run_id: str) -> None:
    """Claim, check and run one abort clean-up; record its outcome. Never retried once started.

    Whatever escapes reaches the queue scrubbed with the envelope the hook was given, as its own
    class (`tap_cares.queue_boundary`).
    """
    from tap_cares.run_provenance import recorded_provenance
    from tap_grid.batch_provenance import reopened

    # A clean-up's batches carry the credential of the run they undo (Q13c; a plugin run type without
    # the field records none).
    with reopened(recorded_provenance(_model(model_label), run_id)):
        at_queue_boundary(lambda boundary: _run_abort_cleanup(boundary, model_label, run_id))


def _run_abort_cleanup(boundary: QueueBoundary, model_label: str, run_id: str) -> None:
    from tap.secret_masker import safe_exception_text
    from tap_auth.actors import acting_as

    model = _model(model_label)
    with _as_owner(model), transaction.atomic():
        row = model.objects.select_for_update().filter(entity_id=run_id).first()
        if row is None or row.cleanup_started_at is not None:
            return
        if row.cleanup_status not in (CleanupStatus.ENQUEUED.value, CleanupStatus.PENDING.value):
            return
        kind, key, cls = _capability_of(row)
        refusal = "the capability class is not registered here" if cls is None else _refusal(row, cls)
        if refusal:
            _patch_run(row, {"cleanup_status": CleanupStatus.REFUSED.value, "cleanup_failure": refusal}, "refused")
            return
        _patch_run(row, {"cleanup_started_at": datetime.now(UTC).isoformat()}, "clean-up started")
    secret_data: dict[str, Any] = {}
    with _as_owner(model):
        row = model.objects.get(entity_id=run_id)
        try:
            envelope = _envelope(kind, row)
            secret_data = envelope[3]
            # Registered before the capability class is built: whatever its constructor raises, an
            # interrupt included, reaches the queue masked with the envelope's values.
            boundary.redact(secret_data)
            instance, _ = _construct(kind, cls, envelope)
        except Exception as exc:
            failure = safe_exception_text(exc, [secret_data])
            _patch_run(
                row, {"cleanup_status": CleanupStatus.FAILED.value, "cleanup_failure": failure}, "clean-up failed"
            )
            return
    try:
        with acting_as(_actor_for(kind)):
            instance.on_abort(row)
    except Exception as exc:
        failure = safe_exception_text(exc, [secret_data])
        with _as_owner(model):
            _patch_run(
                row, {"cleanup_status": CleanupStatus.FAILED.value, "cleanup_failure": failure}, "clean-up failed"
            )
        return
    with _as_owner(model):
        _patch_run(row, {"cleanup_status": CleanupStatus.SUCCEEDED.value}, "clean-up succeeded")
    del key


_KINDS = ("collector", "emitter", "action")


def _refuse_unknown_kind(kind: str) -> None:
    if kind not in _KINDS:
        raise ValueError(f"{kind!r} is not a capability kind (collector, emitter or action); nothing is constructed")


def _envelope(kind: str, run: Any) -> tuple[Any, Any, str, dict[str, Any]]:
    """(owner job, the configuration it runs under, the secret reference, the envelope's data) for `run`.

    Resolved apart from `_construct`, so the clean-up registers the envelope's values with the queue
    boundary before any capability code runs. A collector or an emitter runs under its configuration's
    CURRENT row; an action under the history row its run pinned, with the envelope at the
    `secret_ref` its job recorded (`_construct_action` says why). An unknown kind is refused before
    anything is resolved.
    """
    from tap_cares.models import RunConfiguration
    from tap_cares.secrets.models import SecretRef
    from tap_cares.secrets.registry import resolve_secret

    _refuse_unknown_kind(kind)
    owner = _owner(run)
    if kind == "action":
        config = cast(
            "Any",
            RunConfiguration.history.model.objects.filter(
                entity_id=owner.run_configuration_id, history_id=owner.run_configuration_history_id
            ).first(),
        )
        if config is None:
            raise LookupError(
                f"action job {owner.entity_id} pinned revision {owner.run_configuration_history_id} of run "
                f"configuration {owner.run_configuration_id}, and that history row does not exist; the clean-up "
                "has no settings to run under"
            )
        ref = owner.secret_ref
    else:
        config = cast("Any", RunConfiguration.objects.get(entity_id=owner.run_configuration_id))
        ref = getattr(owner, "secret_ref", "") or config.secret_ref
    secret_data: dict[str, Any] = {}
    if ref:
        scope, _, key = ref.partition(":")
        secret_data = dict(resolve_secret(SecretRef(scope=scope, key=key)).data)
    return owner, config, ref, secret_data


def _construct(kind: str, cls: Any, envelope: tuple[Any, Any, str, dict[str, Any]]) -> tuple[Any, dict[str, Any]]:
    """The capability class with the configuration and envelope `_envelope` resolved, as a run builds it.

    An action is built from what its run pinned instead (`_construct_action`).
    """
    _refuse_unknown_kind(kind)
    if kind == "action":
        return _construct_action(cls, envelope)
    owner, config, ref, secret_data = envelope
    if kind == "emitter":
        from tap_cares.emitters.base import EmitterConfig
        from tap_grid.models import Edge

        source = cast("Any", Edge.objects.filter(to_entity_id=owner.entity_id, edge_type="HAS_EMISSION_JOB").first())
        return (
            cls(
                EmitterConfig(
                    emitter_entity_id=source.from_entity_id,
                    emission_job_entity_id=owner.entity_id,
                    run_configuration_entity_id=config.entity_id,
                    run_configuration_history_id=owner.run_configuration_history_id,
                    run_configuration_version=owner.run_configuration_version,
                    settings=dict(config.settings or {}),
                    secret_ref=ref,
                    secret_data=secret_data,
                )
            ),
            secret_data,
        )
    from tap_cares.collectors.config import CollectorConfig
    from tap_grid.models import Edge

    source = cast("Any", Edge.objects.filter(to_entity_id=owner.entity_id, edge_type="HAS_COLLECTION_JOB").first())
    return (
        cls(
            CollectorConfig(
                collector_entity_id=source.from_entity_id,
                collection_job_entity_id=owner.entity_id,
                run_configuration_entity_id=config.entity_id,
                run_configuration_history_id=owner.run_configuration_history_id,
                run_configuration_version=owner.run_configuration_version,
                settings=dict(config.settings or {}),
                secret_ref=ref,
            )
        ),
        secret_data,
    )


def _construct_action(cls: Any, envelope: tuple[Any, Any, str, dict[str, Any]]) -> tuple[Any, dict[str, Any]]:
    """An action class for its clean-up, from what the abandoned run pinned (req-tap-cares-action-deadline).

    The settings are those of the history row the job names, and the envelope is the one at the
    `secret_ref` the job recorded, resolved now (`_envelope`), so a credential replaced at that ref is
    the one used. The configuration's live row is not read: `_refusal` has refused a configuration
    whose current revision or `secret_ref` differs from the job's, and an edit that commits after that
    check cannot reach the hook, which acts under the run's own settings and envelope or not at all.
    A job whose pinned revision has no history row is refused by `_envelope`, before the class is built.
    """
    from tap_cares.actions.base import ActionConfig
    from tap_grid.models import Edge

    owner, pinned, ref, secret_data = envelope
    source = cast("Any", Edge.objects.filter(to_entity_id=owner.entity_id, edge_type="HAS_ACTION_JOB").first())
    return (
        cls(
            ActionConfig(
                action_entity_id=source.from_entity_id,
                action_job_entity_id=owner.entity_id,
                run_configuration_entity_id=owner.run_configuration_id,
                run_configuration_history_id=owner.run_configuration_history_id,
                run_configuration_version=owner.run_configuration_version,
                settings=dict(pinned.settings or {}),
                secret_ref=ref,
                secret_data=secret_data,
            )
        ),
        secret_data,
    )


# ---------------------------------------------------------------------------
# Opening a run (req-tap-cares-run-helper)
# ---------------------------------------------------------------------------

# Run types opened in this process (step 1). Registration is idempotent and only adds to what
# `run_types` enumerates from the app registry, so a type is swept after a restart before its next
# open (req-tap-cares-run-helper-4).
_REGISTERED: set[type[Any]] = set()

# Fields the helper writes itself: at the open, at the close, by the stamp, by the mop-up and the
# clean-up. A caller passing one is refused, never silently overwritten.
HELPER_FIELDS = frozenset(
    {
        "entity_id",
        "status",
        "started_at",
        "finished_at",
        "owner_job_id",
        "closed_by",
        "failure_kind",
        "failure",
        "results_written",
        "conclusion",
        "conclusion_reason",
        "report",
        "declared_scopes",
        "cleanup_status",
        "cleanup_task_id",
        "cleanup_started_at",
        "cleanup_failure",
    }
)


def _write_run(run_id: uuid.UUID, fields: dict[str, Any]) -> None:
    """Patch a run row under whatever actor and batch scope is bound (req-tap-cares-run-lifecycle-4)."""
    from tap_grid.services import _patch_node_internal

    result = _patch_node_internal(  # TAP-AUTHZ-COV: the run's own bookkeeping under the bound actor (a collector, emitter or plugin run body); grid.write re-checked at the write backstop
        str(run_id), fields
    )
    if not result.success:
        raise RuntimeError(f"run {run_id} write failed: {[(e.code, e.message) for e in result.errors]}")


def _overlap_lock(run_type: type[Any]) -> None:
    """The run type's transaction-scoped lock (req-tap-cares-run-overlap): a row claim on one key.

    Taken through the identity-lock helper (req-grid-entity-identity-lock), whose claim is a row lock
    held to the end of the caller's transaction, re-entrant, and refused outside one. The house bans
    transaction-scoped advisory locks in runtime code (the identity lock replaced them, Issue# 1348 -
    tap), so the open serialises on that row instead. The key is namespaced, so it cannot name a
    grid identity.
    """
    from tap_grid.identity_lock import claim_identity_keys

    claim_identity_keys([f"tap_cares.open_run.overlap:{_label(run_type)}"])


def _executing(run_type: type[Any]) -> Any:
    """A run of `run_type` still executing: `running`, or closed by the mop-up while its owner job's
    task is still claimed by a live process (req-tap-cares-run-overlap, the scheduler's slot rule)."""
    from tap_cares.run_record import task_still_executing

    running = run_type.objects.filter(status=RunStatus.RUNNING.value).first()
    if running is not None:
        return running
    for run in run_type.objects.filter(status=RunStatus.ABANDONED.value, closed_by=ClosedBy.MOP_UP.value):
        owner = _owner(run)
        if owner is not None and task_still_executing(owner):
            return run
    return None


def open_run(run_type: type[Any], *, owner_job_id: Any, **fields: Any) -> RunHandle:
    """Open one run of `run_type` and return its handle (req-tap-cares-run-helper, steps 1 to 3).

    1. Registers the type for mop-up.
    2. Runs the mop-up for the type's own `running` rows; for a type with `ALLOW_OVERLAP = False`
       whose owner is not a component's job, first takes the type's row lock, and refuses
       (`RunOverlapRefused`) while a run of the type is still executing. Under a component's job
       (a `SELF_OWNING` owner) overlap is the component's: an owner job type that declares
       `ALLOW_OVERLAP`, or a type declaring it opened under one, is refused before any write
       (req-tap-cares-run-overlap-3, owner ruling 2026-12-04 Q53a).
    3. Validates the owner (req-tap-cares-run-node-2): `SELF` for a `SELF_OWNING` type, which then
       owns itself in the one write that creates it (-node-5); otherwise an existing owner job (a
       row of a `SELF_OWNING` type) that is still `running`. Then mints the UUIDv7 id and writes the
       row `running` with `started_at`, under whatever actor and batch scope is bound.

    Everything is refused before any write (`RunOpenRefused`). The handle closes the run when used
    as a context manager (step 5); without `with`, the run is closed by another process through
    `attach_run`, as an owner job opened at kickoff is closed by its task.

    TAP-IMPLEMENTS: req-tap-cares-run-helper@ab18c1510d4b/898dcd74ba9a (derivation) —
        the one opener of every run, owner jobs included: registration, the open-time mop-up and
        overlap lock, the owner check, the UUIDv7 mint and the open write.
    """
    from tap_cares.runs import (
        COMPONENT_OVERLAP_RULE,
        SELF,
        RunOpenRefused,
        declares_allow_overlap,
        owner_job_overlap_problem,
    )

    if not is_run_type(run_type):
        raise RunOpenRefused(f"{run_type!r} is not a concrete run type (a model carrying RunMixin)")
    reserved = sorted(HELPER_FIELDS & fields.keys())
    if reserved:
        raise RunOpenRefused(f"open_run writes {', '.join(reserved)} itself; a caller does not pass them")
    if (owner_job_id is SELF) != bool(run_type.SELF_OWNING):
        raise RunOpenRefused(
            f"{run_type.__name__} is {'an owner job: it opens with owner_job_id=SELF' if run_type.SELF_OWNING else 'not SELF_OWNING, so it may not own itself'} "
            "(req-tap-cares-run-node-5)"
        )
    # Overlap under a component's job is the component's (owner ruling 2026-12-04, Q53a,
    # req-tap-cares-run-overlap-3): an owner job type that declares ALLOW_OVERLAP is refused at its
    # registration, and a type that declares it is refused under a component's job, both before the
    # mop-up or any other write, and never read as one running row per type.
    problem = owner_job_overlap_problem(run_type)
    if problem:
        raise RunOpenRefused(problem)
    if owner_job_id is not SELF and declares_allow_overlap(run_type):
        owner = owner_job(owner_job_id) if _is_uuid(owner_job_id) else None
        if owner is not None:
            raise RunOpenRefused(
                f"{run_type.__name__} declares ALLOW_OVERLAP and owner job {owner.entity_id} is a "
                f"{type(owner).__name__}: {COMPONENT_OVERLAP_RULE}"
            )
    if owner_job_id is not SELF:
        # The owner is checked before the mop-up, so a refused open writes nothing at all; it is
        # checked again, under the owner's row lock, in the transaction that writes the open.
        _live_owner_id(owner_job_id, lock=False)
    _REGISTERED.add(run_type)  # step 1
    if run_type.ALLOW_OVERLAP:
        mop_up(run_type)  # step 2
        with transaction.atomic():
            return _write_open(run_type, owner_job_id, fields)
    return _open_refusing_overlap(run_type, owner_job_id, fields)


def _live_owner_id(owner_job_id: Any, *, lock: bool) -> uuid.UUID:
    """`owner_job_id` as the id of an owner job that is still `running`, or `RunOpenRefused`
    (req-tap-cares-run-node-2). With `lock`, the owner's row is locked to the end of the caller's
    transaction."""
    from tap_cares.runs import RunOpenRefused

    try:
        owner_id = uuid.UUID(str(owner_job_id))
    except ValueError:
        raise RunOpenRefused(f"owner_job_id {owner_job_id!r} is not an entity id") from None
    owner = None
    for model in owner_job_types():
        rows = cast("Any", model).objects
        owner = (rows.select_for_update() if lock else rows).filter(entity_id=owner_id).first()
        if owner is not None:
            break
    if owner is None:
        raise RunOpenRefused(
            f"owner_job_id {owner_id} resolves to no owner job ({', '.join(m.__name__ for m in owner_job_types())}) "
            "(req-tap-cares-run-node-2)"
        )
    if owner.status != RunStatus.RUNNING.value:
        raise RunOpenRefused(
            f"owner job {owner_id} is {owner.status}; a run opens only under a live owner job (req-tap-cares-run-node-2)"
        )
    return owner_id


def _is_uuid(value: Any) -> bool:
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


def _open_refusing_overlap(run_type: type[Any], owner_job_id: Any, fields: dict[str, Any]) -> RunHandle:
    """The open of a type with `ALLOW_OVERLAP = False` whose owner is not a component's job
    (req-tap-cares-run-overlap-2): under the type's row lock, mop up, refuse while a run of the
    type is still executing, and write the open in the same transaction."""
    from tap_cares.runs import RunOverlapRefused

    with transaction.atomic():
        _overlap_lock(run_type)
        mop_up(run_type)
        blocking = _executing(run_type)
        if blocking is not None:
            raise RunOverlapRefused(
                f"{run_type.__name__} refuses overlap and run {blocking.entity_id} is still executing "
                "(req-tap-cares-run-overlap)"
            )
        return _write_open(run_type, owner_job_id, fields)


def _write_open(run_type: type[Any], owner_job_id: Any, fields: dict[str, Any]) -> RunHandle:
    from tap_cares.runs import SELF, RunOpenRefused
    from tap_grid.services import _create_node_internal

    run_id = uuid.uuid7()
    # The owner's row lock is held from this check through the insert, to the end of the open's
    # transaction: the owner's close takes the same lock, so a run never opens under an owner that
    # closed between the check and the write (req-tap-cares-run-node-2).
    owner_id = run_id if owner_job_id is SELF else _live_owner_id(owner_job_id, lock=True)
    payload = {
        **fields,
        "status": RunStatus.RUNNING.value,
        "started_at": datetime.now(UTC).isoformat(),
        "owner_job_id": str(owner_id),
    }
    created = _create_node_internal(  # TAP-AUTHZ-COV: the open, under the bound actor and batch scope of whoever runs it; grid.write re-checked at the write backstop
        run_type.ENTITY_TYPE, payload, entity_id=run_id
    )
    if not created.success:
        raise RunOpenRefused(f"{run_type.__name__} open was refused: {[(e.code, e.message) for e in created.errors]}")
    return RunHandle(run_type, run_id)


def _listed_beside(run_type: type[Any], name: str) -> tuple[str, ...]:
    """The columns core lets `run_type` write beside its count `name` in the count's locked step.

    Declared here, by core, one branch per run type and count; a run type does not declare its
    own, and a caller cannot widen it. Today there is one: an action job's `effects`, the list its
    context appends to in the step that raises `effects_recorded` (req-tap-cares-action-context-8).
    Every other type and count has none, so nothing but the count is written. No lifecycle column
    (`status`, `closed_by`, `cleanup_status`, `report`, `secret_ref`) and no count is ever listed.
    """
    from tap_cares.models import ActionJob

    if run_type is ActionJob and name == "effects_recorded":
        return ("effects",)
    return ()


def attach_run(run_type: type[Any], run_id: Any) -> RunHandle:
    """The handle of an open run, for the process that closes it (an owner job's task); no write."""
    if not is_run_type(run_type):
        raise TypeError(f"{run_type!r} is not a concrete run type")
    run_id = uuid.UUID(str(run_id))
    if not cast("Any", run_type).objects.filter(entity_id=run_id).exists():
        raise LookupError(f"no {run_type.__name__} {run_id}")
    return RunHandle(run_type, run_id)


class RunHandle:
    """One open run: what `open_run` returns and `attach_run` re-creates (req-tap-cares-run-helper).

    - `submit_grift(document)` imports results, stamping `run_id` (step 4);
    - `count_landing` is the `on_landing` counter for an import made elsewhere on this run's behalf
      (a collector's context): it raises `results_written` inside each landed batch's transaction;
    - `add(name, n)` raises a count the type declares in `RUN_COUNTS`, committed at once and
      refused once the run is no longer `running`; it writes the count and nothing else;
    - `fail(failure_kind, failure)` ends the run `failed` when the block leaves;
    - `report` is the run's report (a `RunReport`), sealed at the close; a caller that builds it on
      a context of its own assigns that context's report here;
    - `close(...)` / `close_sealed(sealed)` is the conditional close itself, for a caller that seals
      its own report; the block's exit then closes nothing further.

    As a context manager it closes on the way out (step 5) and never swallows: `complete` on a
    normal exit, `failed` with the exception's `failure_kind` (or `error`) for an `Exception`,
    `failed` / `cancelled` for any other `BaseException`, or what `fail` set. The exception
    propagates unchanged after the close. Nothing is retried; a retry is a new run.

    TAP-IMPLEMENTS: req-tap-cares-run-helper@ab18c1510d4b/20bf32bdda23 (enforcement) —
        the run's stamp, its row lock inside each result batch's transaction, and the one
        conditional close a run's own code writes, with the ending classified on the way out.
    """

    def __init__(self, run_type: type[Any], run_id: uuid.UUID) -> None:
        from tap_cares.run_report import RunReport

        self.run_type = run_type
        self.run_id = run_id
        self.report = RunReport()
        # Fields the run's type adds at every close of this run, explicit or on the way out, read
        # from the locked row (an emission's delivery outcome). None adds nothing.
        self.close_fields: Callable[[Any], dict[str, Any]] | None = None
        self._failed: tuple[str, str] | None = None
        self._close_attempted = False

    def __repr__(self) -> str:
        return f"<RunHandle {self.run_type.__name__} {self.run_id}>"

    # -- the block ----------------------------------------------------------

    def __enter__(self) -> RunHandle:
        return self

    def __exit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> Literal[False]:
        if self._close_attempted:
            return False
        try:
            self._close_on_exit(exc)
        except Exception as failed:
            if exc is None:
                raise
            # Best-effort on the way out (req-tap-cares-run-graceful-close): the run's own exception
            # is what propagates, and the mop-up is what closes a run this could not. Logged as
            # scrubbed text only, with no traceback: the close's error chains the run's own
            # exception, whose text may echo a value only this run's report knows to mask.
            from tap.secret_masker import safe_exception_text

            logger.error(
                "[c698] %s %s: the close on the way out failed (%s: %s); the mop-up will close it",
                _label(self.run_type),
                self.run_id,
                type(failed).__name__,
                safe_exception_text(failed, self.report.redact_values),
            )
        return False

    def _close_on_exit(self, exc: BaseException | None) -> None:
        from tap.secret_masker import safe_exception_text
        from tap_cares.run_report import sanitize, seal
        from tap_cares.runs import FAILURE_CANCELLED, FAILURE_ERROR

        extra = self.report.redact_values
        if exc is not None:
            if isinstance(exc, Exception):
                kind = str(getattr(exc, "failure_kind", "") or FAILURE_ERROR)
            else:  # an interrupt or a shutdown: there is no `cancelled` state yet
                kind = FAILURE_CANCELLED
            failure = safe_exception_text(exc, extra)
            sealed = seal(self.report, raised=True, raised_kind=kind, failure=failure, extra_values=extra)
        elif self._failed is not None:
            kind, text = self._failed
            sealed = seal(
                self.report,
                raised=True,
                raised_kind=kind,
                failure=sanitize(text, extra_values=extra),
                extra_values=extra,
            )
        else:
            sealed = seal(self.report, extra_values=extra)
        self.close_sealed(sealed)

    # -- what the block calls ------------------------------------------------

    def fail(self, failure_kind: str, failure: str) -> None:
        """End the run `failed` with `failure_kind` when the block leaves, whatever else it does."""
        if not isinstance(failure_kind, str) or not failure_kind:
            raise ValueError("fail needs a failure_kind")
        self._failed = (failure_kind, str(failure))

    def add(self, name: str, n: int = 1) -> None:
        """Raise one of the type's own counts (`RUN_COUNTS`) by `n`: a committed, checked write.

        In its own transaction the run row is locked (as `submit_grift` locks it), the write is
        refused with `RunNotRunning`, changing nothing, unless the run is still `running`, and the
        count is persisted at once. So a count announced before an operation is on the row even if
        the run is killed mid-operation, and nothing is added after the mop-up closed the run. That
        durability holds only when `add` is called outside a caller's own transaction: inside one,
        its transaction is a savepoint and commits with the caller's.

        It writes the count and nothing else: it takes no other field. A count core writes a
        listed column beside (`_listed_beside`: an action job's `effects_recorded`) is not raised
        here at all, because raising it alone would leave the count ahead of its list; it is
        refused with `ValueError`, and only core's listed write raises it.
        """
        self._add(name, n, None)

    def _add_listed(self, name: str, n: int, fields: Callable[[Any], dict[str, Any]]) -> None:
        """Core's own form of `add`: raise the count and write what core lists beside it, in one locked step.

        `fields(row)` is called with the locked row and returns the columns to write with the
        count. Each must be one core declares for this run type and count (`_listed_beside`:
        today an action job's `effects` beside `effects_recorded`, and nothing else for any type).
        Any other name, the count itself and every lifecycle column included, is refused with
        `ValueError` and nothing is written. Not part of the handle a plugin is given to use: the
        action context is its one caller (req-tap-cares-run-helper).
        """
        self._add(name, n, fields)

    def _add(self, name: str, n: int, fields: Callable[[Any], dict[str, Any]] | None) -> None:
        from tap_cares.runs import RunNotRunning

        if name not in self.run_type.RUN_COUNTS:
            raise ValueError(f"{name!r} is not in {self.run_type.__name__}.RUN_COUNTS {self.run_type.RUN_COUNTS}")
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:
            raise ValueError(f"a count rises by a non-negative integer; got {n!r}")
        with transaction.atomic():
            row = self.run_type.objects.select_for_update().filter(entity_id=self.run_id).first()
            if row is None or row.status != RunStatus.RUNNING.value:
                raise RunNotRunning(
                    f"{self.run_type.__name__} {self.run_id} is {getattr(row, 'status', 'missing')}; "
                    f"its {name} count was not raised (req-tap-cares-run-helper)"
                )
            values: dict[str, Any] = dict(fields(row)) if fields is not None else {}
            # A count with a listed column is written only together with it, so the two cannot
            # disagree: not by the public `add`, and not by a listed write that leaves it out.
            unwritten = sorted(set(_listed_beside(self.run_type, name)) - set(values))
            if unwritten:
                raise ValueError(
                    f"{self.run_type.__name__}.{name} is raised only together with {', '.join(unwritten)}, in "
                    "core's own listed write; it was not raised (req-tap-cares-run-helper)"
                )
            unlisted = sorted(set(values) - set(_listed_beside(self.run_type, name)))
            if unlisted:
                raise ValueError(
                    f"{', '.join(unlisted)} may not be written beside {self.run_type.__name__}.{name}: core lists "
                    f"{list(_listed_beside(self.run_type, name))} for it and nothing else (req-tap-cares-run-helper)"
                )
            values[name] = int(getattr(row, name) or 0) + n
            _write_run(self.run_id, values)

    def submit_grift(
        self,
        document: dict[str, Any] | str | bytes,
        *,
        dangling_edge_mode: str = "strict",
        on_rejection: str = "abort",
    ) -> Any:
        """Import a GRIFT document as this run's results (req-tap-cares-run-helper, step 4).

        Every node of a `RunMinted` type that leaves `tap_run_id` empty gets this run's id; one that
        names anything else refuses the whole document before anything is written (`stamp_run_minted`;
        raised as `ForeignRunIdRefused` under `on_rejection="abort"`, carried by the result as
        `run_stamp_refused` issues under `"return"`). In one transaction the run row is locked, the document is refused
        whole (`RunNotRunning`) unless the run is still `running`, the import runs, and
        `results_written` rises by the rows each landed batch wrote (nodes and edges created,
        changed or removed, `count_rows_written`), inside that batch's transaction. The mop-up's abandon takes the
        same row lock, so an abandon and a result batch are serialized (-helper-5). A rejected batch
        commits nothing of itself; with `on_rejection="abort"` the rejection raises
        `GriftRejectedError` after what landed is committed and counted.
        """
        from tap_cares.exceptions import GriftRejectedError
        from tap_cares.runs import RUN_STAMP_REFUSED, TAP_RUN_ID, ForeignRunIdRefused, RunNotRunning
        from tap_grid.grift import grift_import

        stamped = _own_copy(document)
        with transaction.atomic():
            row = self.run_type.objects.select_for_update().filter(entity_id=self.run_id).first()
            if row is None or row.status != RunStatus.RUNNING.value:
                raise RunNotRunning(
                    f"{self.run_type.__name__} {self.run_id} is {getattr(row, 'status', 'missing')}; its result batch "
                    "was refused whole (req-tap-cares-run-helper)"
                )
            result = grift_import(  # TAP-AUTHZ-COV: grift_import self-authorizes grid.import_grift as the bound actor
                stamped,
                dangling_edge_mode=dangling_edge_mode,  # type: ignore[arg-type]
                on_landing=self.count_landing,
                after_upgrade=self.stamp,
            )
        if on_rejection == "abort" and any(issue.code == RUN_STAMP_REFUSED for issue in result.errors):
            raise ForeignRunIdRefused(
                f"run {self.run_id} refused a document naming a {TAP_RUN_ID} that is not its own; nothing was "
                f"written: {'; '.join(issue.message for issue in result.errors[:5])}"
            )
        if result.errors and on_rejection == "abort":
            raise GriftRejectedError(
                f"GRIFT import rejected {len(result.errors)} issue(s) for run {self.run_id}; "
                f"{rows_written(result)} row(s) landed and were counted"
            )
        return result

    def count_landing(self, batch_entity_id: str, rows: int) -> None:
        """`grift_import`'s `on_landing` for this run: raise `results_written` by a landed batch's rows.

        Passed by every import that writes this run's results, so the count commits inside the
        batch's own transaction (spec-tap-cares-run.md, owner ruling 2026-12-05 Q78a).
        """
        count_rows_written(self.run_type, self.run_id, rows)

    def stamp(self, document: dict[str, Any]) -> list[Any]:
        """`grift_import`'s `after_upgrade` for this run: fill and check `tap_run_id` (see `stamp_run_minted`)."""
        return stamp_run_minted(document, self.run_id)

    # -- the close -------------------------------------------------------------

    def close(
        self,
        status: str,
        *,
        conclusion: str,
        report: dict[str, Any],
        conclusion_reason: str = "",
        failure_kind: str = "",
        failure: str = "",
        fields: dict[str, Any] | Callable[[Any], dict[str, Any]] | None = None,
    ) -> bool:
        """The conditional close from `running` (req-tap-cares-run-lifecycle-3); whether it wrote.

        Under the row lock, in one transaction: a row still `running` gets the terminal status,
        `finished_at`, `closed_by = run`, the failure, the conclusion and the sealed report in one
        row update (req-tap-cares-run-report-1), with the caller's own
        `fields` (or what `fields(row)` returns for the locked row). A row already terminal is left
        as it is, and the attempt is logged.
        """
        self._close_attempted = True
        with transaction.atomic():
            row = self.run_type.objects.select_for_update().get(entity_id=self.run_id)
            if row.status != RunStatus.RUNNING.value:
                logger.warning(
                    "[ef63] %s %s is already %s (closed by %s); the run's %s close changes nothing",
                    _label(self.run_type),
                    self.run_id,
                    row.status,
                    row.closed_by,
                    status,
                )
                return False
            values: dict[str, Any] = {
                "status": status,
                "finished_at": datetime.now(UTC).isoformat(),
                "closed_by": ClosedBy.RUN.value,
                "failure_kind": failure_kind,
                "failure": failure,
                "conclusion": conclusion,
                "conclusion_reason": conclusion_reason,
                "report": report,
            }
            if self.close_fields is not None:
                values.update(self.close_fields(row))
            values.update((fields(row) if callable(fields) else fields) or {})
            _write_run(self.run_id, values)
        run_progress.clear(str(self.run_id))
        _remove_scratch_on_commit(self.run_id)
        return True

    def close_sealed(
        self, sealed: Any, *, fields: dict[str, Any] | Callable[[Any], dict[str, Any]] | None = None
    ) -> bool:
        """`close` with what `run_report.seal` returned."""
        return self.close(
            sealed.status,
            conclusion=sealed.conclusion,
            conclusion_reason=sealed.conclusion_reason,
            report=sealed.report,
            failure_kind=sealed.failure_kind,
            failure=sealed.failure,
            fields=fields,
        )


def _own_copy(document: Any) -> Any:
    """A parsed copy of `document` the import may fill in place; anything that is no document, unchanged."""
    import copy
    import json

    if isinstance(document, (str, bytes)):
        try:
            return json.loads(document)
        except ValueError:
            return document  # not a document: the importer rejects it as it would
    return copy.deepcopy(document) if isinstance(document, dict) else document


#: The batch sections whose node records a run stamps. `nodes` is a list; the others are the write
#: sections of `req-grift-write-sections`, each an object holding a `nodes` list. An empty stamp is
#: filled in every one of them, `updates` included: a run that updates its own result restates its
#: own id, and one that addresses another run's result is then refused by write once
#: (req-tap-cares-run-id-10). Sections the importer does not read yet (`inserts`, `replaces`) are walked all the same,
#: so the day it reads them they are stamped.
_STAMPED_SECTIONS = ("nodes", "inserts", "updates", "replaces")


def _section_nodes(value: Any, section: str) -> list[Any]:
    """The node records of a batch's `nodes` list or of one of its write sections; [] for any other shape."""
    if section != "nodes":
        value = value.get("nodes") if isinstance(value, dict) else None
    return value if isinstance(value, list) else []


def stamp_run_minted(document: dict[str, Any], run_id: uuid.UUID | str) -> list[Any]:
    """Fill `tap_run_id` on every `RunMinted` node of `document`, in place; the refusals, as GRIFT issues.

    The one stamp of every path that imports a run's results (a run handle's `submit_grift`, and
    through it an action's and a receiver's; a collector context's `submit_grift` and
    `submit_grift_batches`). It is passed to `grift_import` as `after_upgrade`, so it runs on
    records already at the installed version and before validation and identity resolution
    (req-tap-cares-run-id-12): the natural key a node is then found by holds the stamp.

    A node whose type inherits `RunMinted` and whose `tap_run_id` is empty (the key omitted, or an
    explicit null) is filled with `run_id`. One that names `""`, any other value that is not a
    UUID, or a UUID other than `run_id` is refused, and one refusal refuses the whole document
    with nothing written (req-tap-cares-run-id-7, -13). UUIDs are compared as UUIDs, so an
    equivalent spelling of the run's id passes. A node of any other type is not read at all,
    whatever fields it has (req-tap-cares-run-id-3, -6).

    Every write section is walked (`_STAMPED_SECTIONS`) and an empty stamp is filled in each,
    `updates` included, so no record of a run reaches the grid without the run's id. A document that is
    not shaped like one is not read: the importer's preflight refuses it with its own issue.

    TAP-IMPLEMENTS: req-tap-cares-run-id@b96a127e4315/b0e573799d60 (derivation) — the stamp and its refusal, decided by the
        marker and over the whole document, on the upgraded payload.
    """
    from tap_cares.runs import RUN_STAMP_REFUSED, TAP_RUN_ID, mints
    from tap_grid.grift import GriftIssue

    mine = uuid.UUID(str(run_id))
    refused: list[Any] = []
    minted: dict[str, bool] = {}
    batches = document.get("batches")
    # A document of any other shape is left for the importer's preflight to refuse, as it would.
    for b, batch in enumerate(batches if isinstance(batches, list) else []):
        if not isinstance(batch, dict):
            continue
        batch_entity = batch.get("batch_entity")
        batch_id = batch_entity.get("entity_id") if isinstance(batch_entity, dict) else None
        for section in _STAMPED_SECTIONS:
            for n, node in enumerate(_section_nodes(batch.get(section), section)):
                entity = node.get("entity") if isinstance(node, dict) else None
                body = node.get("node") if isinstance(node, dict) else None
                if not isinstance(entity, dict) or not isinstance(body, dict):
                    continue
                entity_type = str(entity.get("entity_type", ""))
                if entity_type not in minted:
                    minted[entity_type] = mints(entity_type)
                if not minted[entity_type]:
                    continue  # any other type is written unchanged (req-tap-cares-run-id-3)
                named = body.get(TAP_RUN_ID)
                if named is None:
                    body[TAP_RUN_ID] = str(mine)
                    continue
                try:
                    same = isinstance(named, (str, uuid.UUID)) and uuid.UUID(str(named)) == mine
                except ValueError:
                    same = False
                if same:
                    continue
                entity_id = entity.get("entity_id")
                refused.append(
                    GriftIssue(
                        code=RUN_STAMP_REFUSED,
                        message=(
                            f"{entity_type} names {TAP_RUN_ID} {named!r}, which is not the submitting run's id "
                            f"{mine}; the whole document was refused and nothing of it was written "
                            "(req-tap-cares-run-id)"
                        ),
                        phase="preflight",
                        path=f"$.batches[{b}].{section if section == 'nodes' else section + '.nodes'}[{n}].node.{TAP_RUN_ID}",
                        entity_id=str(entity_id) if entity_id is not None else None,
                        batch_entity_id=str(batch_id) if batch_id is not None else None,
                        entity_type=entity_type,
                        operation=None,
                    )
                )
    return refused


def rows_written(result: Any) -> int:
    """The rows an import's landed batches wrote: nodes and edges created, changed or removed (Q78a, Q79b)."""
    return sum(batch.rows_written for batch in result.imported_batches if batch.landed)


def count_rows_written(run_type: type[Any], run_id: uuid.UUID | str, rows: int) -> None:
    """Raise a run's `results_written` by the `rows` one of its batches landed (owner ruling 2026-12-05, Q78a).

    `results_written` counts the rows the run's committed batches created, updated or removed (deleted,
    retired, purged or swept; Q79b), never an unchanged re-observation (spec-tap-cares-run.md, field
    table). Every import
    that writes a run's results passes a counter that calls this as `grift_import`'s `on_landing`,
    which runs it inside each batch's own transaction: the count commits with the batch or not at
    all, so a run that is killed or abandoned after a batch committed still shows it, and a batch is
    counted exactly once wherever it was imported. The row is locked and read, then patched through
    the service layer like every other run-row write (`_write_run`); under that lock the read and the
    increment are one atomic step. A run already closed still has the batch counted: the rows landed.

    TAP-IMPLEMENTS: req-tap-cares-run-results-written@dacedc2747ee/d0b82686bdd4 (derivation) — the one
        writer of results_written: every import path's on_landing counter lands here, inside the batch.
    """
    if isinstance(rows, bool) or not isinstance(rows, int) or rows < 0:
        raise ValueError(f"a batch lands a non-negative integer of rows; got {rows!r}")
    if rows == 0:
        return
    with transaction.atomic():
        row = run_type.objects.select_for_update().filter(entity_id=run_id).first()
        if row is None:
            raise LookupError(f"{run_type.__name__} {run_id} does not exist; the batch's rows cannot be counted on it")
        _write_run(uuid.UUID(str(run_id)), {"results_written": int(row.results_written or 0) + rows})
