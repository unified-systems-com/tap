"""The workflow registry: the read-only half of registration (tap_cares/workflows).

Mirrors the action registry. A class with any declaration problem is refused, naming every problem,
and a key already held by another kind is refused, since one key names one component.
"""

from __future__ import annotations

from django.core.exceptions import ImproperlyConfigured

from tap.registry import ScopedRegistry, validate_scoped_token
from tap_auth.enforcement import requires_capability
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


#: What `register_workflow` recorded for each key's grid node; read only by `reconcile_workflow_nodes`.
_WORKFLOW_NODE_METADATA: dict[str, dict[str, str]] = {}


def register_workflow(key: str, cls: type[WorkflowBase], *, scope: str, name: str) -> None:
    """Register a workflow: the read-only half of dual existence (req-tap-cares-workflow-node).

    Writes no grid node. `name` is the workflow's display name on its node; it is required and never derived
    from the key. Refuses, naming every problem, a class `workflow_class_problems` rejects.
    """
    from tap_cares.registry import kinds_holding

    problems = workflow_class_problems(cls)
    if not isinstance(name, str) or not name:
        problems.append("name is required: the display name of the workflow's grid node")
    held_by = kinds_holding(f"{scope}:{key}", besides="workflow")
    if held_by:
        problems.append(f"the key is already registered as {' and '.join(held_by)}; a registry key names one component")
    if problems:
        raise ImproperlyConfigured(f"register_workflow {scope}:{key}: " + "; ".join(problems))
    workflow_registry.register(key, cls, scope=scope)
    _WORKFLOW_NODE_METADATA[f"{scope}:{key}"] = {"name": name}


@requires_capability("cares.reconcile_workflows")
def reconcile_workflow_nodes() -> dict[str, int]:
    """Converge the grid's `Workflow` nodes on the registered workflows, in one batch.

    The sole writer of `Workflow` rows (req-tap-cares-workflow-node-1), under the caller-bound actor (boot binds
    `tap_bootloader`). A missing row is created with a minted UUIDv7 id; a drifted `name`, `secret_kinds`,
    `deadline_seconds` or `workflow_version` is patched; `workflow_registry` is identity and never patched.
    Idempotent. Returns `created` / `updated` / `unchanged` counts. Never retires a row: a workflow whose plugin is
    gone keeps its node, its configurations and its run history, as the other kinds do.

    TAP-IMPLEMENTS: req-tap-cares-workflow-node@b867c36d58c6/3c10dff7b39e (derivation) —
        the only writer of Workflow rows: one node per registered workflow, keyed by the registry key.
    """
    import uuid
    from dataclasses import replace
    from typing import Any

    from tap_cares.models import Workflow
    from tap_cares.run_configuration import check_declaration
    from tap_grid.caller_context import CallerContext, get_caller_context
    from tap_grid.service_types import WriteOperation
    from tap_grid.services import write_batch

    summary = {"created": 0, "updated": 0, "unchanged": 0}
    registered = workflow_registry.keys()
    if not registered:
        return summary
    existing: dict[str, Any] = {
        w.workflow_registry: w  # type: ignore[attr-defined]  # django-stubs: BaseModel manager
        for w in list(Workflow.objects.filter(workflow_registry__in=registered))
    }
    ops: list[WriteOperation] = []
    for qualified_key in registered:
        meta = _WORKFLOW_NODE_METADATA.get(qualified_key)
        if meta is None:
            raise ImproperlyConfigured(
                f"reconcile_workflow_nodes: workflow {qualified_key!r} is registered but has no node descriptor; "
                "register_workflow records both halves together, so a registration path bypassed it."
            )
        cls = workflow_registry.get(qualified_key)
        desired: dict[str, object] = {
            "name": meta["name"],
            # The declared kinds by name, sorted so the stored list has one order; [] for NO_SECRETS.
            "secret_kinds": sorted(check_declaration(cls).secret_kinds),
            "deadline_seconds": cls.DEADLINE.total_seconds(),
            "workflow_version": cls.__dict__["WORKFLOW_VERSION"],
        }
        row = existing.get(qualified_key)
        if row is None:
            ops.append(
                WriteOperation(
                    verb="create_node",
                    type_slug="workflow",
                    payload={**desired, "workflow_registry": qualified_key},
                    entity_id=uuid.uuid7(),
                )
            )
            summary["created"] += 1
            continue
        drift = {k: v for k, v in desired.items() if getattr(row, k) != v}
        if drift:
            ops.append(WriteOperation(verb="patch_node", target=row.entity_id, payload=drift))
            summary["updated"] += 1
        else:
            summary["unchanged"] += 1
    if not ops:
        return summary
    bound = get_caller_context() or CallerContext()
    labelled = replace(
        bound,
        batch_name="Reconcile workflow nodes",
        batch_description=(
            f"Converge the grid's Workflow nodes on the registered workflows: "
            f"{summary['created']} created, {summary['updated']} updated."
        ),
    )
    result = write_batch(  # TAP-AUTHZ-COV: runs under the caller-bound program actor; grid.write re-checked at the write backstop
        ops,
        caller_context=labelled,
        _internal_only_bypass=True,
    )
    if not result.success:
        failed = [(r.operation, [(e.code, e.message) for e in r.errors]) for r in result.results if not r.success]
        raise ImproperlyConfigured(
            f"reconcile_workflow_nodes: batch of {len(ops)} op(s) failed "
            f"(batch errors={[(e.code, e.message) for e in result.errors]}; op errors={failed})"
        )
    return summary
