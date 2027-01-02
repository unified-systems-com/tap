"""`run_workflow`: the sole entry point of a workflow run (req-tap-cares-workflow-entry).

The action's contract shape (`run_action`), for a workflow: one transaction opens the run's lifecycle batch
(`source = "tap_cares.workflow"`), judges admission at the workflow's declared overlap limits, opens the
`WorkflowJob` through `open_run` (its own owner job, in that same write), and enqueues `run_workflow_job` on the
workflow queue with JSON-safe ids. The job and its task commit together or not at all. A start refused at its limit
is one closed record and no task.

It writes no `HAS_WORKFLOW_JOB` edge: that edge is deferred (Q127). A run is tied to its workflow by its
`run_configuration_id`, whose `CONFIGURES` edge names the `Workflow` node.

Two authorization decisions, never collapsed: the trigger (`cares.run_workflows`, the caller, whose user id is
recorded as `requested_by`), and the execution identity (the `tap_cares.workflow` program actor). The requester is
also checked at each step start for that step kind's run capability (Q69a).
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast

from django.db import transaction

from tap import serving
from tap_auth.capabilities import READ_CAPABILITY, WRITE_CAPABILITY
from tap_auth.enforcement import authorized, requires_capability
from tap_cares.models import RunConfiguration, Workflow, WorkflowJob
from tap_cares.run_provenance import current_request_provenance
from tap_cares.run_report import core_report
from tap_cares.runs import ClosedBy, RunStatus
from tap_cares.workflows.runner import LIFECYCLE_BATCH_SOURCE, run_workflow_job, seal_workflow_batch
from tap_grid.batch import create_batch
from tap_grid.caller_context import CallerContext
from tap_grid.services import _create_node_internal, _patch_node_internal

logger = logging.getLogger(__name__)

__all__ = ["run_workflow"]


def _job_for_key(run_configuration_id: Any, idempotency_key: str) -> WorkflowJob | None:
    return cast(
        "WorkflowJob | None",
        WorkflowJob.objects.filter(run_configuration_id=run_configuration_id, idempotency_key=idempotency_key).first(),
    )


def _requester_id(caller_context: CallerContext | None) -> int:
    """The id of the authenticated user whose authority admits this run, resolved as the capability gate resolves it.

    A start with no named user is refused before any read or write: a run's requester is recorded, never left
    empty and never guessed. The runner checks each step start against this user (Q69a).
    """
    from tap_auth.enforcement import _resolve_caller_context
    from tap_auth.errors import CapabilityDenied, MissingActor

    ctx = _resolve_caller_context({"caller_context": caller_context})
    if ctx is not None and ctx.scope_ceiling is not None:
        # The runner checks each step against the requester in a worker, where the request's token scopes are no
        # longer known: it would check the user's full grants. Until the ceiling is recorded on the run, a
        # token-scoped request is refused here (spec, Known Gaps; atc2's ruling b2, 2027-01-01).
        raise CapabilityDenied(
            "run_workflow refuses a request made with a scoped access token: the run's steps would be checked "
            "against the user's full grants, not the token's scopes. Start the workflow as the signed-in user "
            "or from a schedule; refused before any write",
            capability="cares.run_workflows",
        )
    user = ctx.user if ctx is not None else None
    user_id = getattr(user, "pk", None)
    if user is None or isinstance(user_id, bool) or not isinstance(user_id, int):
        raise MissingActor(
            "run_workflow needs a named requester: the authenticated user who starts the run; refused before any write"
        )
    return user_id


@requires_capability("cares.run_workflows")
def run_workflow(
    workflow: Workflow,
    *,
    run_configuration: RunConfiguration | uuid.UUID | str | None = None,
    caller_context: CallerContext | None = None,
    idempotency_key: str = "",
) -> WorkflowJob:
    """Start one workflow run and return its `WorkflowJob`.

    The configuration is chosen per req-tap-cares-runconfig-selection: the workflow's only one, or the one named.
    `run_workflow` takes no settings: a run's settings are those of its configuration's current revision, read and
    pinned by the task. A start at a declared overlap limit is recorded as one closed `failed` job marked
    `overlap_refused`, naming the run that held the slot, and no task is enqueued. A repeated request with the same
    `idempotency_key` returns the run the first opened.

    TAP-IMPLEMENTS: req-tap-cares-workflow-entry@974d9a2a819f/e90611234c47 (derivation) —
        the one start of every workflow run: the capability gate, the requester, the configuration,
        admission, and the job and its task written in one transaction on the workflow queue.
    """
    from tap_auth.actors import WORKFLOW, acting_as, get_builtin_actor
    from tap_cares.run_lifecycle import mop_up
    from tap_cares.run_record import OVERLAP_REFUSED, check_admission, select_configuration
    from tap_cares.runs import SELF, open_run

    requested_by = _requester_id(caller_context)
    actor = get_builtin_actor(WORKFLOW)
    # A stale run of a dead task must not hold the slot this run wants: swept before admission is judged.
    mop_up(WorkflowJob)
    with (
        acting_as(actor),
        authorized(CallerContext(user=actor), READ_CAPABILITY, operation="tap_cares.workflow.select"),
    ):
        configuration = select_configuration(workflow, run_configuration)
        if idempotency_key:
            existing = _job_for_key(configuration.entity_id, idempotency_key)
            if existing is not None:
                return existing

    ctx = CallerContext(user=actor)
    now = datetime.now(UTC)
    label = workflow.name or workflow.workflow_registry
    try:
        with transaction.atomic(), acting_as(actor):
            with authorized(ctx, WRITE_CAPABILITY, operation="tap_cares.workflow.open_lifecycle_batch"):
                batch = create_batch(
                    name=f"Workflow lifecycle: {label} @ {now.isoformat()}",
                    description=(
                        f"One workflow run's own bookkeeping for {label!r}: the WorkflowJob and its close. Each step "
                        "the workflow starts is its own run with its own lifecycle batch."
                    ),
                    source=LIFECYCLE_BATCH_SOURCE,
                    actor=actor,
                )
            batch_id = str(batch.entity_id)
            ctx = replace(ctx, batch_id=batch_id)
            refusal = check_admission(workflow, configuration)
            payload: dict[str, Any] = {
                "enqueued_at": now.isoformat(),
                "requested_by": requested_by,
                "request_provenance": current_request_provenance(),
                "run_configuration_id": str(configuration.entity_id),
                "idempotency_key": idempotency_key,
            }
            if refusal is None:
                # The run opens through the one opener: `running` from kickoff to close, its own owner in the
                # same write. Its close is the task's.
                with acting_as(actor, batch_id=batch_id):
                    job_id = open_run(WorkflowJob, owner_job_id=SELF, **payload).run_id
            else:
                # Refused at the limit: one closed record that never opened and bound no revision.
                job_id = uuid.uuid7()
                summary = refusal.summary().replace("collector", "workflow")
                payload.update(
                    {
                        "started_at": now.isoformat(),
                        "owner_job_id": str(job_id),
                        "status": RunStatus.FAILED.value,
                        "finished_at": now.isoformat(),
                        "closed_by": ClosedBy.RUN.value,
                        "failure_kind": OVERLAP_REFUSED,
                        "failure": summary,
                        "conclusion": "failed",
                        "conclusion_reason": OVERLAP_REFUSED,
                        "report": core_report(
                            summary=summary,
                            diagnostics=[
                                (
                                    "warn",
                                    "a91d",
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
                created = _create_node_internal("workflow_job", payload, caller_context=ctx, entity_id=job_id)
                if not created.success:
                    raise RuntimeError(
                        f"run_workflow: WorkflowJob create failed: {[(e.code, e.message) for e in created.errors]}"
                    )
            job = cast("WorkflowJob", WorkflowJob.objects.get(entity_id=job_id))
            if refusal is not None:
                seal_workflow_batch(batch_id, str(job_id))
            else:
                # The workflow queue, so a waiting parent never holds a default-queue thread (Q69b).
                task_result = run_workflow_job.using(queue_name=serving.WORKFLOW_QUEUE).enqueue(
                    str(workflow.entity_id), str(job_id), batch_id
                )
                if task_result.id:
                    try:
                        with transaction.atomic():
                            _patch_node_internal(str(job_id), {"task_result_id": task_result.id}, caller_context=ctx)
                    except Exception:
                        logger.exception("[c2f7] workflow: could not record task_result_id on job %s", job_id)
    except Exception:
        if idempotency_key:
            with (
                acting_as(actor),
                authorized(CallerContext(user=actor), READ_CAPABILITY, operation="tap_cares.workflow.select"),
            ):
                existing = _job_for_key(configuration.entity_id, idempotency_key)
            if existing is not None:
                return existing
        raise
    with (
        acting_as(actor),
        authorized(CallerContext(user=actor), READ_CAPABILITY, operation="tap_cares.workflow.select"),
    ):
        job.refresh_from_db()
    return job
