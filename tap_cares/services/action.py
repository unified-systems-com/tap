"""`run_action`: the sole entry point of an action run (req-tap-cares-action-entry).

Same contract shape as `run_collection` and `run_emission`: one transaction opens the run's
lifecycle batch (`source = "tap_cares.action"`), judges admission at the action's declared overlap
limits, opens the `ActionJob` through `open_run` (its own owner job, in that same write,
req-tap-cares-run-node-6, req-tap-cares-run-helper), writes `Action --HAS_ACTION_JOB--> ActionJob`,
and enqueues `run_action_job` with JSON-safe ids. The job and its task commit together or not at
all. A start refused at its limit is one closed record and no task.

Two authorization decisions, never collapsed: the trigger (`cares.run_actions`, the caller, whose
user id is recorded as `requested_by`), and the execution identity (the `tap_cares.action` program
actor, whoever triggered it). No write of the run is attributed to the requester.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast

from django.db import transaction

from tap_auth.capabilities import READ_CAPABILITY, WRITE_CAPABILITY
from tap_auth.enforcement import authorized, requires_capability
from tap_cares.action_run import LIFECYCLE_BATCH_SOURCE, run_action_job, seal_action_batch
from tap_cares.models import Action, ActionJob, ActionRunMode, RunConfiguration
from tap_cares.run_provenance import current_request_provenance
from tap_cares.run_report import core_report
from tap_cares.runs import ClosedBy, RunStatus
from tap_grid.batch import create_batch
from tap_grid.caller_context import CallerContext
from tap_grid.services import _create_edge_internal, _create_node_internal, _patch_node_internal
from tap_grid.write_identity import RUN_ACTION, run_write_scope

logger = logging.getLogger(__name__)


def _job_for_key(run_configuration_id: Any, idempotency_key: str) -> ActionJob | None:
    return cast(
        "ActionJob | None",
        ActionJob.objects.filter(run_configuration_id=run_configuration_id, idempotency_key=idempotency_key).first(),
    )


def _action_for(registry_key: str) -> Action:
    """The Action node registered as `registry_key`."""
    from tap_cares.exceptions import ActionNotFoundError

    action = cast("Action | None", Action.objects.filter(action_registry=registry_key).first())
    if action is None:
        raise ActionNotFoundError(f"no Action node carries action_registry {registry_key!r}")
    return action


def _requester_id(caller_context: CallerContext | None) -> int:
    """The id of the authenticated user whose authority admits this run (req-tap-cares-action-job-4).

    The caller is resolved by the capability gate's own resolver (`requires_capability` calls the
    same function on the same argument), so the user recorded is the user the gate authorized: an
    explicit context that names a user, otherwise the ambient one. A start with no named user is
    refused before any read or write: a run's requester is recorded, never left empty and never
    guessed.
    """
    from tap_auth.enforcement import _resolve_caller_context
    from tap_auth.errors import MissingActor

    ctx = _resolve_caller_context({"caller_context": caller_context})
    user = ctx.user if ctx is not None else None
    user_id = getattr(user, "pk", None)
    if user is None or isinstance(user_id, bool) or not isinstance(user_id, int):
        raise MissingActor(
            "run_action needs a named requester: the authenticated user who starts the run, or the scheduler's "
            "program actor; refused before any write (req-tap-cares-action-job-4)"
        )
    return user_id


@requires_capability("cares.run_actions")
def run_action(
    action: Action,
    *,
    run_configuration: RunConfiguration | uuid.UUID | str | None = None,
    caller_context: CallerContext | None = None,
    manual_run: bool = False,
    manual_run_source: str = "",
    idempotency_key: str = "",
    self_test_only: bool = False,
    parent_run_id: str = "",
    step_name: str = "",
) -> ActionJob:
    """Start one action run and return its `ActionJob`.

    `parent_run_id` and `step_name` are the parent link of a workflow step (spec-tap-cares-workflow, "Parent Link").
    Both are empty for a top-level run.

    The configuration is chosen per req-tap-cares-runconfig-selection: the action's only one, or
    the one named. `run_action` takes no settings: a run's settings are those of its configuration's
    current revision, read by the task. A start at a declared overlap limit is recorded as one
    closed `failed` job marked `overlap_refused`, naming the run that held the slot, and no task is
    enqueued (req-tap-cares-action-entry-4). A repeated request with the same `idempotency_key`
    returns the run the first opened (-entry-5).

    `self_test_only=True` runs only the action's self-test: it takes no slot, and it is refused for
    an action that declares `SELF_TEST = NO_SELF_TEST`, which has nothing to run.

    TAP-IMPLEMENTS: req-tap-cares-action-entry@90c504e4ad09/9d8f1a3aad88 (derivation) —
        the one start of every action run: the capability gate, the requester, the configuration,
        admission, and the job, its edge and its task written in one transaction.
    """
    from tap_auth.actors import ACTION, acting_as, get_builtin_actor
    from tap_cares.run_lifecycle import mop_up
    from tap_cares.run_record import OVERLAP_REFUSED, check_admission, select_configuration
    from tap_cares.runs import SELF, open_run

    # Who asked: recorded on the job, and the only use made of the caller from here on. The trigger
    # was authorized above; the run executes as the action actor (req-tap-cares-action-execution-1).
    # A workflow step starts only through its admitted call (tap_cares.workflows.admission); this refuses before any row.
    from tap_cares.workflows.admission import require_admission
    from tap_grid.caller_context import get_caller_context as _ambient

    require_admission(
        caller_context if caller_context is not None else _ambient(),
        kind="action",
        key=action.action_registry,
        parent_run_id=parent_run_id,
        step_name=step_name,
    )
    requested_by = _requester_id(caller_context)
    if self_test_only:
        from tap_cares.registry import action_has_self_test, get_action

        if not action_has_self_test(get_action(action.action_registry)):
            raise ValueError(
                f"action {action.action_registry} declares SELF_TEST = NO_SELF_TEST; it has no self-test to run"
            )
    actor = get_builtin_actor(ACTION)
    # A stale run of a dead task must not hold the slot this run wants (req-tap-cares-run-mopup-2):
    # swept here, before admission is judged. `open_run` sweeps the type again at the open itself,
    # inside the admission transaction, as it does for every run type.
    mop_up(ActionJob)
    with acting_as(actor), authorized(CallerContext(user=actor), READ_CAPABILITY, operation="tap_cares.action.select"):
        configuration = select_configuration(action, run_configuration)
        if idempotency_key:
            existing = _job_for_key(configuration.entity_id, idempotency_key)
            if existing is not None:
                return existing

    ctx = CallerContext(user=actor)
    now = datetime.now(UTC)
    label = action.name or action.action_registry
    kind = "Self-test" if self_test_only else "Run"
    description = (
        f"{kind} of action {label!r} with configuration {configuration.entity_id}"
        + (f", triggered from {manual_run_source}" if manual_run and manual_run_source else "")
        + f", at {now.isoformat()}."
    )
    try:
        # The lifecycle batch is the run's: a direct grid write of the action's code lands on it, so it
        # carries the run's identity, its configuration's (req-grift-yield rule 1, Q371a). A run's record
        # is written under the identity its lifecycle batch was opened with, so every write below into
        # that batch (the job, its edge, its refusal seal, its task id) is made inside the same scope.
        with (
            transaction.atomic(),
            acting_as(actor),
            run_write_scope(RUN_ACTION, action.action_registry, configuration.entity_id),
        ):
            with authorized(ctx, WRITE_CAPABILITY, operation="tap_cares.action.open_lifecycle_batch"):
                batch = create_batch(
                    name=f"Action lifecycle: {label} @ {now.isoformat()}",
                    description=(
                        f"One action run's own bookkeeping for {label!r}: the ActionJob, its HAS_ACTION_JOB "
                        "edge, its close, and any grid write the action made outside a batch of its own."
                    ),
                    source=LIFECYCLE_BATCH_SOURCE,
                    actor=actor,
                )
            batch_id = str(batch.entity_id)
            ctx = replace(ctx, batch_id=batch_id)
            # A self-test takes no slot and is never refused (req-tap-cares-runconfig-concurrency-13).
            refusal = None if self_test_only else check_admission(action, configuration)
            payload: dict[str, Any] = {
                "parent_run_id": parent_run_id or None,
                "step_name": step_name,
                "name": f"{label} {now.isoformat()}",
                "description": description,
                "enqueued_at": now.isoformat(),
                "run_mode": (ActionRunMode.SELF_TEST_ONLY if self_test_only else ActionRunMode.FULL).value,
                "manual_run": manual_run,
                "manual_run_source": manual_run_source,
                "requested_by": requested_by,
                "request_provenance": current_request_provenance(),  # Q13c
                "run_configuration_id": str(configuration.entity_id),
                "idempotency_key": idempotency_key,
            }
            if refusal is None:
                # The run opens through the one opener (req-tap-cares-run-helper): `running` from
                # kickoff to close, its own owner in the same write (req-tap-cares-run-node-6). Its
                # close is the task's.
                with acting_as(actor, batch_id=batch_id):
                    job_id = open_run(ActionJob, owner_job_id=SELF, **payload).run_id
            else:
                # Refused at the limit: one closed record that never opened and bound no revision
                # (req-tap-cares-action-entry-4, req-tap-cares-runconfig-concurrency-7).
                job_id = uuid.uuid7()
                summary = refusal.summary().replace("collector", "action")
                payload.update(
                    {
                        "started_at": now.isoformat(),
                        "owner_job_id": str(job_id),  # its own owner, in the same write (req-tap-cares-run-node-6)
                        "status": RunStatus.FAILED.value,
                        "finished_at": now.isoformat(),
                        "closed_by": ClosedBy.RUN.value,
                        "failure_kind": OVERLAP_REFUSED,
                        "failure": summary,
                        # A core-only ending: no action code ran (req-tap-cares-run-report).
                        "conclusion": "failed",
                        "conclusion_reason": OVERLAP_REFUSED,
                        "report": core_report(
                            summary=summary,
                            diagnostics=[
                                (
                                    "warn",
                                    "e250",
                                    "RUN_REFUSED_AT_LIMIT",
                                    "The run was refused at its configuration's concurrency limit and never queued.",
                                    {"blocked_by_job_id": str(refusal.blocking_job_id)},
                                )
                            ],
                        ),
                        "refusal_reason": OVERLAP_REFUSED,
                        "blocked_by_job_id": str(refusal.blocking_job_id),
                    }
                )
                created = _create_node_internal("action_job", payload, caller_context=ctx, entity_id=job_id)
                if not created.success:
                    raise RuntimeError(
                        f"run_action: ActionJob create failed: {[(e.code, e.message) for e in created.errors]}"
                    )
            job = cast("ActionJob", ActionJob.objects.get(entity_id=job_id))
            _create_edge_internal(
                from_entity=action.entity, to_entity=job.entity, edge_type="HAS_ACTION_JOB", caller_context=ctx
            )
            if refusal is not None:
                seal_action_batch(batch_id, str(job_id))
            else:
                task_result = run_action_job.enqueue(str(action.entity_id), str(job_id), batch_id)
                if task_result.id:
                    try:
                        with transaction.atomic():
                            _patch_node_internal(str(job_id), {"task_result_id": task_result.id}, caller_context=ctx)
                    except Exception:
                        logger.exception("[64c8] action: could not record task_result_id on job %s", job_id)
    except Exception:
        if idempotency_key:
            with (
                acting_as(actor),
                authorized(CallerContext(user=actor), READ_CAPABILITY, operation="tap_cares.action.select"),
            ):
                existing = _job_for_key(configuration.entity_id, idempotency_key)
            if existing is not None:
                return existing
        raise
    with acting_as(actor), authorized(CallerContext(user=actor), READ_CAPABILITY, operation="tap_cares.action.select"):
        job.refresh_from_db()
    return job
