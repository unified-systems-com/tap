"""The workflow declaration checks, owned by the workflow kind (tap_cares/workflows).

This is a copy of the action declaration checks, not an import of them. Workflows and actions
stay independent: a change to an action's checks does not change a workflow's, and the reverse
holds too (spec-tap-cares-workflow, "A Separate Kind").
"""

from __future__ import annotations

import inspect
from datetime import timedelta

from tap_cares.workflows.base import WorkflowBase

STEP_KINDS = frozenset({"collector", "emitter", "action", "workflow"})


def _is_int(value: object) -> bool:
    return type(value) is int


def _version_range_problems(entry: tuple[object, ...]) -> list[str]:
    if len(entry) != 3:
        return [f"manifest entry {entry!r} must be (kind, key, (min, max))"]
    kind, key, version_range = entry
    problems: list[str] = []
    if kind not in STEP_KINDS:
        problems.append(f"manifest entry {key!r} names kind {kind!r}; it must be one of {sorted(STEP_KINDS)}")
    if not isinstance(key, str) or not key:
        problems.append(f"manifest entry {entry!r} needs a non-empty string key")
    if not (isinstance(version_range, tuple) and len(version_range) == 2):
        problems.append(f"manifest entry {key!r} has no required version range; state (min, max), no default (Q85c)")
    else:
        low, high = version_range
        if not (_is_int(low) and _is_int(high)) or low < 1 or high < low:
            problems.append(
                f"manifest entry {key!r} has version range {version_range!r}; it must be two integers, "
                "1 or more, with min <= max"
            )
    return problems


def workflow_class_problems(cls: type) -> list[str]:
    """Every reason registration refuses ``cls`` as a workflow, each named (no inference from silence)."""
    if not (isinstance(cls, type) and issubclass(cls, WorkflowBase)):
        return [f"{cls!r} must be a subclass of WorkflowBase"]
    problems: list[str] = []
    if inspect.isabstract(cls):
        missing = ", ".join(sorted(cls.__abstractmethods__))
        problems.append(f"it is abstract ({missing} is not implemented); a workflow implements act(self, ctx)")
    if "WORKFLOW_VERSION" not in cls.__dict__:
        problems.append("WORKFLOW_VERSION is not declared in the class's own body")
    elif not _is_int(cls.__dict__["WORKFLOW_VERSION"]) or cls.__dict__["WORKFLOW_VERSION"] < 1:
        problems.append(f"WORKFLOW_VERSION is {cls.__dict__['WORKFLOW_VERSION']!r}; it must be an integer of 1 or more")
    deadline = cls.__dict__.get("DEADLINE")
    if not isinstance(deadline, timedelta) or deadline <= timedelta(0):
        problems.append(f"DEADLINE is {deadline!r}; it must be a positive timedelta the author chooses")
    if "on_step_failure" not in cls.__dict__ or not callable(cls.__dict__["on_step_failure"]):
        problems.append(
            "on_step_failure(self, step) is not declared in the class's own body; it is required on every "
            "workflow and never inherited (Q70)"
        )
    manifest = cls.__dict__.get("MANIFEST")
    if manifest is None:
        problems.append("MANIFEST is not declared; the manifest of reach is required, empty only if declared empty")
    elif not isinstance(manifest, (set, frozenset, tuple, list)):
        problems.append(f"MANIFEST is {manifest!r}; it must be a set of (kind, key, (min, max)) entries")
    else:
        for entry in manifest:
            problems.extend(_version_range_problems(entry if isinstance(entry, tuple) else (entry,)))
    return problems
