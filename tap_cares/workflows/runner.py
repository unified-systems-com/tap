"""The workflow runner (req-tap-cares-workflow-nested-wait, req-tap-cares-workflow-status; tap#1894, PR 5b-2b).

The consumer of a workflow run: it dispatches the workflow's `act(ctx)` with a `WorkflowContext`, records every step
the context starts, waits for each to close, hands each step that did not complete to the workflow's
`on_step_failure`, and closes the parent. A parent never closes `complete` over a step that did not complete.

Built here, and tested from a hand-written `WorkflowJob` (the start call and the `WorkflowJob` schema wait for
Q498): the task body, the dispatch, the wait, the ancestry that refuses a cycle, and the parent's close.

The queue: this module defines the task; the enqueue that puts it on the workflow queue (`TAP_WORKFLOW_POOL`) belongs to
the start call, which is held. Nothing here enqueues.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, cast

from django.tasks import task

from tap_cares.runs import TERMINAL_RUN_STATUSES

logger = logging.getLogger(__name__)

__all__ = ["active_keys", "dispatching", "run_workflow_job", "wait_for_step", "POLL_SECONDS"]

#: How often the wait reads a step's status. A read cadence, not a limit: a step's own deadline and the mop-up decide its end.
POLL_SECONDS = 1.0

#: The workflow keys on the chain that is running now, outermost first. A workflow that starts a workflow with a key already
#: on this chain is a cycle, and it is refused (req-tap-cares-workflow-cycle).
_ACTIVE: ContextVar[tuple[str, ...]] = ContextVar("tap_cares_workflow_active_keys", default=())

_TERMINAL = frozenset(str(status.value) for status in TERMINAL_RUN_STATUSES)


def active_keys() -> tuple[str, ...]:
    """The workflow keys running on this chain now; empty outside a workflow's act."""
    return _ACTIVE.get()


@contextmanager
def dispatching(key: str) -> Iterator[None]:
    """Mark `key` as running on this chain for the block, so a cycle back to it is refused."""
    token = _ACTIVE.set(_ACTIVE.get() + (key,))
    try:
        yield
    finally:
        _ACTIVE.reset(token)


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


def _close_parent(run: Any, status: str, *, summary: str, failure: str = "") -> None:
    """Close the parent run through its handle, with a report core wrote alone (req-tap-cares-run-report)."""
    from tap_cares.run_report import core_report
    from tap_cares.runs import RunConclusion

    complete = status == "complete"
    run.close(
        status,
        conclusion=RunConclusion.COMPLETE.value if complete else RunConclusion.FAILED.value,
        conclusion_reason="" if complete else "step_failed",
        report=core_report(summary=summary),
        failure_kind="" if complete else "step_failed",
        failure=failure,
    )


@task()
def run_workflow_job(workflow_key: str, workflow_job_id: str) -> None:
    """Run one workflow: dispatch its `act` with a `WorkflowContext`, wait for its steps, and close the parent.

    A step that did not complete is handed to the workflow's `on_step_failure`, and the parent then closes `failed`. A
    parent closes `complete` only when every step it started completed.
    """
    from tap_auth.actors import WORKFLOW, acting_as, get_builtin_actor
    from tap_cares.models import WorkflowJob
    from tap_cares.run_lifecycle import attach_run
    from tap_cares.workflows.context import WorkflowContext
    from tap_cares.workflows.registry import workflow_registry

    job = WorkflowJob.all_objects.get(entity_id=workflow_job_id)
    run = attach_run(WorkflowJob, workflow_job_id)
    scope, _, bare = workflow_key.partition(":")
    cls = workflow_registry.get_optional(bare, scope=scope)
    if cls is None:
        _close_parent(run, "failed", summary=f"workflow {workflow_key!r} is not registered")
        return

    caller = _requester_context(job)
    ctx = WorkflowContext(workflow_cls=cls, parent_run_id=workflow_job_id, caller_context=caller)
    failure = ""
    with dispatching(workflow_key), acting_as(get_builtin_actor(WORKFLOW)):
        try:
            cls().act(ctx)
        except Exception as exc:  # the workflow's own code; the close below records the text
            failure = f"{type(exc).__name__}: {exc}"

    unfinished = [step for step in ctx.steps if step.status != "complete"]
    for step in unfinished:
        try:
            with dispatching(workflow_key), acting_as(get_builtin_actor(WORKFLOW)):
                cls().on_step_failure(step)
        except Exception as exc:
            failure = failure or f"on_step_failure for step {step.name!r}: {type(exc).__name__}: {exc}"

    if failure or unfinished:
        detail = failure or f"{len(unfinished)} step(s) did not complete"
        _close_parent(run, "failed", summary=f"workflow {workflow_key!r} failed: {detail}", failure=detail)
        return
    _close_parent(run, "complete", summary=f"workflow {workflow_key!r} completed {len(ctx.steps)} step(s)")
