"""The workflow context and its start call: `ctx.start_run` (req-tap-cares-workflow-start, PR 5b-2a).

A workflow's `act(ctx)` starts steps through `ctx.start_run(name=, kind=, key=, configuration=)`. This module
runs the checks the spec names, in order, before any row is created, and then starts the step as its own run
with its parent link (`parent_run_id`, `step_name`), and waits for it to close (PR 5b-2b, `runner.wait_for_step`). A
step that did not complete (`runner.step_completed`: anything but closed `complete` and concluded `complete`) is handed to the workflow's own `on_step_failure`, once, as soon as it has closed
and before `start_run` returns, on the instance whose `act` is running (req-tap-cares-workflow-declaration, Q70). The
kinds this slice starts are `collector` and `action`; an `emitter` or a nested `workflow` is refused until its own
slice lands. A cycle is not refused (spec, Known Gaps): a nested `workflow` step is not started at all yet.

Manifest keys are full registry keys, `scope:key` (atc2's concurrence, not a George ruling: explicit, no guessing,
Q85c). A bare key is refused at the start, and at registration.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, cast

from django.core.exceptions import ImproperlyConfigured

from tap_cares.workflows.runner import step_completed, wait_for_step

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Step:
    """One step a workflow started: its name, kind and key, its run id, and the final status and conclusion the
    wait read (status `refused`, with no conclusion, for a start the service recorded as refused; status `unknown`
    for a step whose wait raised before its outcome was read)."""

    name: str
    kind: str
    key: str
    run_id: str
    status: str
    conclusion: str = ""

    @property
    def completed(self) -> bool:
        """Whether the step did what it was asked (`runner.step_completed`, the one statement of the rule)."""
        return step_completed(self.status, self.conclusion)


__all__ = ["StartRefused", "Step", "WorkflowContext", "STEP_KINDS_5B2A"]

#: The status of a step whose wait raised: admitted, outcome not read. Held on the in-memory `Step` only, never on a row.
STEP_OUTCOME_UNKNOWN = "unknown"

#: The step kinds this slice starts. Emitter and nested workflow are refused here, by name.
STEP_KINDS_5B2A = ("collector", "action")

#: The authored version constant each kind's class declares (the range of a manifest entry is checked against it).
_VERSION_ATTR = {"collector": "COLLECTOR_VERSION", "action": "ACTION_VERSION"}

#: The run capability a step of each kind needs (Q69a: the workflow's actor and the requester must both hold it).
_RUN_CAPABILITY = {"collector": "cares.run_collectors", "action": "cares.run_actions"}


def _parent_exists(parent_run_id: str) -> bool:
    """Whether the parent is a workflow run that is still running.

    A parent the mop-up closed while it waited on a step (abandoned at its deadline) starts nothing more when the
    wait returns: its code may still be executing, and its run is over.
    """
    from django.core.exceptions import ValidationError

    from tap_cares.models import WorkflowJob
    from tap_cares.runs import RunStatus

    try:
        return WorkflowJob.all_objects.filter(entity_id=parent_run_id, status=RunStatus.RUNNING.value).exists()
    except (ValueError, TypeError, ValidationError):
        # A malformed id (not a UUID) is not a parent: refused as StartRefused, not raised out of the start.
        return False


def _holds(caller_context: Any, capability: str) -> bool:
    """Whether a caller context holds the capability: the non-raising predicate, so a refusal names the check."""
    from tap_auth.policy import can

    return bool(can(caller_context, capability))


class StartRefused(ImproperlyConfigured):
    """A start the checks refuse. Raised before any row is created, naming the check that failed."""


def _split_key(key: str) -> tuple[str, str]:
    scope, sep, bare = key.partition(":")
    if not sep or not scope or not bare:
        raise StartRefused(f"key {key!r} is not a full registry key (scope:key); a bare key is refused")
    return scope, bare


def _registry_for(kind: str) -> Any:
    from tap_cares.registry import action_registry, collector_registry

    return {"collector": collector_registry, "action": action_registry}[kind]


def _entry_for(manifest: frozenset[tuple[str, str, tuple[int, int]]], kind: str, key: str) -> tuple[int, int] | None:
    for entry_kind, entry_key, version_range in manifest:
        if entry_kind == kind and entry_key == key:
            return version_range
    return None


def _target_version(cls: type[Any], kind: str) -> int:
    value: object = getattr(cls, _VERSION_ATTR[kind], None)
    if isinstance(value, bool) or not isinstance(value, int):
        raise StartRefused(f"{cls.__name__} declares no integer {_VERSION_ATTR[kind]}")
    return int(value)


class WorkflowContext:
    """The context a workflow's `act` receives. One per parent run; its `start_run` is the only way to start a step.

    `workflow` is the one instance whose `act` this run dispatches. Its `on_step_failure` is called on that same
    instance, so what `act` kept on `self` is there when a step fails.
    """

    def __init__(
        self,
        *,
        workflow: Any,  # noqa: ANN401 - the workflow instance
        parent_run_id: uuid.UUID | str,
        settings: Mapping[str, Any],
        caller_context: Any = None,  # noqa: ANN401
    ) -> None:
        self.workflow = workflow
        self.workflow_cls = type(workflow)
        #: The settings of the run configuration revision this run pinned, read-only. A workflow keeps the run
        #: configuration ids of its steps here and passes each to `start_run` itself: a step never inherits
        #: (Q498; atc2's reading of "it will also need to define configurations for the components that it calls").
        self.settings: Mapping[str, Any] = MappingProxyType(dict(settings))
        self.parent_run_id = str(parent_run_id)
        self.caller_context = caller_context
        #: Every step this context started, in start order; the runner reads each one's final status from here.
        self.steps: list[Step] = []

    def start_run(self, *, name: str, kind: str, key: str, configuration: Any) -> Any:  # noqa: ANN401 - the job row
        """Start one step as its own run, wait for it to close, and return its run row (req-tap-cares-workflow-nested-wait).

        The parent does not continue until the step has closed. The returned row carries the step's final status. The
        step is recorded on `self.steps` for the parent's close, and one that did not complete is handed to the
        workflow's `on_step_failure` before this returns.
        """
        # 0. The parent is an existing workflow run row, still running (the services check the same).
        if not _parent_exists(self.parent_run_id):
            raise StartRefused(f"parent run {self.parent_run_id} is not an existing workflow run that is still running")
        # 1. The name: required and non-empty. No length cap (no cap without George's ok; the column is unbounded).
        if not isinstance(name, str) or not name:
            raise StartRefused("name is required, and must be a non-empty string")
        # 2. The configuration is named explicitly, never inherited.
        if configuration is None or configuration == "":
            raise StartRefused("configuration is required and is never inherited from the parent")
        # 3. The kind: one of the kinds this slice starts.
        if kind not in STEP_KINDS_5B2A:
            raise StartRefused(f"kind {kind!r} is not started by this slice; collector and action are")
        # 4. The key: a full registry key, and in the manifest with its declared range.
        scope, bare = _split_key(key)
        version_range = _entry_for(self.workflow_cls.MANIFEST, kind, key)
        if version_range is None:
            raise StartRefused(f"{kind} {key!r} is not in the manifest of {self.workflow_cls.__name__}")
        # 5. The target is registered, and its declared version is inside the manifest's range (Q71).
        target = _registry_for(kind).get_optional(bare, scope=scope)
        if target is None:
            raise StartRefused(f"{kind} {key!r} is in the manifest but not registered")
        version = _target_version(target, kind)
        low, high = version_range
        if not (low <= version <= high):
            raise StartRefused(
                f"{kind} {key!r} declares version {version}, outside the manifest range {low}..{high}"
            )
        # 6. Authority (Q69a): the workflow's own actor, and the requester, must both hold the kind's run capability.
        self._refuse_unless_authorized(kind)
        # 7. The name is unused under this parent, across the job tables that hold step rows (the uniqueness read).
        self._refuse_duplicate_name(name)
        # 8. Start it through the existing service, inside this call's admission only. The log line is written after the
        #    service admits and returns the job (round 1): a refusal in the service logs no start.
        from tap_cares.workflows.admission import Admission, _admitted

        admission = Admission(parent_run_id=self.parent_run_id, step_name=name, kind=kind, key=key)
        with _admitted(admission):
            job = self._start(kind=kind, key=key, target=target, name=name, configuration=configuration)
        # Round 2: log only a run the service opened. A recorded refusal (overlap, or import workers) is a row with
        # refusal_reason set and no run behind it; it gets no start line.
        if getattr(job, "refusal_reason", ""):
            self._closed(Step(name=name, kind=kind, key=key, run_id=str(job.entity_id), status="refused"))
            return job
        logger.info(
            "[7a31] workflow step started: parent=%s step=%s kind=%s key=%s run=%s",
            self.parent_run_id, name, kind, key, getattr(job, "entity_id", ""),
        )
        # 9. The wait: the parent does not continue until the step has closed (req-tap-cares-workflow-nested-wait).
        from tap_cares.models import ActionJob, CollectionJob

        model = CollectionJob if kind == "collector" else ActionJob
        run_id = str(job.entity_id)
        try:
            status, conclusion = wait_for_step(model, job.entity_id)
        except Exception:
            # The step was admitted and its outcome could not be read. It is counted before the error leaves this
            # call, as a step that did not complete, so a workflow that catches the error and goes on still cannot
            # close `complete` over it (req-tap-cares-workflow-status).
            self._closed(Step(name=name, kind=kind, key=key, run_id=run_id, status=STEP_OUTCOME_UNKNOWN))
            raise
        self._closed(
            Step(name=name, kind=kind, key=key, run_id=str(job.entity_id), status=status, conclusion=conclusion)
        )
        return model.all_objects.get(entity_id=job.entity_id)

    def _closed(self, step: Step) -> None:
        """Record a step that has closed, and hand one that did not complete to the workflow's `on_step_failure`.

        Called once per step, after it has closed (req-tap-cares-workflow-declaration). What `on_step_failure` raises
        is the workflow's own error: it leaves `start_run` into `act`, like any other error of the workflow's code.
        """
        self.steps.append(step)
        if not step.completed:
            self.workflow.on_step_failure(step)

    def _refuse_unless_authorized(self, kind: str) -> None:
        """Q69a: the workflow's actor and the requester both hold the run capability for the kind, or it is refused."""
        from tap_auth.actors import WORKFLOW, get_builtin_actor
        from tap_grid.caller_context import CallerContext

        capability = _RUN_CAPABILITY[kind]
        workflow_actor = get_builtin_actor(WORKFLOW)
        if not _holds(CallerContext(user=workflow_actor), capability):
            raise StartRefused(f"the workflow's actor does not hold {capability}, so no {kind} step starts")
        if self.caller_context is None or not _holds(self.caller_context, capability):
            raise StartRefused(f"the requester does not hold {capability}, so no {kind} step starts")

    def _refuse_duplicate_name(self, name: str) -> None:
        from tap_cares.models import ActionJob, CollectionJob

        for model in (CollectionJob, ActionJob):
            if cast("Any", model).all_objects.filter(parent_run_id=self.parent_run_id, step_name=name).exists():
                raise StartRefused(f"a step named {name!r} already exists under this parent run")

    def _start(self, *, kind: str, key: str, target: Any, name: str, configuration: Any) -> Any:
        from tap_cares.services import run_collection
        from tap_cares.services.action import run_action

        if kind == "collector":
            from tap_cares.models import Collector

            collector = Collector.objects.get(collector_registry=key)
            return run_collection(
                collector,
                run_configuration=configuration,
                caller_context=self.caller_context,
                parent_run_id=self.parent_run_id,
                step_name=name,
            )
        from tap_cares.models import Action

        action = Action.objects.get(action_registry=key)
        return run_action(
            action,
            run_configuration=configuration,
            caller_context=self.caller_context,
            parent_run_id=self.parent_run_id,
            step_name=name,
        )
