"""The workflow runner (req-tap-cares-workflow-nested-wait, req-tap-cares-workflow-status; tap#1894, PR 5b-2b).

The consumer of a workflow run: it dispatches the workflow's `act(ctx)` with a `WorkflowContext` on one instance of
the workflow, and closes the parent. The context waits for each step and hands one that did not complete to that
instance's `on_step_failure` as soon as it has closed (`context.WorkflowContext._closed`). A parent never closes
`complete` over a step that did not complete: it closes `failed` with reason `step_not_complete`, and each step's
conclusion is a scope on the parent's report (spec, "Parent Ending").

A cycle is not refused (spec, Known Gaps), and the wait has no limit of its own: a step's deadline and the mop-up end it.

The queue: this module defines the task; the enqueue that puts it on the workflow queue (`TAP_WORKFLOW_POOL`) belongs to
the start call. Nothing here enqueues.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from django.tasks import task

from tap_cares.runs import TERMINAL_RUN_STATUSES

logger = logging.getLogger(__name__)

__all__ = ["run_workflow_job", "wait_for_step", "POLL_SECONDS", "STEP_NOT_COMPLETE"]

#: How often the wait reads a step's status. A read cadence, not a limit: a step's own deadline and the mop-up decide its end.
POLL_SECONDS = 1.0

#: Why a parent closed `failed` over a step that did not complete (spec, "Parent Ending").
STEP_NOT_COMPLETE = "step_not_complete"

_TERMINAL = frozenset(str(status.value) for status in TERMINAL_RUN_STATUSES)


def wait_for_step(
    model: Any,
    entity_id: Any,
    *,
    sleep: Callable[[float], None] = time.sleep,
    poll: float = POLL_SECONDS,
) -> str:
    """Block until the step's run row reaches a terminal status, then return that status.

    The parent does not continue until the step has closed (spec-tap-cares-workflow, "Starting A Step Run"). A
    missing row is an error, not a wait: a step the service admitted always has one.
    """
    while True:
        row = model.all_objects.filter(entity_id=entity_id).values("status").first()
        if row is None:
            raise LookupError(f"step run {entity_id} has no {model.__name__} row to wait on")
        if row["status"] in _TERMINAL:
            return str(row["status"])
        sleep(poll)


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
        if step.status != "complete":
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


@task()
def run_workflow_job(workflow_key: str, workflow_job_id: str) -> None:
    """Run one workflow: dispatch its `act` with a `WorkflowContext`, and close the parent.

    A parent closes `complete` only when its own code returned and every step it started completed. Over a step that
    did not complete it closes `failed` with `step_not_complete`; when its own code raised and no step failed, `error`.
    """
    from tap_auth.actors import WORKFLOW, acting_as, get_builtin_actor
    from tap_cares.models import WorkflowJob
    from tap_cares.run_lifecycle import attach_run
    from tap_cares.run_report import REASON_ERROR
    from tap_cares.workflows.context import WorkflowContext
    from tap_cares.workflows.registry import workflow_registry

    job = WorkflowJob.all_objects.get(entity_id=workflow_job_id)
    run = attach_run(WorkflowJob, workflow_job_id)
    scope, _, bare = workflow_key.partition(":")
    cls = workflow_registry.get_optional(bare, scope=scope)
    if cls is None:
        detail = f"workflow {workflow_key!r} is not registered"
        _close_parent(run, reason=REASON_ERROR, summary=detail, steps=[], failure=detail)
        return

    # One instance for the whole run: `act` and every `on_step_failure` call see the same `self`.
    ctx = WorkflowContext(workflow=cls(), parent_run_id=workflow_job_id, caller_context=_requester_context(job))
    failure = ""
    with acting_as(get_builtin_actor(WORKFLOW)):
        try:
            ctx.workflow.act(ctx)
        except Exception as exc:  # the workflow's own code; the close below records the text
            failure = f"{type(exc).__name__}: {exc}"

    unfinished = [step for step in ctx.steps if step.status != "complete"]
    if unfinished:
        names = ", ".join(repr(step.name) for step in unfinished)
        detail = failure or f"{len(unfinished)} step(s) did not complete: {names}"
        _close_parent(
            run,
            reason=STEP_NOT_COMPLETE,
            summary=f"workflow {workflow_key!r} failed: {detail}",
            steps=ctx.steps,
            failure=detail,
        )
    elif failure:
        _close_parent(
            run, reason=REASON_ERROR, summary=f"workflow {workflow_key!r} failed: {failure}", steps=ctx.steps, failure=failure
        )
    else:
        _close_parent(
            run, reason="", summary=f"workflow {workflow_key!r} completed {len(ctx.steps)} step(s)", steps=ctx.steps
        )
