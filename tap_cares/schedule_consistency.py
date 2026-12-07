"""Who may change when a collector runs, on every write path (req-tap-cares-runconfig-capabilities-3).

`create_schedule` and `set_schedule_enabled` already authorize their capability. This batch-close
check holds the same rule for the generic paths (the CRUD API, GRIFT): creating a schedule, writing
its `SCHEDULED_TARGET` edge (a retarget included), or changing its `cron_expression` or
`max_active_runs` needs `cares.manage_schedules`; changing `enabled` needs `cares.toggle_schedules`.
No new capability gates collector schedules (owner ruling 2026-11-25), and an action's schedule is
gated exactly as a collector's is (req-tap-cares-action-capabilities-2): `cares.schedule_emitters`
is neither needed nor sufficient for it. A schedule whose target
configuration `CONFIGURES` an `Emitter` (resolved through the configuration, never by the edge's
target type) needs `cares.schedule_emitters` for all of those writes, enabling included
(req-tap-cares-v0-emitter-22): an emitter's schedule decides when data leaves the box. A plugin's own seed
(`tap_grid.seed_scope`) is exempt, as its configuration seeds are: the bundle is reviewed code. So is
the scheduler program actor, which the two gated services write as after authorizing the caller.
What changed is read from the schedule's last two history rows, so the scheduler's own
bookkeeping fields (`last_schedule_fired`, `enabled_at`) gate nothing.
"""

from __future__ import annotations

import uuid
from typing import Any

from tap_grid.batch_consistency import ConsistencyFailure, TouchedEntities

MANAGE = "cares.manage_schedules"
TOGGLE = "cares.toggle_schedules"
SCHEDULE_EMITTERS = "cares.schedule_emitters"
CODE = "schedule_write_refused"
_MANAGED_FIELDS = ("cron_expression", "max_active_runs")


def check_schedule_writes(touched: TouchedEntities) -> list[ConsistencyFailure]:
    from tap_auth import policy
    from tap_cares.models import Schedule
    from tap_grid.caller_context import get_caller_context
    from tap_grid.seed_scope import seeding_plugin

    schedule_ids = set(
        Schedule.all_objects.filter(entity_id__in=touched.node_ids).values_list("entity_id", flat=True)
    )
    if not schedule_ids:
        return []
    # A receiver is not schedulable (req-tap-cares-receiver-shape-3): a schedule whose target
    # configuration CONFIGURES a Receiver is refused at the close of the write, whoever writes it.
    unschedulable = [
        ConsistencyFailure(
            schedule_id,
            CODE,
            f"schedule {schedule_id} targets a receiver's run configuration; a receiver is answered when a request "
            "arrives while its route is switched on, never scheduled (req-tap-cares-receiver-shape-3)",
        )
        for schedule_id in sorted(schedule_ids)
        if targets_a_receiver(schedule_id)
    ]
    if unschedulable:
        return unschedulable
    if seeding_plugin() is not None:
        # A plugin seed may schedule a collector or an action; it never schedules an emitter, so an install never
        # schedules a send (req-tap-cares-runconfig-seed-guard-1, req-tap-cares-v0-emitter-4; PR# 1401 - tap
        # review). An emitter schedule is an operator write under cares.schedule_emitters.
        return [
            ConsistencyFailure(
                schedule_id,
                CODE,
                f"schedule {schedule_id} targets an emitter's run configuration; a plugin seed never schedules an "
                "emitter, an operator does under cares.schedule_emitters (req-tap-cares-runconfig-seed-guard-1)",
            )
            for schedule_id in sorted(schedule_ids)
            if targets_an_emitter(schedule_id)
        ]
    needs: dict[uuid.UUID, set[str]] = {}
    for edge_id, (edge_type, from_id, _to) in touched.edges.items():
        if edge_type == "SCHEDULED_TARGET" and edge_id in touched.written_ids and from_id in schedule_ids:
            needs.setdefault(from_id, set()).add(MANAGE)
    history = Schedule.history.model.objects
    for schedule_id in schedule_ids & set(touched.written_ids):
        rows: list[dict[str, Any]] = list(
            history.filter(entity_id=schedule_id)
            .order_by("-history_id")
            .values("enabled", *_MANAGED_FIELDS, "history_type")[:2]
        )
        if not rows:
            continue
        latest = rows[0]
        if latest["history_type"] == "+" or len(rows) == 1:
            needs.setdefault(schedule_id, set()).add(MANAGE)
            continue
        before = rows[1]
        if any(latest[f] != before[f] for f in _MANAGED_FIELDS):
            needs.setdefault(schedule_id, set()).add(MANAGE)
        if latest["enabled"] != before["enabled"]:
            needs.setdefault(schedule_id, set()).add(TOGGLE)
    for schedule_id in needs:
        if targets_an_emitter(schedule_id):
            needs[schedule_id] = {SCHEDULE_EMITTERS}
    ctx = get_caller_context()
    if _is_scheduler_actor(ctx):
        # create_schedule / set_schedule_enabled authorize the requesting actor, then write as the
        # scheduler program actor; it is reachable only through those gates and the tick.
        return []
    failures: list[ConsistencyFailure] = []
    for schedule_id in sorted(needs):
        for capability in sorted(needs[schedule_id]):
            if not policy.can(ctx, capability):
                failures.append(
                    ConsistencyFailure(
                        schedule_id,
                        CODE,
                        f"this change to schedule {schedule_id} needs {capability}, which the actor does not hold "
                        "(req-tap-cares-runconfig-capabilities-3, req-tap-cares-v0-emitter-22)",
                    )
                )
    return failures


