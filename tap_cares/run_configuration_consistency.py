"""Run-configuration rules that need the component, or the post-batch graph.

req-tap-cares-runconfig-edge, req-tap-cares-runconfig-validation,
req-tap-cares-runconfig-not-configurable-3, req-tap-cares-runconfig-model-6
(tap_cares/specs/spec-tap-cares-run-configuration.md).

Two halves:

- `component_of(config)` finds the component a configuration configures: its live `CONFIGURES`
  edge, or one the batch in progress is about to write (GRIFT writes a node before its edges).
  `RunConfiguration.prepare_for_write` stamps the schema from it and `RunConfiguration.validate`
  checks settings against it, row by row.
- `check_run_configurations` runs in write_batch's pre-commit consistency phase
  (`tap_grid.batch_consistency`) over every configuration the batch touched, and refuses a batch
  that leaves one with no live `CONFIGURES` edge or two, one whose edge was ever pointed at a
  different component, or a not-configurable component with more than one live configuration.
  It also holds who may write one (req-tap-cares-runconfig-capabilities-1,
  -not-configurable-2): a configurable configuration needs `cares.configure`; a not-configurable
  one is written only by its own plugin's seed (`tap_grid.seed_scope`), or retired with its
  component, whatever the actor holds.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from tap_cares.run_configuration import Declaration, check_declaration
from tap_grid.batch_consistency import ConsistencyFailure, TouchedEntities, pending_edges

if TYPE_CHECKING:
    from tap_cares.models import RunConfiguration

CONFIGURES = "CONFIGURES"
CODE = "run_configuration_inconsistent"
REFUSED = "run_configuration_write_refused"
CONFIGURE_CAPABILITY = "cares.configure"


@dataclass(frozen=True, slots=True)
class Component:
    entity_id: uuid.UUID
    entity_type: str  # "collector", "emitter" or "action"
    registry_key: str
    declaration: Declaration | None  # None when the class is not registered in this process
    problem: str = ""  # why the declaration could not be read
    retired: bool = False  # the component's node is tombstoned

    @property
    def plugin(self) -> str:
        """The plugin that registered the component: the scope half of `scope:key`."""
        return self.registry_key.split(":", 1)[0]


def _as_uuid(value: object) -> uuid.UUID | None:
    if value is None:
        return None
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except ValueError:
        return None


def _live_configures_targets(config_entity_id: uuid.UUID) -> list[uuid.UUID]:
    from tap_grid.models import Edge

    return list(
        Edge.objects.filter(  # type: ignore[misc]
            from_entity_id=config_entity_id,
            edge_type=CONFIGURES,
            entity__deleted_at__isnull=True,
        ).values_list("to_entity_id", flat=True)
    )


def _component_for_entity(entity_id: uuid.UUID, *, include_retired: bool = False) -> Component | None:
    """The collector, emitter, action, receiver or workflow at `entity_id`, with its declaration when registered here.

    An action is a third component kind under the same rules (req-tap-cares-runconfig-action), a
    receiver a fourth (req-tap-cares-receiver-amendments), and a workflow a fifth
    (req-tap-cares-workflow-node, Q500). An entity of any other type is no component: None, which
    every caller reports or refuses.
    """
    from tap_cares.models import Action, Collector, Emitter, Receiver, Workflow
    from tap_cares.registry import action_registry, collector_registry, emitter_registry
    from tap_cares.workflows.registry import workflow_registry

    receiver_row = (Receiver.all_objects if include_retired else Receiver.objects).filter(entity_id=entity_id)
    found = receiver_row.values_list(  # type: ignore[misc]  # django-stubs: BaseModel manager
        "api_label", "entity__deleted_at"
    ).first()
    if found is not None:
        label, deleted_at = found
        retired = deleted_at is not None
        from tap_cares.receivers.nodes import route_declaration

        try:
            declaration = route_declaration(label)
        except Exception as exc:  # not a switched mount in this process, or its declaration is refused
            return Component(entity_id, "receiver", label, None, str(exc), retired)
        if declaration is None:
            return Component(
                entity_id,
                "receiver",
                label,
                None,
                f"the route /api/{label}/ declares no settings (its app's api_route_settings() returns None), "
                "so no run configuration configures its Receiver (req-tap-api-route-switch-5)",
                retired,
            )
        return Component(entity_id, "receiver", label, declaration, retired=retired)

    for model, field, entity_type, registry in (
        (Collector, "collector_registry", "collector", collector_registry),
        (Emitter, "emitter_registry", "emitter", emitter_registry),
        (Action, "action_registry", "action", action_registry),
        (Workflow, "workflow_registry", "workflow", workflow_registry),
    ):
        manager = model.all_objects if include_retired else model.objects
        row = manager.filter(entity_id=entity_id).values_list(field, "entity__deleted_at").first()
        if row is None:
            continue
        key, deleted_at = row
        retired = deleted_at is not None
        try:
            cls = registry.get(key)
        except Exception as exc:  # not registered in this process (plugin not loaded)
            return Component(entity_id, entity_type, key, None, f"{entity_type} {key!r} is not registered: {exc}", retired)
        try:
            return Component(entity_id, entity_type, key, check_declaration(cls), retired=retired)
        except Exception as exc:
            return Component(entity_id, entity_type, key, None, str(exc), retired)
    return None


def component_of(config: RunConfiguration) -> Component | None:
    """The component `config` configures, from its live edge or one pending in this batch.

    None when no single target can be found yet; the batch-close check then reports it.
    """
    entity_id = config.entity_id or _as_uuid(getattr(config, "_pending_entity_id", None))
    if entity_id is None:
        return None
    targets = set(_live_configures_targets(entity_id) if config.entity_id else []) | set(
        pending_edges(from_id=entity_id, edge_type=CONFIGURES)
    )
    if len(targets) != 1:
        return None
    return _component_for_entity(next(iter(targets)))


def check_run_configurations(touched: TouchedEntities) -> list[ConsistencyFailure]:
    """Batch-close rules over every configuration the batch touched (collect-all).

    A configuration is touched when the batch wrote it or one of its `CONFIGURES` edges, or
    touched the component an edge of it points at: retiring a collector ends its configurations'
    edges by the endpoint rule, and the check must see those configurations too.
    """
    from tap_cares.models import RunConfiguration, RunConfigurationConfigurability
    from tap_grid.models import Edge

    config_ids = set(
        RunConfiguration.all_objects.filter(entity_id__in=touched.node_ids).values_list("entity_id", flat=True)
    ) | set(
        Edge.all_objects.filter(to_entity_id__in=touched.node_ids, edge_type=CONFIGURES).values_list(  # type: ignore[misc]
            "from_entity_id", flat=True
        )
    )
    if not config_ids:
        return []

    rows = {
        eid: (configurability, deleted_at is None)
        for eid, configurability, deleted_at in RunConfiguration.all_objects.filter(  # type: ignore[misc]
            entity_id__in=config_ids
        ).values_list("entity_id", "configurability", "entity__deleted_at")
    }
    live_ids = {eid for eid, (_, live) in rows.items() if live}
    failures: list[ConsistencyFailure] = []
    edges_by_config: dict[uuid.UUID, list[tuple[uuid.UUID, bool]]] = {}
    for from_id, to_id, deleted_at in Edge.all_objects.filter(  # type: ignore[misc]
        from_entity_id__in=set(rows), edge_type=CONFIGURES
    ).values_list("from_entity_id", "to_entity_id", "entity__deleted_at"):
        edges_by_config.setdefault(from_id, []).append((to_id, deleted_at is None))

    written = _written_configs(touched, set(rows))
    failures.extend(_write_authority_failures(written, rows, edges_by_config))

    for config_id in sorted(live_ids):
        edges = edges_by_config.get(config_id, [])
        live_targets = [to for to, live in edges if live]
        ever_targets = {to for to, _ in edges}
        if len(live_targets) != 1:
            failures.append(
                ConsistencyFailure(
                    config_id,
                    CODE,
                    f"run configuration {config_id} has {len(live_targets)} live CONFIGURES edges; it must have "
                    "exactly one, to the collector, emitter or action it configures; a configuration of a retired component is "
                    "retired with it, in the same batch (req-tap-cares-runconfig-edge-1)",
                )
            )
        if len(ever_targets) > 1:
            failures.append(
                ConsistencyFailure(
                    config_id,
                    CODE,
                    f"run configuration {config_id}'s CONFIGURES edge is fixed at creation and may not be "
                    "retargeted; create a new configuration for another component (req-tap-cares-runconfig-edge-3)",
                )
            )

    failures.extend(_reconcile_field_failures(written & live_ids, edges_by_config))
    failures.extend(_stamp_failures(written & live_ids, edges_by_config))

    # One configuration per not-configurable component (req-tap-cares-runconfig-not-configurable-3),
    # and a configuration's configurability agrees with its component (-model-6), counted over the
    # component's live configurations. Judged only for the configurations this batch wrote: a batch
    # that merely touches a collector (every job it runs, say) is not refused because the plugin is
    # not loaded here or its declaration changed since; that contradiction refuses the run instead
    # (-mode-switch-2), not every unrelated write.
    components_touched = {to for cid in written if cid in live_ids for to, live in edges_by_config.get(cid, []) if live}
    for component_id in sorted(components_touched):
        component = _component_for_entity(component_id)
        live_configs = list(
            RunConfiguration.objects.filter(  # type: ignore[misc]
                entity__deleted_at__isnull=True,
                entity_id__in=Edge.objects.filter(  # type: ignore[misc]
                    to_entity_id=component_id, edge_type=CONFIGURES, entity__deleted_at__isnull=True
                ).values("from_entity_id"),
            ).values_list("entity_id", "configurability")
        )
        if component is None or component.declaration is None:
            reason = component.problem if component else f"entity {component_id} is not a collector, emitter or action"
            for config_id, _ in live_configs:
                if config_id in written:
                    failures.append(ConsistencyFailure(config_id, CODE, f"cannot check run configuration: {reason}"))
            continue
        wanted = component.declaration.configurability
        for config_id, configurability in live_configs:
            if config_id in written and configurability != wanted:
                failures.append(
                    ConsistencyFailure(
                        config_id,
                        CODE,
                        f"run configuration {config_id} is {configurability} but {component.registry_key} declares "
                        f"{wanted} (req-tap-cares-runconfig-model-6)",
                        field="configurability",
                    )
                )
        if component.entity_type == "receiver" and len(live_configs) > 1:
            # A route reads the settings of its one configuration (req-tap-api-route-switch-5); a second
            # would leave it nothing to read.
            for config_id, _ in live_configs:
                if config_id in written:
                    failures.append(
                        ConsistencyFailure(
                            config_id,
                            CODE,
                            f"receiver {component.registry_key} has {len(live_configs)} live configurations; a "
                            "route reads exactly one (req-tap-api-route-switch-5)",
                        )
                    )
        if wanted == RunConfigurationConfigurability.NOT_CONFIGURABLE and len(live_configs) > 1:
            for config_id, _ in live_configs:
                if config_id in written:
                    failures.append(
                        ConsistencyFailure(
                            config_id,
                            CODE,
                            f"{component.registry_key} is not configurable and has {len(live_configs)} live "
                            "configurations; it has exactly the one its plugin seeds "
                            "(req-tap-cares-runconfig-not-configurable-3)",
                        )
                    )
    return failures


RECONCILE_FIELDS = ("reconcile_authority", "reconcile_budget")


def _reconcile_field_failures(
    written_live: set[uuid.UUID], edges_by_config: dict[uuid.UUID, list[tuple[uuid.UUID, bool]]]
) -> list[ConsistencyFailure]:
    """`reconcile_authority` and `reconcile_budget`: required on a collector's configuration, refused elsewhere.

    TAP-IMPLEMENTS: req-tap-cares-runconfig-reconcile@eff48e867547/aa925694de7d (enforcement) — both fields are stated on every
        collector's configuration and on no other kind's, on every write path, with nothing filled in.

    Judged here because this is where the component kind is known and every write path passes
    (the CRUD API, the editor, the service, boot and a plugin's seed): a collector's configuration
    that states either field as null is refused on that field (-2, -6), and an action's, an
    emitter's or a receiver's that states either at all is refused on it, naming the kind (-8).
    The kind is the type of the node the one live `CONFIGURES` edge points at, so the rule holds
    whether or not the component's plugin is loaded in this process. A configuration without
    exactly one live edge is already refused above, and is not judged twice.
    """
    from tap_cares.models import RunConfiguration

    failures: list[ConsistencyFailure] = []
    stated = {
        row["entity_id"]: row
        for row in RunConfiguration.objects.filter(entity_id__in=written_live).values("entity_id", *RECONCILE_FIELDS)
    }
    for config_id in sorted(written_live):
        live_targets = [to for to, live in edges_by_config.get(config_id, []) if live]
        row = stated.get(config_id)
        if len(live_targets) != 1 or row is None:
            continue
        component = _component_for_entity(live_targets[0])
        if component is None:
            continue  # not a component at all: reported by the checks around this one
        for name in RECONCILE_FIELDS:
            if component.entity_type == "collector" and row[name] is None:
                failures.append(
                    ConsistencyFailure(
                        config_id,
                        CODE,
                        f"{name} is required on a collector configuration: run configuration {config_id} of "
                        f"{component.registry_key} does not state it, and nothing fills it in "
                        "(req-tap-cares-runconfig-reconcile-2)",
                        field=name,
                    )
                )
            elif component.entity_type != "collector" and row[name] is not None:
                kind = component.entity_type
                failures.append(
                    ConsistencyFailure(
                        config_id,
                        CODE,
                        f"{name} is not valid on {_a(kind)} {kind} configuration: run configuration {config_id} "
                        f"configures {component.registry_key}, and only a collector's run reconciles "
                        "(req-tap-cares-runconfig-reconcile-8)",
                        field=name,
                    )
                )
    return failures


def _stamp_failures(
    written_live: set[uuid.UUID], edges_by_config: dict[uuid.UUID, list[tuple[uuid.UUID, bool]]]
) -> list[ConsistencyFailure]:
    """`stamp_dimensions`: each member a stamp may hold, and none on a kind that writes no GRIFT.

    Judged here for the reason the reconcile fields are: every write path passes (the CRUD API, the
    editor, the service, boot and a plugin's seed), dimensions resolve against the post-batch
    vocabulary, and the component kind is known. An absent, null or empty field stamps nothing and
    is never refused (req-tap-cares-runconfig-stamp-dimensions-1). A non-empty one on a
    configuration of a kind whose runs write no GRIFT document is refused, not ignored (-9): the
    rule is by what the kind writes, so a kind added later is covered without being named here.
    """
    from tap_cares.models import RunConfiguration
    from tap_cares.stamp_dimensions import FIELD, STAMPING_KINDS, is_empty, stamp_problems

    failures: list[ConsistencyFailure] = []
    stated = dict(
        RunConfiguration.objects.filter(entity_id__in=written_live).values_list("entity_id", FIELD)
    )
    for config_id in sorted(written_live):
        raw = stated.get(config_id)
        if is_empty(raw):
            continue
        for problem in stamp_problems(raw):
            failures.append(
                ConsistencyFailure(
                    config_id,
                    CODE,
                    f"{FIELD} of run configuration {config_id}: {problem} (req-tap-cares-runconfig-stamp-dimensions-1)",
                    field=FIELD,
                )
            )
        live_targets = [to for to, live in edges_by_config.get(config_id, []) if live]
        if len(live_targets) != 1:
            continue  # already refused above, and not judged twice
        component = _component_for_entity(live_targets[0])
        if component is None:
            continue  # not a component at all: reported by the checks around this one
        kind = component.entity_type
        if kind not in STAMPING_KINDS:
            failures.append(
                ConsistencyFailure(
                    config_id,
                    CODE,
                    f"{FIELD} is not valid on {_a(kind)} {kind} configuration: run configuration {config_id} "
                    f"configures {component.registry_key}, and {_a(kind)} {kind}'s runs write no GRIFT document, so "
                    "the stamp would never be applied (req-tap-cares-runconfig-stamp-dimensions-9)",
                    field=FIELD,
                )
            )
    return failures


def _a(noun: str) -> str:
    return "an" if noun[:1] in "aeiou" else "a"


def _written_configs(touched: TouchedEntities, config_ids: set[uuid.UUID]) -> set[uuid.UUID]:
    """Configurations the batch wrote: the row itself, or a `CONFIGURES` edge from it."""
    written = {eid for eid in touched.written_ids if eid in config_ids}
    for edge_id, (edge_type, from_id, _to_id) in touched.edges.items():
        if edge_type == CONFIGURES and from_id in config_ids and edge_id in touched.written_ids:
            written.add(from_id)
    return written


def _write_authority_failures(
    written: set[uuid.UUID],
    rows: dict[uuid.UUID, tuple[str, bool]],
    edges_by_config: dict[uuid.UUID, list[tuple[uuid.UUID, bool]]],
) -> list[ConsistencyFailure]:
    """Who may write a configuration (req-tap-cares-runconfig-capabilities-1, -not-configurable-2).

    Not-configurable (by its row or by its component's declaration): only the component's own
    plugin's seed, or its retirement together with its retired component. Any other path is
    refused, even for an actor holding `cares.configure`. Configurable: the actor must hold
    `cares.configure`.
    """
    from tap_auth import policy
    from tap_cares.models import RunConfigurationConfigurability
    from tap_cares.run_record import run_migration_licensed
    from tap_grid.caller_context import get_caller_context
    from tap_grid.seed_scope import seeding_plugin

    failures: list[ConsistencyFailure] = []
    seed = seeding_plugin()
    may_configure: bool | None = None
    from tap_cares.models import _arming_write_allowed

    for config_id in sorted(written):
        if _arming_write_allowed(config_id):
            # arm_emitter's own audit write of the arming fields, under cares.arm_emitters
            # (req-tap-cares-runconfig-emitter-arming-3): an operator arms a not-configurable
            # emitter's seeded configuration the same way as a configurable one's.
            continue
        configurability, live = rows[config_id]
        targets = [to for to, _ in edges_by_config.get(config_id, [])]
        component = _component_for_entity(targets[0], include_retired=True) if len(set(targets)) == 1 else None
        not_configurable = configurability == RunConfigurationConfigurability.NOT_CONFIGURABLE or (
            component is not None and component.declaration is not None and not component.declaration.configurable
        )
        if not_configurable:
            if component is not None and seed == component.plugin:
                continue
            if component is not None and component.retired and not live:
                continue  # removed with its component
            owner = f"plugin {component.plugin!r}" if component is not None else "its component's plugin"
            failures.append(
                ConsistencyFailure(
                    config_id,
                    REFUSED,
                    f"run configuration {config_id} is not configurable: only {owner}'s own seed writes or "
                    "removes it, or it is retired with its component; this write is refused whatever the "
                    "actor holds (req-tap-cares-runconfig-not-configurable-2)",
                )
            )
            continue
        if run_migration_licensed(config_id):
            continue  # a run's own migration of this configuration (req-tap-cares-runconfig-schema-migration-1)
        if may_configure is None:
            may_configure = policy.can(get_caller_context(), CONFIGURE_CAPABILITY)
        if not may_configure:
            failures.append(
                ConsistencyFailure(
                    config_id,
                    REFUSED,
                    f"writing run configuration {config_id} needs {CONFIGURE_CAPABILITY}, which the actor does "
                    "not hold (req-tap-cares-runconfig-capabilities-1)",
                )
            )
    return failures
