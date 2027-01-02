"""The workflow runner (req-tap-cares-workflow-nested-wait, req-tap-cares-workflow-status; tap#1894, PR 5b-2b).

The consumer of a workflow run: the task `run_workflow` enqueues on the workflow queue. It verifies its payload,
claims the start, pins the run's configuration revision, dispatches the workflow's `act(ctx)` with a
`WorkflowContext` on one instance of the workflow, closes the parent, and seals the run's lifecycle batch. The
context waits for each step and hands one that did not complete to that instance's `on_step_failure` as soon as it
has closed (`context.WorkflowContext._closed`). A parent never closes `complete` over a step that did not complete:
it closes `failed` with reason `step_not_complete`, and each step's conclusion is a scope on the parent's report
(spec, "Parent Ending").

A cycle is not refused (spec, Known Gaps), and the wait has no limit of its own: a step's deadline and the mop-up
end it. A workflow run has no self-test phase and its code is handed no secret envelope in this version (spec,
Known Gaps): each step runs under its own configuration and its own envelope.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, cast

from django.db import transaction
from django.tasks import task

from tap_cares.models import WorkflowJob
from tap_cares.run_provenance import carries_request_provenance
from tap_cares.runs import TERMINAL_RUN_STATUSES

logger = logging.getLogger(__name__)

__all__ = [
    "LIFECYCLE_BATCH_SOURCE",
    "POLL_SECONDS",
    "STEP_NOT_COMPLETE",
    "run_workflow_job",
    "seal_closed_workflow_batches",
    "seal_workflow_batch",
    "step_completed",
    "wait_for_step",
]

#: The source of a workflow run's lifecycle batch: the run's own bookkeeping and nothing else.
LIFECYCLE_BATCH_SOURCE = "tap_cares.workflow"

#: How often the wait reads a step's status. A read cadence, not a limit: a step's own deadline and the mop-up decide its end.
POLL_SECONDS = 1.0

#: Why a parent closed `failed` over a step that did not complete (spec, "Parent Ending").
STEP_NOT_COMPLETE = "step_not_complete"

_TERMINAL = frozenset(str(status.value) for status in TERMINAL_RUN_STATUSES)


def step_completed(status: str, conclusion: str) -> bool:
    """Whether a closed step did what it was asked: the one place this rule is stated.

    Only a step that closed `complete` and concluded `complete` counts (atc2's reading of Q497d, 2027-01-01, the
    definition run-configuration status uses: req-tap-cares-run-conclusion-9, `status = complete` never means "did
    what it was asked"). A step that concluded `partial` or `failed`, closed `failed` or `abandoned`, was refused, or
    whose outcome could not be read (`unknown`), did not complete: it is handed to `on_step_failure` and the parent closes `step_not_complete`.
    """
    from tap_cares.runs import RunConclusion, RunStatus

    return status == RunStatus.COMPLETE.value and conclusion == RunConclusion.COMPLETE.value


def wait_for_step(
    model: Any,
    entity_id: Any,
    *,
    sleep: Callable[[float], None] = time.sleep,
    poll: float = POLL_SECONDS,
) -> tuple[str, str]:
    """Block until the step's run row reaches a terminal status, then return that status and its conclusion.

    The parent does not continue until the step has closed (spec-tap-cares-workflow, "Starting A Step Run"). A
    missing row is an error, not a wait: a step the service admitted always has one.
    """
    while True:
        row = model.all_objects.filter(entity_id=entity_id).values("status", "conclusion").first()
        if row is None:
            raise LookupError(f"step run {entity_id} has no {model.__name__} row to wait on")
        if row["status"] in _TERMINAL:
            return str(row["status"]), str(row.get("conclusion") or "")
        sleep(poll)


# ---------------------------------------------------------------------------
# The run's own records
# ---------------------------------------------------------------------------


def _workflow_actor() -> Any:
    from tap_auth.actors import WORKFLOW, get_builtin_actor

    return get_builtin_actor(WORKFLOW)


def _authorized(capability: str, operation: str) -> Any:
    """The service scope for the task body's own reads and records, as the workflow actor."""
    from tap_auth.enforcement import authorized
    from tap_grid.caller_context import CallerContext

    return authorized(CallerContext(user=_workflow_actor()), capability, operation=operation)


def lifecycle_batch_id_of(job_entity_id: Any) -> str:
    """The id of the batch the job was created in, its lifecycle batch; "" when none is recorded.

    Read from the job's own history, as an action job's is: the row its creation wrote names the batch that wrote
    it, and no later write changes that row.
    """

    created = (
        WorkflowJob.history.model.objects.filter(entity_id=job_entity_id, history_type="+")
        .order_by("history_id")
        .values_list("batch_id", flat=True)
        .first()
    )
    return str(created or "")


def workflow_of(run_configuration_id: Any) -> Any:
    """The `Workflow` node the configuration CONFIGURES, or None.

    This is how a run is tied to its workflow while `HAS_WORKFLOW_JOB` is deferred (Q127): the run names its
    configuration, and the configuration's one live `CONFIGURES` edge names the node.
    """
    from tap_cares.models import Workflow
    from tap_grid.models import Edge

    if not run_configuration_id:
        return None
    target = (
        Edge.objects.filter(  # type: ignore[misc]  # django-stubs types the manager as the history one
            from_entity_id=run_configuration_id, edge_type="CONFIGURES", entity__deleted_at__isnull=True
        )
        .values_list("to_entity_id", flat=True)
        .first()
    )
    return Workflow.objects.filter(entity_id=target).first() if target else None


def _verified(workflow_entity_id: str, job_entity_id: str, batch_entity_id: str) -> bool:
    """Whether `run_workflow` wrote this job on this lifecycle batch, for the named workflow.

    The job's configuration must not configure a different workflow: a payload naming another workflow's node
    runs nothing and writes nothing. A configuration with no live `CONFIGURES` edge left (retired since the
    start) is not judged here: that run ends `misconfigured` at its snapshot (`take_snapshot`,
    req-tap-cares-workflow-entry-7), not left queued for the mop-up to abandon.
    """
    from django.core.exceptions import ValidationError

    from tap_cares.models import Workflow
    from tap_grid.models import Batch

    batch = cast("Any", Batch.objects.filter(entity_id=batch_entity_id).first()) if batch_entity_id else None
    job = cast("Any", WorkflowJob.objects.filter(entity_id=job_entity_id).first())
    if batch is None or job is None or batch.source != LIFECYCLE_BATCH_SOURCE:
        return False
    if lifecycle_batch_id_of(job_entity_id) != str(batch_entity_id):
        return False
    configured = workflow_of(job.run_configuration_id)
    if configured is not None and str(configured.entity_id) != str(workflow_entity_id):
        return False
    try:
        return bool(Workflow.objects.filter(entity_id=workflow_entity_id).exists())
    except (ValueError, TypeError, ValidationError):
        return False


def seal_workflow_batch(batch_entity_id: str, job_entity_id: str) -> None:
    """Close the run's lifecycle batch once the job concluded `complete`, fail it once it ended any other way,
    and leave it open while the job is running. Only the batch the job was created in is sealed."""
    from tap_auth.actors import acting_as
    from tap_auth.capabilities import WRITE_CAPABILITY
    from tap_cares.runs import RunConclusion, RunStatus
    from tap_grid.batch import close_batch, fail_batch
    from tap_grid.models import Batch, BatchStatus

    if not batch_entity_id:
        return
    try:
        batch = cast("Any", Batch.objects.filter(entity_id=batch_entity_id).first())
        job = cast("Any", WorkflowJob.objects.filter(entity_id=job_entity_id).first())
        if batch is None or job is None or batch.status != BatchStatus.OPEN or batch.source != LIFECYCLE_BATCH_SOURCE:
            return
        created_in = lifecycle_batch_id_of(job_entity_id)
        if created_in != str(batch_entity_id):
            logger.error(
                "[5d1e] workflow: seal refused: batch %s is not the lifecycle batch of job %s, which was created in "
                "%s; the batch is left as it is",
                batch_entity_id,
                job_entity_id,
                created_in or "no recorded batch",
            )
            return
        if job.status == RunStatus.RUNNING.value:
            return
        with acting_as(_workflow_actor()), _authorized(WRITE_CAPABILITY, "tap_cares.workflow.seal"):
            # Keyed on the conclusion, not the status (req-tap-cares-run-conclusion-9).
            if job.status == RunStatus.COMPLETE.value and job.conclusion == RunConclusion.COMPLETE.value:
                close_batch(batch)
            else:
                fail_batch(
                    batch, f"Workflow run {job.status} / {job.conclusion}: {job.conclusion_reason or job.failure_kind}"
                )
    except Exception:
        logger.exception("[b07c] workflow: could not seal lifecycle batch %s; it stays open", batch_entity_id)


def seal_closed_workflow_batches() -> list[str]:
    """Seal each open workflow lifecycle batch whose job is closed and has no execution left to seal it.

    The mop-up's sweep, as an action's is (`tap_cares.action_run.seal_closed_action_batches`). The seal belongs to
    the execution that claimed the job's start, and two endings leave none: a job abandoned while it was still
    queued, and a job whose worker died after closing it and before its seal. A job whose task is still executing
    is left to that execution. A batch no job was created in is left alone: it is a start being admitted. One with
    more than one job is logged and left as it is. Returns the ids sealed.
    """
    from tap_auth.actors import acting_as
    from tap_auth.capabilities import READ_CAPABILITY
    from tap_cares.run_record import task_still_executing
    from tap_cares.runs import RunStatus
    from tap_grid.models import Batch, BatchStatus

    unsealed: list[tuple[str, str]] = []
    with acting_as(_workflow_actor()), _authorized(READ_CAPABILITY, "tap_cares.workflow.seal"):
        open_ids = Batch.objects.filter(source=LIFECYCLE_BATCH_SOURCE, status=BatchStatus.OPEN).values_list(
            "entity_id", flat=True
        )
        for batch_id in [str(entity_id) for entity_id in open_ids]:
            created = WorkflowJob.history.model.objects.filter(batch_id=batch_id, history_type="+")
            job_ids = sorted({str(entity_id) for entity_id in created.values_list("entity_id", flat=True)})
            if not job_ids:
                continue
            if len(job_ids) > 1:
                logger.error(
                    "[a4d9] workflow: lifecycle batch %s created %d workflow jobs (%s), not one; it is left open",
                    batch_id,
                    len(job_ids),
                    ", ".join(job_ids),
                )
                continue
            job = cast("Any", WorkflowJob.objects.filter(entity_id=job_ids[0]).first())
            if job is None or job.status == RunStatus.RUNNING.value:
                continue
            if job.task_started_at is not None and task_still_executing(job):
                continue
            unsealed.append((batch_id, job_ids[0]))
    sealed: list[str] = []
    for batch_id, job_id in unsealed:
        seal_workflow_batch(batch_id, job_id)
    if unsealed:
        with acting_as(_workflow_actor()), _authorized(READ_CAPABILITY, "tap_cares.workflow.seal"):
            still_open = {
                str(entity_id)
                for entity_id in Batch.objects.filter(
                    entity_id__in=[b for b, _ in unsealed], status=BatchStatus.OPEN
                ).values_list("entity_id", flat=True)
            }
        sealed = [batch_id for batch_id, _ in unsealed if batch_id not in still_open]
    return sealed


def _patch(job_id: str, fields: dict[str, Any]) -> None:
    from tap_grid.services import _patch_node_internal

    result = _patch_node_internal(  # TAP-AUTHZ-COV: the workflow task body, bound to the tap_cares.workflow program actor on the run's verified lifecycle batch; run_workflow authorized the trigger
        job_id, fields
    )
    if not result.success:
        raise RuntimeError(f"workflow job {job_id} write failed: {[(e.code, e.message) for e in result.errors]}")


def _write_if_running(job_id: str, fields: dict[str, Any], phase: str) -> bool:
    """Write `fields` under the job's row lock, only while it is still `running`; whether it was."""
    from tap_cares.runs import RunStatus

    with transaction.atomic():
        job = cast("Any", WorkflowJob.objects.select_for_update().get(entity_id=job_id))
        if job.status != RunStatus.RUNNING.value:
            logger.warning("[2c4f] workflow job %s was closed %s %s; nothing more is run", job_id, job.status, phase)
            return False
        if fields:
            _patch(job_id, fields)
    return True


class _Claimed:
    """What the claim hands the run: the rows it read and the class it resolved, or why it did not."""

    __slots__ = ("cls", "job", "unloaded", "workflow")

    def __init__(self, workflow: Any, job: Any) -> None:
        self.workflow = workflow
        self.job = job
        self.cls: Any = None
        self.unloaded = ""


def _started_elsewhere(job_id: str) -> bool:

    return bool(WorkflowJob.objects.filter(entity_id=job_id, task_started_at__isnull=False).exists())


def _claim_start(workflow_entity_id: str, job_id: str) -> _Claimed | None:
    """Claim the task's start under the job's row lock; None when there is nothing to run.

    The queue can hand one task to a second worker: the first claim wins and writes `task_started_at`,
    `deadline_at` (task start + `DEADLINE`, so time spent in the queue does not count) and the code identity, in
    one write. A class that does not load leaves the deadline and the identity unwritten, and the run then ends
    `misconfigured`.
    """
    from tap.secret_masker import safe_exception_text
    from tap_cares.models import Workflow
    from tap_cares.run_record import code_identity
    from tap_cares.runs import RunStatus
    from tap_cares.workflows.registry import workflow_registry

    workflow = cast("Any", Workflow.objects.get(entity_id=workflow_entity_id))
    cls: Any = None
    unloaded = ""
    try:
        cls = workflow_registry.get(workflow.workflow_registry)
    except Exception as exc:
        unloaded = safe_exception_text(exc)
    started = datetime.now(UTC)
    with transaction.atomic():
        job = cast("Any", WorkflowJob.objects.select_for_update().get(entity_id=job_id))
        if job.status != RunStatus.RUNNING.value:
            logger.warning("[9a60] workflow job %s is %s before its task started; nothing to run", job_id, job.status)
            return None
        if job.task_started_at is not None:
            logger.warning(
                "[e3b8] workflow job %s already started at %s in another execution; not run again",
                job_id,
                job.task_started_at.isoformat(),
            )
            return None
        claimed = _Claimed(workflow, job)
        claimed.cls, claimed.unloaded = cls, unloaded
        fields: dict[str, Any] = {"task_started_at": started.isoformat()}
        if cls is not None:
            fields.update(
                {
                    "deadline_at": (started + cls.DEADLINE).isoformat(),
                    **code_identity(cls, workflow.workflow_registry, version_attr="WORKFLOW_VERSION"),
                }
            )
        _patch(job_id, fields)
    return claimed


def _requester_context(job: Any) -> Any:
    """The requester of the parent run, as a caller context, the way the action path reads `requested_by` (Q69a)."""
    from django.contrib.auth import get_user_model

    from tap_auth.errors import MissingActor
    from tap_grid.caller_context import CallerContext

    user_id = job.requested_by
    if not isinstance(user_id, int) or isinstance(user_id, bool):
        raise MissingActor("a workflow run needs a named requester (requested_by); refused before any step starts")
    user = get_user_model().objects.filter(pk=user_id).first()
    if user is None:
        raise MissingActor(f"the workflow run's requester {user_id} does not exist; refused before any step starts")
    return CallerContext(user=user)


def _step_scopes(steps: list[Any]) -> list[dict[str, Any]]:
    """Each step's conclusion, as a scope of the parent's report (req-tap-cares-workflow-status)."""
    from tap_cares.run_report import REASON_SCOPE_FAILED

    scopes: list[dict[str, Any]] = []
    for step in steps:
        scope: dict[str, Any] = {"kind": "step", "key": step.name, "status": "complete"}
        if not step.completed:
            scope.update({"status": "failed", "reason": REASON_SCOPE_FAILED})
        scopes.append(scope)
    return scopes


def _close_parent(run: Any, *, reason: str, summary: str, steps: list[Any], failure: str = "") -> None:
    """Close the parent run through its handle, with a report core wrote alone (req-tap-cares-run-report).

    `reason` is empty for a parent that completed, and otherwise why it failed.
    """
    from tap_cares.run_report import core_report
    from tap_cares.runs import RunConclusion, RunStatus

    run.close(
        RunStatus.FAILED.value if reason else RunStatus.COMPLETE.value,
        conclusion=RunConclusion.FAILED.value if reason else RunConclusion.COMPLETE.value,
        conclusion_reason=reason,
        report=core_report(summary=summary, scopes=_step_scopes(steps)),
        failure_kind=reason,
        failure=failure,
    )


# ---------------------------------------------------------------------------
# The task
# ---------------------------------------------------------------------------


@task()
@carries_request_provenance(WorkflowJob, "workflow_job_entity_id")
def run_workflow_job(workflow_entity_id: str, workflow_job_entity_id: str, lifecycle_batch_entity_id: str) -> None:
    """Execute one workflow run as the `tap_cares.workflow` program actor.

    Enqueued only by `run_workflow` (tap_cares/services/workflow.py), on the workflow queue, with JSON-safe ids. The
    task refuses a job it did not create: the payload must name a job created in the named lifecycle batch, which
    must be the workflow runtime's own, and whose configuration configures the named workflow. A payload that does
    not verify runs nothing and writes nothing.
    """
    from tap_auth.actors import acting_as
    from tap_auth.capabilities import READ_CAPABILITY
    from tap_cares.run_lifecycle import attach_run

    actor = _workflow_actor()
    with acting_as(actor), _authorized(READ_CAPABILITY, "tap_cares.workflow.verify"):
        verified = _verified(workflow_entity_id, workflow_job_entity_id, lifecycle_batch_entity_id)
    if not verified:
        logger.error(
            "[6f2d] workflow: job %s is not a job run_workflow created for workflow %s on lifecycle batch %s; "
            "nothing was run",
            workflow_job_entity_id,
            workflow_entity_id,
            lifecycle_batch_entity_id,
        )
        return
    claimed: _Claimed | None = None
    try:
        # The run's own records (the claim, the pin, the close) ride its lifecycle batch.
        with acting_as(actor, batch_id=lifecycle_batch_entity_id):
            claimed = _claim_start(workflow_entity_id, workflow_job_entity_id)
            if claimed is not None:
                with attach_run(WorkflowJob, workflow_job_entity_id) as run:
                    _run_workflow_job(run, lifecycle_batch_entity_id, claimed)
    finally:
        # The seal belongs to the execution that claimed the start; a job no execution ever started is sealed
        # here, since nothing else will (as an action's is).
        if claimed is not None or not _started_elsewhere(workflow_job_entity_id):
            seal_workflow_batch(lifecycle_batch_entity_id, workflow_job_entity_id)


def _run_workflow_job(run: Any, batch_id: str, claimed: _Claimed) -> None:
    """The claimed run, inside its handle's block: every ending goes through `run`'s conditional close."""
    from tap.secret_masker import safe_exception_text
    from tap_auth.actors import acting_as
    from tap_cares.run_record import take_snapshot
    from tap_cares.run_report import REASON_ERROR, REASON_MISCONFIGURED, misconfigured_report
    from tap_cares.runs import RunConclusion, RunStatus
    from tap_cares.workflows.context import WorkflowContext

    workflow, job, cls = claimed.workflow, claimed.job, claimed.cls
    job_id = str(run.run_id)
    key = workflow.workflow_registry

    def misconfigured(summary: str, code: str, message: str, site: str) -> None:
        run.close(
            RunStatus.FAILED.value,
            conclusion=RunConclusion.FAILED.value,
            conclusion_reason=REASON_MISCONFIGURED,
            report=misconfigured_report(summary=summary, code=code, message=message, site=site),
            failure_kind=REASON_MISCONFIGURED,
            failure=summary,
        )

    # 1. The class this worker could not load.
    if cls is None:
        misconfigured(claimed.unloaded, "RUNNER_UNAVAILABLE", "The workflow's class is not loaded in this worker.", "4c1a")
        return

    # 2. The configuration revision, read under its row lock and released before any workflow code, and the
    #    requester whose authority each step start is checked against (Q69a).
    refused = ""
    snapshot: Any = None
    requester: Any = None
    try:
        if job.run_configuration_id is None:
            raise RuntimeError(
                f"workflow job {job_id} names no run configuration; every run has one (req-tap-cares-runconfig-selection-2)"
            )
        snapshot = take_snapshot(job.run_configuration_id, workflow)
        requester = _requester_context(job)
    except Exception as exc:
        refused = safe_exception_text(exc)
    if refused or snapshot is None:
        misconfigured(
            refused,
            "RUN_CONFIGURATION_INVALID",
            "The run's configuration or requester was refused before the workflow was constructed.",
            "d7e5",
        )
        return
    pinned = {
        "run_configuration_history_id": snapshot.history_id,
        "run_configuration_version": snapshot.version,
    }
    if not _write_if_running(job_id, pinned, "while its configuration was read"):
        return

    # 3. The workflow's work. One instance for the whole run: `act` and every `on_step_failure` call see the
    #    same `self`. Its code runs as the workflow actor with no batch bound: a workflow writes nothing of its
    #    own to the grid, and each step's service opens that step's own lifecycle batch.
    ctx = WorkflowContext(
        workflow=cls(), parent_run_id=job_id, caller_context=requester, settings=snapshot.settings
    )
    failure = ""
    with acting_as(_workflow_actor()):
        try:
            ctx.workflow.act(ctx)
        except Exception as exc:  # the workflow's own code; the close below records the text
            failure = safe_exception_text(exc)

    # 4. The close, back on the lifecycle batch this function was entered with.
    unfinished = [step for step in ctx.steps if not step.completed]
    if unfinished:
        names = ", ".join(repr(step.name) for step in unfinished)
        detail = failure or f"{len(unfinished)} step(s) did not complete: {names}"
        _close_parent(
            run,
            reason=STEP_NOT_COMPLETE,
            summary=f"workflow {key!r} failed: {detail}",
            steps=ctx.steps,
            failure=detail,
        )
    elif failure:
        _close_parent(run, reason=REASON_ERROR, summary=f"workflow {key!r} failed: {failure}", steps=ctx.steps, failure=failure)
    else:
        _close_parent(run, reason="", summary=f"workflow {key!r} completed {len(ctx.steps)} step(s)", steps=ctx.steps)