def _is_scheduler_actor(ctx: Any) -> bool:
    from tap_auth.actors import SCHEDULER, get_builtin_actor

    user = getattr(ctx, "user", None)
    return user is not None and getattr(user, "pk", None) == getattr(get_builtin_actor(SCHEDULER), "pk", object())


def configures_an_emitter(configuration_id: Any) -> bool:
    """Whether the run configuration `configuration_id` CONFIGURES an Emitter (live or pending edge)."""
    from tap_cares.models import Emitter
    from tap_grid.batch_consistency import pending_edges
    from tap_grid.models import Edge

    targets = set(
        Edge.objects.filter(  # type: ignore[misc]
            from_entity_id=configuration_id, edge_type="CONFIGURES", entity__deleted_at__isnull=True
        ).values_list("to_entity_id", flat=True)
    ) | set(pending_edges(from_id=configuration_id, edge_type="CONFIGURES"))
    return bool(targets) and Emitter.all_objects.filter(entity_id__in=targets).exists()


def configures_a_receiver(configuration_id: Any) -> bool:
    """Whether the run configuration `configuration_id` CONFIGURES a Receiver (live or pending edge)."""
    from tap_cares.models import Receiver
    from tap_grid.batch_consistency import pending_edges
    from tap_grid.models import Edge

    targets = set(
        Edge.objects.filter(  # type: ignore[misc]
            from_entity_id=configuration_id, edge_type="CONFIGURES", entity__deleted_at__isnull=True
        ).values_list("to_entity_id", flat=True)
    ) | set(pending_edges(from_id=configuration_id, edge_type="CONFIGURES"))
    return bool(targets) and Receiver.all_objects.filter(entity_id__in=targets).exists()


def targets_a_receiver(schedule_id: Any) -> bool:
    """Whether schedule `schedule_id`'s live (or pending) SCHEDULED_TARGET ends at a receiver's configuration.

    TAP-IMPLEMENTS: req-tap-cares-receiver-shape@9384489422f4/faa5884e1eaf (enforcement) — a receiver is not schedulable: the
        schedule write check refuses a schedule whose target configuration configures a Receiver.
    """
    from tap_grid.batch_consistency import pending_edges
    from tap_grid.models import Edge

    targets = set(
        Edge.objects.filter(  # type: ignore[misc]
            from_entity_id=schedule_id, edge_type="SCHEDULED_TARGET", entity__deleted_at__isnull=True
        ).values_list("to_entity_id", flat=True)
    ) | set(pending_edges(from_id=schedule_id, edge_type="SCHEDULED_TARGET"))
    return any(configures_a_receiver(t) for t in targets)


def targets_an_emitter(schedule_id: Any) -> bool:
    """Whether schedule `schedule_id`'s live (or pending) SCHEDULED_TARGET ends at an emitter's configuration."""
    from tap_grid.batch_consistency import pending_edges
    from tap_grid.models import Edge

    targets = set(
        Edge.objects.filter(  # type: ignore[misc]
            from_entity_id=schedule_id, edge_type="SCHEDULED_TARGET", entity__deleted_at__isnull=True
        ).values_list("to_entity_id", flat=True)
    ) | set(pending_edges(from_id=schedule_id, edge_type="SCHEDULED_TARGET"))
    return any(configures_an_emitter(t) for t in targets)


def schedule_capability(target: Any, collector_capability: str) -> str:
    """The capability a schedule write needs: `cares.schedule_emitters` for an emitter's configuration.

    `target` is a run configuration's id, or a `Schedule` (judged by the configuration it targets).
    Only an emitter's configuration takes the emitter gate; a collector's and an action's take
    `collector_capability` (req-tap-cares-action-capabilities-2).
    """
    from tap_cares.models import Schedule

    emitter = targets_an_emitter(target.entity_id) if isinstance(target, Schedule) else configures_an_emitter(target)
    return SCHEDULE_EMITTERS if emitter else collector_capability
