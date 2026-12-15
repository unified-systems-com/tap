"""The admission gate for a workflow step's run (req-tap-cares-workflow-start, round 1 of tap#1958).

`run_collection` and `run_action` are public services. Their `@requires_capability` gate checks the
triggering actor's capability and nothing about a workflow: a caller presenting `tap_cares.workflow` as its
actor, or passing a `parent_run_id` or `step_name`, would start any registered step with no manifest,
version or requester check. So a step that belongs to a workflow may start only from `WorkflowContext.start_run`,
through this gate.

Mechanism: `start_run` opens an admission for exactly one call, with `admitted(...)`, naming the parent, the
step name, the kind and the full `scope:key`. The admission is a context variable, set for that call and reset
after it, so it cannot leak to a later call. The services call `require_admission` before any row is opened.
It refuses when the caller is the workflow actor, or the call carries a parent link, and there is no admission
for exactly that step, or the parent is not an existing workflow run.

Who checks the manifest: `start_run` is the only code that can open an admission, and it checks the manifest
before it does. The services cannot re-check the manifest, because a workflow run row stores no workflow key yet; the
runner (5b-2b) must store one so that the check can move down to the service. Tracked in the PR body.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

__all__ = ["Admission", "NotAdmitted", "admitted", "require_admission"]


class NotAdmitted(RuntimeError):
    """A step's run was called without the admission only `WorkflowContext.start_run` can give. Nothing was written."""


@dataclass(frozen=True)
class Admission:
    parent_run_id: str
    step_name: str
    kind: str
    key: str


@dataclass
class _Slot:
    """One admission and whether a service has accepted it yet. Accepted once, then spent."""

    admission: Admission
    spent: bool = False


_ADMITTED: ContextVar[_Slot | None] = ContextVar("tap_cares_workflow_admission", default=None)


@contextmanager
def admitted(admission: Admission) -> Iterator[None]:
    """Open exactly one admission for the enclosed call. Only `start_run` calls this."""
    token = _ADMITTED.set(_Slot(admission))
    try:
        yield
    finally:
        _ADMITTED.reset(token)


def _is_workflow_actor(caller_context: Any) -> bool:
    from tap_auth.actors import WORKFLOW, get_builtin_actor

    user = getattr(caller_context, "user", None)
    return user is not None and user == get_builtin_actor(WORKFLOW)


def require_admission(
    caller_context: Any,
    *,
    kind: str,
    key: str,
    parent_run_id: str,
    step_name: str,
) -> None:
    """Refuse a step run that is not the admitted call of `start_run`. Called by the services before any row is opened."""
    if not (_is_workflow_actor(caller_context) or parent_run_id or step_name):
        return  # an ordinary top-level run: the gate it already has is all it needs
    slot = _ADMITTED.get()
    wanted = Admission(parent_run_id=parent_run_id, step_name=step_name, kind=kind, key=key)
    if slot is None:
        raise NotAdmitted(
            "a workflow step starts only through WorkflowContext.start_run; a direct call "
            "as the workflow actor, or with a parent link, is refused"
        )
    if slot.spent:
        raise NotAdmitted("this admission was already accepted once; an admission is single-use")
    if slot.admission != wanted:
        raise NotAdmitted("the admission does not match this step (parent, name, kind or key)")
    from tap_cares.models import WorkflowJob

    if not WorkflowJob.all_objects.filter(entity_id=parent_run_id).exists():
        raise NotAdmitted(f"parent run {parent_run_id} is not an existing workflow run")
    slot.spent = True  # consumed by this acceptance: a second acceptance of the same admission is refused
