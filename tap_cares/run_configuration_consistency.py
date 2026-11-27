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


@dataclass(frozen=True, slots=True)
class Component:
    entity_id: uuid.UUID
    entity_type: str  # "collector" (and "emitter" with tap#1357)
    registry_key: str
    declaration: Declaration | None  # None when the class is not registered in this process
    problem: str = ""  # why the declaration could not be read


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
        Edge.objects.filter(
            from_entity_id=config_entity_id,
            edge_type=CONFIGURES,
            entity__deleted_at__isnull=True,
        ).values_list("to_entity_id", flat=True)
    )


def _component_for_entity(entity_id: uuid.UUID) -> Component | None:
    from tap_cares.models import Collector
    from tap_cares.registry import collector_registry

    collector = Collector.objects.filter(entity_id=entity_id).only("collector_registry").first()
    if collector is None:
        return None
    key = collector.collector_registry
    try:
        cls = collector_registry.get(key)
    except Exception as exc:  # not registered in this process (plugin not loaded)
        return Component(entity_id, "collector", key, None, f"collector {key!r} is not registered: {exc}")
    try:
        return Component(entity_id, "collector", key, check_declaration(cls))
    except Exception as exc:
        return Component(entity_id, "collector", key, None, str(exc))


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
    """Batch-close rules over every configuration the batch touched (collect-all)."""
    from tap_cares.models import RunConfiguration, RunConfigurationConfigurability
    from tap_grid.models import Edge

    config_ids = set(
        RunConfiguration.all_objects.filter(entity_id__in=touched.node_ids).values_list("entity_id", flat=True)
    )
    if not config_ids:
        return []

    live_ids = set(
        RunConfiguration.objects.filter(entity_id__in=config_ids, entity__deleted_at__isnull=True).values_list(
            "entity_id", flat=True
        )
    )
    failures: list[ConsistencyFailure] = []
    edges_by_config: dict[uuid.UUID, list[tuple[uuid.UUID, bool]]] = {}
    for from_id, to_id, deleted_at in Edge.all_objects.filter(
        from_entity_id__in=live_ids, edge_type=CONFIGURES
    ).values_list("from_entity_id", "to_entity_id", "entity__deleted_at"):
        edges_by_config.setdefault(from_id, []).append((to_id, deleted_at is None))

    components_touched: set[uuid.UUID] = set()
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
                    "exactly one, to the collector or emitter it configures (req-tap-cares-runconfig-edge-1)",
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
        components_touched.update(live_targets)

    # One configuration per not-configurable component (req-tap-cares-runconfig-not-configurable-3),
    # and a configuration's configurability agrees with its component (-model-6), counted over the
    # component's live configurations, not only the touched ones.
    for component_id in sorted(components_touched):
        component = _component_for_entity(component_id)
        live_configs = list(
            RunConfiguration.objects.filter(
                entity__deleted_at__isnull=True,
                entity_id__in=Edge.objects.filter(
                    to_entity_id=component_id, edge_type=CONFIGURES, entity__deleted_at__isnull=True
                ).values("from_entity_id"),
            ).values_list("entity_id", "configurability")
        )
        if component is None or component.declaration is None:
            reason = component.problem if component else f"entity {component_id} is not a collector or emitter"
            for config_id, _ in live_configs:
                if config_id in live_ids:
                    failures.append(ConsistencyFailure(config_id, CODE, f"cannot check run configuration: {reason}"))
            continue
        wanted = component.declaration.configurability
        for config_id, configurability in live_configs:
            if config_id in live_ids and configurability != wanted:
                failures.append(
                    ConsistencyFailure(
                        config_id,
                        CODE,
                        f"run configuration {config_id} is {configurability} but {component.registry_key} declares "
                        f"{wanted} (req-tap-cares-runconfig-model-6)",
                        field="configurability",
                    )
                )
        if wanted == RunConfigurationConfigurability.NOT_CONFIGURABLE and len(live_configs) > 1:
            for config_id, _ in live_configs:
                if config_id in live_ids:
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
