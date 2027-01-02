"""The configuration service: create, edit and delete a configurable RunConfiguration.

req-tap-cares-runconfig-model, -validation, -capabilities-1
(tap_cares/specs/spec-tap-cares-run-configuration.md). The editor, the API and boot profile
entries write through here. The rules themselves live in the write path (the row's
`prepare_for_write`/`validate` and the batch-close check), so a GRIFT import meets the same
ones; this service adds what only a front door can:

- it mints the configuration's UUIDv7 for a create that brings none (an author-minted id from a
  boot profile entry is kept, `-model-4`);
- it names the component by its registry key and writes the node and its one `CONFIGURES` edge
  in one batch, so the edge is fixed at creation (`-edge-3`);
- it authorizes `cares.configure` up front, and returns every refusal by field in one
  `RunConfigurationRefused`, so a form can show them beside their inputs.

It never writes a `not_configurable` configuration (its plugin's seed does) and never writes an
arming field (`arm_emitter` does, `-emitter-arming-3`); both are refused in the write path too.
"""

from __future__ import annotations

import uuid
from typing import Any, cast

from tap_auth.enforcement import requires_capability
from tap_cares.models import Action, Collector, Emitter, Receiver, RunConfiguration, Workflow
from tap_grid.caller_context import CallerContext
from tap_grid.service_types import WriteOperation

CONFIGURE = "cares.configure"
_UNSET: Any = object()


class RunConfigurationRefused(Exception):
    """A configuration write was refused. `errors` holds `(field, message)` pairs, every one found."""

    def __init__(self, errors: list[tuple[str, str]]) -> None:
        self.errors = errors
        super().__init__("; ".join(f"{f}: {m}" if f else m for f, m in errors) or "refused")


def _component(registry_key: str) -> Collector | Emitter | Action | Receiver | Workflow:
    """The collector, emitter, action, receiver or workflow registered as `registry_key` (req-tap-cares-runconfig-action).

    Each kind is looked up by its own registry field; a receiver, a switched API route, by its app label
    (req-tap-api-route-switch-5). A key no kind holds is refused, and so is a key more than one kind holds.
    """
    found = [
        row
        for row in (
            Collector.objects.filter(collector_registry=registry_key).first(),
            Emitter.objects.filter(emitter_registry=registry_key).first(),
            Action.objects.filter(action_registry=registry_key).first(),
            Workflow.objects.filter(workflow_registry=registry_key).first(),
            Receiver.objects.filter(api_label=registry_key).first(),
        )
        if row is not None
    ]
    if len(found) > 1:
        # Never pick one: a configuration attached to the wrong kind would validate against the
        # wrong schema and run the wrong component.
        kinds = ", ".join(type(row).ENTITY_TYPE for row in found)
        raise RunConfigurationRefused(
            [("component", f"{registry_key!r} is registered as more than one kind ({kinds}); it must name one")]
        )
    component = cast("Collector | Emitter | Action | Receiver | Workflow | None", found[0] if found else None)
    if component is None:
        raise RunConfigurationRefused(
            [
                (
                    "component",
                    f"no collector, emitter, action, workflow or receiver is registered as {registry_key!r}; name it by its "
                    "registry key, or a receiver by its route's app label",
                )
            ]
        )
    return component


def _write(ops: list[WriteOperation], caller_context: CallerContext | None, what: str) -> Any:
    from dataclasses import replace

    from tap_grid.caller_context import get_caller_context
    from tap_grid.services import write_batch

    # The label rides on the context: a batch the write opens carries it, and a batch it joins
    # keeps its own (CallerContext.batch_name; req-grid-service-batch-label-required).
    ctx = caller_context or get_caller_context() or CallerContext()
    ctx = replace(
        ctx,
        batch_name=f"run configuration: {what}",
        batch_description=f"Configuration service {what} (req-tap-cares-runconfig-model)",
    )
    result = write_batch(  # TAP-AUTHZ-COV: called only by the three cares.configure-gated operations below
        ops, caller_context=ctx
    )
    if not result.success:
        errors = [(e.field or "", e.message) for r in result.results for e in r.errors]
        errors += [("", e.message) for e in getattr(result, "errors", None) or []]
        raise RunConfigurationRefused(errors)
    return result


