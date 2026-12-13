"""The workflow registry: the read-only half of registration (tap_cares/workflows).

Mirrors the action registry. A class with any declaration problem is refused, naming every problem,
and a key already held by another kind is refused, since one key names one component.
"""

from __future__ import annotations

from django.core.exceptions import ImproperlyConfigured

from tap.registry import ScopedRegistry, validate_scoped_token
from tap_cares.exceptions import InvalidCollectorRegistryKeyError
from tap_cares.workflows.base import WorkflowBase
from tap_cares.workflows.declaration import workflow_class_problems


def _validate_token(value: str) -> None:
    """Scope and key tokens follow the same grammar as every CARES registry (tap.registry)."""
    validate_scoped_token(value, error_cls=InvalidCollectorRegistryKeyError, label="workflow registry")


workflow_registry: ScopedRegistry[type[WorkflowBase]] = ScopedRegistry(
    "workflow",
    validate_key=_validate_token,
    validate_scope=_validate_token,
    title="Workflow Registry",
    description="Scoped registry of registered tap_cares workflow classes.",
)


def register_workflow(key: str, cls: type[WorkflowBase], *, scope: str) -> None:
    """Register a workflow. Refuses, naming every problem, a class `workflow_class_problems` rejects."""
    from tap_cares.registry import kinds_holding

    problems = workflow_class_problems(cls)
    held_by = kinds_holding(f"{scope}:{key}", besides="workflow")
    if held_by:
        problems.append(f"the key is already registered as {' and '.join(held_by)}; a registry key names one component")
    if problems:
        raise ImproperlyConfigured(f"register_workflow {scope}:{key}: " + "; ".join(problems))
    workflow_registry.register(key, cls, scope=scope)