@requires_capability(CONFIGURE)
def create_run_configuration(
    *,
    component: str,
    name: str,
    settings: dict[str, Any],
    description: str = "",
    secret_ref: str = "",
    max_concurrent_runs: int | None = None,
    import_workers: int | None = None,
    reconcile_authority: bool | None = None,
    reconcile_budget: int | None = None,
    stamp_dimensions: dict[str, str] | None = None,
    seeded_by: str = "",
    entity_id: uuid.UUID | None = None,
    caller_context: CallerContext | None = None,
) -> RunConfiguration:
    """Create a configurable configuration of `component` (a registry key such as `aws_core:aws`, or a
    receiver's app label).

    `entity_id` is the author's UUIDv7 for a boot profile entry; omitted, the service mints one.

    `reconcile_authority` and `reconcile_budget` are a collector configuration's, and both are
    required there: omitted, nothing is filled in and the write is refused on the field. On an
    action's, an emitter's or a receiver's configuration either one is refused
    (req-tap-cares-runconfig-reconcile-2, -8).

    `stamp_dimensions` is optional: a map of dimension name or id to a fixed value that core sets on
    everything the configuration's runs write. Omitted or empty, nothing is stamped. A member that
    is not a stamp, or any member on a configuration of a kind that writes no GRIFT, is refused on
    the field (req-tap-cares-runconfig-stamp-dimensions-1, -9).
    """
    target = _component(component)
    config_id = entity_id or uuid.uuid7()
    payload: dict[str, Any] = {
        "name": name,
        "description": description,
        "configurability": "configurable",
        "settings": settings,
        "secret_ref": secret_ref,
        "seeded_by": seeded_by,
    }
    if max_concurrent_runs is not None:
        payload["max_concurrent_runs"] = max_concurrent_runs
    if import_workers is not None:
        payload["import_workers"] = import_workers
    if reconcile_authority is not None:
        payload["reconcile_authority"] = reconcile_authority
    if reconcile_budget is not None:
        payload["reconcile_budget"] = reconcile_budget
    if stamp_dimensions is not None:
        payload["stamp_dimensions"] = stamp_dimensions
    _write(
        [
            WriteOperation(verb="create_node", type_slug="run_configuration", entity_id=config_id, payload=payload),
            WriteOperation(
                verb="create_edge", from_target=config_id, to_target=target.entity_id, edge_type="CONFIGURES"
            ),
        ],
        caller_context,
        "create",
    )
    return cast("RunConfiguration", RunConfiguration.objects.get(entity_id=config_id))


@requires_capability(CONFIGURE)
def update_run_configuration(
    entity_id: uuid.UUID,
    *,
    name: Any = _UNSET,
    description: Any = _UNSET,
    settings: Any = _UNSET,
    secret_ref: Any = _UNSET,
    max_concurrent_runs: Any = _UNSET,
    import_workers: Any = _UNSET,
    reconcile_authority: Any = _UNSET,
    reconcile_budget: Any = _UNSET,
    stamp_dimensions: Any = _UNSET,
    seeded_by: Any = _UNSET,
    caller_context: CallerContext | None = None,
) -> RunConfiguration:
    """Change the named fields of a configuration; fields not passed are left as they are.

    `max_concurrent_runs=None` clears the cap, and `import_workers=None` withdraws the declared
    workers. `reconcile_authority` and `reconcile_budget` are a collector configuration's: setting
    either to None there is refused, as is setting either on any other kind's. `stamp_dimensions=None`
    or `{}` stops the configuration stamping; its value replaces the stored map whole. The component, configurability, schema stamp and arming fields are not parameters: none
    of them is the editor's to change.
    """
    changes = {
        k: v
        for k, v in {
            "name": name,
            "description": description,
            "settings": settings,
            "secret_ref": secret_ref,
            "max_concurrent_runs": max_concurrent_runs,
            "import_workers": import_workers,
            "reconcile_authority": reconcile_authority,
            "reconcile_budget": reconcile_budget,
            "stamp_dimensions": stamp_dimensions,
            "seeded_by": seeded_by,
        }.items()
        if v is not _UNSET
    }
    if not changes:
        raise RunConfigurationRefused([("", "nothing to change")])
    existing = _existing(entity_id)
    # The replace schema requires these two; repeating the stored values changes nothing.
    changes.setdefault("name", existing.name)
    changes["configurability"] = existing.configurability
    # A keep-absent replace, not a patch: a patch deep-merges a JSON object into the stored one, so an
    # edit that drops a settings key (a narrowed scope, another oneOf option) would leave it behind.
    # Here a passed field replaces its value whole and a field not passed keeps its own.
    _write(
        [WriteOperation(verb="replace_node", target=entity_id, payload=changes, absent="keep")],
        caller_context,
        "edit",
    )
    return cast("RunConfiguration", RunConfiguration.objects.get(entity_id=entity_id))


@requires_capability(CONFIGURE)
def delete_run_configuration(entity_id: uuid.UUID, *, caller_context: CallerContext | None = None) -> None:
    """Retire a configuration (a tombstone; its history stays, `req-grid-history-version-7`)."""
    _existing(entity_id)
    _write([WriteOperation(verb="delete_node", target=entity_id)], caller_context, "delete")


def _existing(entity_id: uuid.UUID) -> RunConfiguration:
    config = cast("RunConfiguration | None", RunConfiguration.objects.filter(entity_id=entity_id).first())
    if config is None:
        raise RunConfigurationRefused([("", f"no live run configuration {entity_id}")])
    return config
