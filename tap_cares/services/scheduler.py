"""tap_cares scheduler service.

The scheduler decides *when* a collector should run. It does not own collector
execution — once a tick determines that a schedule should fire, it invokes
`tap_cares.services.run_collection(...)` and lets the collector runtime own
CollectionJob lifecycle.

Two public entry points:

- `create_schedule(...)`  — creates a Schedule and its SCHEDULED_TARGET edge.
- `set_schedule_enabled(...)` — toggles `enabled` and manages `enabled_at`.
- `evaluate_tick(...)`    — evaluates all enabled schedules against the
                            current UTC minute slot and returns the fires
                            this tick produced.

Spec: tap_cares/specs/spec-tap-cares-scheduler.md.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from croniter import croniter
from django.db import transaction
from django.db.models import Q

from tap_auth.capabilities import WRITE_CAPABILITY
from tap_auth.enforcement import authorized, gates_per_operation, requires_capability
from tap_auth.errors import CapabilityDenied
from tap_cares.models import (
    RunConfiguration,
    Schedule,
    ScheduleFire,
    ScheduleFireStatus,
)
from tap_grid.batch import close_batch, create_batch, fail_batch
from tap_grid.caller_context import CallerContext
from tap_grid.models import Batch, BatchStatus, Entity, clamp_to_fields
from tap_grid.services import (
    _create_edge_internal,
    _create_node_internal,
    _patch_node_internal,
    create_edge,
    create_node,
    patch_node,
)
from tap_grid.write_guard import below_pipeline_write

logger = logging.getLogger(__name__)


def _scheduler_ctx(caller_context: CallerContext | None) -> CallerContext:
    """Resolve the acting context for scheduler writes.

    A caller that supplies its own named actor keeps it; otherwise scheduler
    bookkeeping (Schedule/ScheduleFire nodes + edges, and the automated tick)
    runs as the named tap_cares.scheduler program actor — never User=None at the
    service boundary (req-tap-auth-actor-model).
    """
    if caller_context is not None and caller_context.user is not None:
        return caller_context
    from tap_auth.actors import SCHEDULER, get_builtin_actor

    if caller_context is not None:
        return replace(caller_context, user=get_builtin_actor(SCHEDULER))
    return CallerContext(user=get_builtin_actor(SCHEDULER))


# `source` stamped on the batch that carries one schedule fire. The scheduler is a
# named producer, so it names itself rather than falling through to the service
# layer's auto-created scaffolding (tap_grid.services._impl.AUTO_BATCH_SOURCE).
FIRE_BATCH_SOURCE = "tap_cares.scheduler"


class SchedulerError(RuntimeError):
    """Raised when the scheduler service hits an unrecoverable internal state."""


def _open_fire_batch(schedule: Schedule, current_slot: datetime, caller_context: CallerContext) -> Batch:
    """Open the one batch that carries every write of a single schedule fire.

    A fire is one logical decision made of several writes — the ScheduleFire
    node, its HAS_FIRED edge, the terminal status patch, and (when it triggers)
    the TRIGGERED_JOB edge. They share this batch so the fire reads back as one
    unit of work instead of several unrelated ones.

    `create_batch` writes an Entity and a Batch row, so it must sit inside a
    service-write scope. The scheduler's own gate (`cares.run_scheduler`) is not
    a write capability and does not open one, so authorize `grid.write` here —
    the same pattern the table-panel editor uses.
    """
    with authorized(caller_context, WRITE_CAPABILITY, operation="tap_cares.scheduler.open_fire_batch"):
        return create_batch(
            name=f"Schedule fire: {schedule.name} @ {current_slot.isoformat()}",
            description=(
                f"One scheduler decision for {schedule.name!r} at cron slot "
                f"{current_slot.isoformat()}: the fire node, its HAS_FIRED edge, "
                f"and the terminal status transition."
            ),
            source=FIRE_BATCH_SOURCE,
            actor=caller_context.user,
        )


def _fire_ctx(caller_context: CallerContext, batch: Batch) -> CallerContext:
    """The acting context for a fire's writes: the scheduler actor, the fire's batch.

    The same actor `_scheduler_ctx` resolved, now pointed at the fire's batch. The
    fire's writes join a batch `_open_fire_batch` already named, so no batch label
    is carried here (req-grid-service-batch-label-required exempts a joined batch).
    """
    return CallerContext(
        user=caller_context.user, batch_id=str(batch.entity_id), scope_ceiling=caller_context.scope_ceiling
    )


def _unfinished_fire_note(fire: ScheduleFire) -> str:
    """Why this fire's batch should not seal clean — empty when it should.

    Three states, never two (req-tap-cares-scheduler-trigger-provenance-11):

    - the fire reached a terminal status  -> `""`, seal clean;
    - the fire is still `PENDING`         -> say so;
    - the status could NOT BE READ        -> say *that*, and do not guess.

    The third state is the one worth spelling out. Returning "looks fine" when
    the read failed would render absence of evidence as evidence of absence, and
    a batch that closes cleanly because a query failed is the same false
    declaration this work exists to remove — one level down, inside the check
    that was added to catch it. Both non-empty notes seal the batch as FAILED,
    so an unverifiable fire fails closed.
    """
    try:
        fire.refresh_from_db(fields=["status"])
    except Exception:
        logger.exception(
            "[c2c8] scheduler: could not re-read fire %s to check its terminal status",
            fire.entity_id,
        )
        return f"fire {fire.entity_id} terminal status could not be verified"
    if fire.status == ScheduleFireStatus.PENDING.value:
        return f"fire {fire.entity_id} never reached a terminal status (still PENDING)"
    return ""


def _seal_fire_batch(batch: Batch, caller_context: CallerContext, error_message: str = "") -> None:
    """Close the fire's batch (or fail it) so it does not stay open forever.

    An open batch means "in flight"; a fire that has reached a terminal status is
    not.

    Fail-soft, deliberately: this is bookkeeping, and a tick that dies on
    bookkeeping stops the clock for every schedule. A seal failure is logged at
    ERROR with the batch id and the tick continues. That makes it the one path by
    which a scheduler batch can survive `open` — named in the spec rather than
    implied away (req-tap-cares-scheduler-trigger-provenance-9), and observable:
    an open `tap_cares.scheduler` batch older than one tick is a seal that failed.
    """
    if batch.status != BatchStatus.OPEN:
        return
    try:
        with authorized(caller_context, WRITE_CAPABILITY, operation="tap_cares.scheduler.seal_fire_batch"):
            if error_message:
                fail_batch(batch, error_message)
            else:
                close_batch(batch)
    except Exception:
        logger.exception(
            "[b594] scheduler: could not seal fire batch %s; it stays open",
            batch.entity_id,
        )


def _floor_to_minute(dt: datetime) -> datetime:
    """Truncate a datetime to minute precision in UTC."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    else:
        dt = dt.astimezone(UTC)
    return dt.replace(second=0, microsecond=0)


def _matches_slot(cron_expression: str, slot: datetime) -> bool:
    """True if the cron expression matches the given UTC minute slot.

    croniter.match accepts a datetime and returns True if it lies on a
    matching slot at minute precision.
    """
    return croniter.match(cron_expression, slot)


def _missed_count(
    cron_expression: str,
    lower_bound: datetime | None,
    current_slot: datetime,
) -> int:
    """Count cron slots strictly between lower_bound and current_slot.

    Uses croniter to iterate matching slots (req-tap-cares-scheduler-missed-count-5).
    Returns 0 when lower_bound is None (brand-new schedule's first fire).
    """
    if lower_bound is None:
        return 0
    if lower_bound >= current_slot:
        return 0
    itr = croniter(cron_expression, lower_bound)
    count = 0
    while True:
        nxt = itr.get_next(datetime)
        if nxt.tzinfo is None:
            nxt = nxt.replace(tzinfo=UTC)
        if nxt >= current_slot:
            break
        count += 1
        # Defensive bound: even an every-minute schedule walking a full year
        # is only ~525k slots. A runaway loop here would be a croniter bug.
        if count > 1_000_000:
            raise SchedulerError(
                f"missed_count exceeded 1,000,000 walking {cron_expression!r} "
                f"from {lower_bound} to {current_slot}; aborting"
            )
    return count


def _target_configuration(schedule: Schedule) -> tuple[Any, RunConfiguration]:
    """Resolve the one run configuration a schedule targets, and the collector or emitter it configures.

    v0 requires exactly one SCHEDULED_TARGET edge per Schedule (req-tap-cares-scheduler-edges-2).
    A target that is not a live run configuration, or one that configures no collector, fails
    loudly at every due slot and is never retargeted (req-tap-cares-runconfig-mode-switch-3). The
    resolution is `tap_cares.run_configuration_status.resolve_schedule_target`, which the pages read
    too; here a problem is raised.
    """
    from tap_cares.run_configuration_status import resolve_schedule_target

    config, found, problem = resolve_schedule_target(schedule)
    if problem or config is None or found is None:
        raise SchedulerError(problem)
    return found, config


def _active_run_count(schedule: Schedule) -> int:
    """Count in-flight runs triggered by this schedule (req-tap-cares-scheduler-concurrency-2).

    The count is `tap_cares.run_configuration_status.active_runs_of`, the one predicate the
    scheduler's overlap check and the public `schedule_active_runs` read share.
    """
    from tap_cares.run_configuration_status import active_runs_of

    return active_runs_of(schedule)


def _entity_id(value: Any, what: str) -> uuid.UUID:
    """`value` as an entity id; a `SchedulerError` naming `what` when it is not one."""
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except ValueError:
        raise SchedulerError(f"{value!r} is not a {what} entity id") from None


def _requester(caller_context: CallerContext | None) -> Any:
    """The user whose authority a schedule write is made on: the caller's own, or the ambient one."""
    from tap_auth.enforcement import _resolve_caller_context

    resolved = _resolve_caller_context({"caller_context": caller_context})
    return resolved.user if resolved is not None else None


def _as_requested(ctx: CallerContext, requested_by: Any, operation: str, description: str) -> CallerContext:
    """`ctx` with the batch it mints saying who asked for the write (req-tap-cares-scheduler-command).

    A schedule write is made as the scheduler program actor after the caller was authorized, so
    an operator holding only a schedule capability needs no `grid.write`; the batch's actor is
    therefore the scheduler. Who asked rides on that batch, as an arming's operator rides on its
    audit batch: in the description, and under the reserved `schedule_write` metadata key, which
    only core supplies. A write that joins a batch the caller bound adds nothing to it.
    """
    from tap_cares.run_record import SCHEDULE_WRITE_KEY

    if requested_by is None:
        return replace(ctx, batch_description=description)
    username = getattr(requested_by, "username", None) or ""
    record = {
        "operation": operation,
        "requested_by": username,
        "requested_by_id": getattr(requested_by, "pk", None),
        "at": datetime.now(UTC).isoformat(),
    }
    return replace(
        ctx,
        batch_description=f"{description} Requested by {username!r}.",
        batch_metadata={**dict(ctx.batch_metadata or {}), SCHEDULE_WRITE_KEY: record},
    )


class ScheduleTargetRefused(CapabilityDenied):
    """A schedule write by entity id, refused without saying whether the target exists.

    One message per operation, whatever the target: it names both capabilities the operation can
    need and no id (req-tap-cares-scheduler-command-4).
    """

    reason = "schedule_target_refused"

    def __init__(self, operation: str, ordinary_capability: str) -> None:
        from tap_cares.schedule_consistency import SCHEDULE_EMITTERS

        super().__init__(
            "the caller may not make this change to this target, or the target does not exist; "
            f"{operation} needs {ordinary_capability}, or {SCHEDULE_EMITTERS} for an emitter's configuration"
        )


def _resolve_target(
    caller_context: CallerContext | None,
    model: type[Any],
    entity_id: uuid.UUID,
    *,
    what: str,
    ordinary_capability: str,
    operation: str,
) -> Any:
    """The live `model` row `entity_id` names, for a caller who gave an id; or a refusal that tells them no more.

    The row and the capability it needs are read as the scheduler program actor (a lookup, not a
    decision), as the gate's own lookup is. What the caller is then told depends on what they
    could learn anyway (req-tap-cares-scheduler-command-4):

    - **Entitled to know what exists**: a caller holding `grid.read`, who can read every schedule
      and configuration already, or holding both capabilities the operation can need, for whom
      every target that exists is one they may change. They get the row (the gate then decides,
      and names the capability if it refuses) or, for an id that names nothing, "no such".
    - **Anyone else** gets the row only when they hold the capability that row needs. Otherwise
      they get `ScheduleTargetRefused`, the same for a target they may not change and for an id
      that names nothing, so neither can be told from the other.

    No gate is loosened: a caller handed the row here is still authorized by `_schedule_gate`.
    """
    from tap_auth import policy
    from tap_auth.actors import SCHEDULER, acting_as, get_builtin_actor
    from tap_auth.capabilities import READ_CAPABILITY
    from tap_auth.enforcement import _resolve_caller_context
    from tap_cares.schedule_consistency import SCHEDULE_EMITTERS, schedule_capability

    scheduler = get_builtin_actor(SCHEDULER)
    with acting_as(scheduler), authorized(CallerContext(user=scheduler), READ_CAPABILITY, operation=operation):
        row = model.objects.filter(entity_id=entity_id).first()
        required = (
            schedule_capability(row if isinstance(row, Schedule) else entity_id, ordinary_capability)
            if row is not None
            else ordinary_capability
        )
    caller = _resolve_caller_context({"caller_context": caller_context})
    entitled = policy.can(caller, READ_CAPABILITY) or (
        policy.can(caller, ordinary_capability) and policy.can(caller, SCHEDULE_EMITTERS)
    )
    if row is not None and (entitled or policy.can(caller, required)):
        return row
    if row is None and entitled:
        raise SchedulerError(f"no {what} has id {entity_id}")
    # One denial is recorded, and it says no more than the refusal does. The denial log goes to
    # the console, which is the operator's own terminal when a management command runs, so a
    # record naming the capability this target needs, or the id, would tell the caller what the
    # refusal withholds. The record names the operation and both capabilities it can need.
    policy._log_denial(
        caller,
        f"{ordinary_capability} or {SCHEDULE_EMITTERS}",
        operation,
        what,
        None,
        ScheduleTargetRefused.reason,
    )
    raise ScheduleTargetRefused(operation, ordinary_capability)


@gates_per_operation
def create_schedule(
    *,
    name: str,
    cron_expression: str,
    run_configuration: RunConfiguration | uuid.UUID | str,
    description: str = "",
    enabled: bool = True,
    max_active_runs: int = 1,
    caller_context: CallerContext | None = None,
) -> Schedule:
    """Create a Schedule and its SCHEDULED_TARGET edge to one run configuration (see `_create_schedule`).

    Gated on `cares.manage_schedules`, or `cares.schedule_emitters` when the configuration
    configures an emitter (req-tap-cares-runconfig-capabilities-3, req-tap-cares-v0-emitter-22).

    `run_configuration` is the configuration or its entity id. A caller who gives an id is told
    whether it exists only where they could learn that anyway (`_resolve_target`,
    req-tap-cares-scheduler-command-4); to such a caller an id that names no live configuration
    is a `SchedulerError`, and to any other it is the same `ScheduleTargetRefused` as a
    configuration they may not schedule.
    """
    target: RunConfiguration = (
        run_configuration
        if isinstance(run_configuration, RunConfiguration)
        else _resolve_target(
            caller_context,
            RunConfiguration,
            _entity_id(run_configuration, "run configuration"),
            what="run configuration",
            ordinary_capability="cares.manage_schedules",
            operation="create_schedule",
        )
    )
    requested_by = _requester(caller_context)
    with _schedule_gate(caller_context, target.entity_id, "cares.manage_schedules", "create_schedule"):
        return _create_schedule(
            name=name,
            cron_expression=cron_expression,
            run_configuration=target,
            description=description,
            enabled=enabled,
            max_active_runs=max_active_runs,
            caller_context=caller_context,
            requested_by=requested_by,
        )


def _create_schedule(
    *,
    name: str,
    cron_expression: str,
    run_configuration: RunConfiguration,
    description: str = "",
    enabled: bool = True,
    max_active_runs: int = 1,
    caller_context: CallerContext | None = None,
    requested_by: Any = None,
) -> Schedule:
    """Create a Schedule and its SCHEDULED_TARGET edge to one run configuration.

    A schedule names only the configuration (req-tap-cares-runconfig-selection-1): no revision, no
    code version, no settings. The scheduler runs the component the configuration CONFIGURES, with it.

    Cron validation happens at write time (Schedule.validate() runs croniter
    on every save — req-tap-cares-scheduler-model-7). `enabled_at` is stamped
    automatically by Schedule.save() when `enabled=True`
    (req-tap-cares-scheduler-model-8); not passed in the payload because the
    field is scheduler-owned and intentionally absent from FIELD_CRUD_SCHEMA.
    """
    ctx = _scheduler_ctx(caller_context)

    payload: dict[str, Any] = {
        "name": name,
        "description": description,
        "enabled": enabled,
        "cron_expression": cron_expression,
        "max_active_runs": max_active_runs,
    }

    # The schedule and its SCHEDULED_TARGET edge are one change, so they land in one
    # batch: the node write mints it (or joins a batch the caller bound) and the edge
    # write joins it. The label rides on the context, so it names a minted batch and
    # is ignored by a joined one (req-grid-service-batch-label-required).
    from tap_cares.run_record import BATCH_KEYS_OWNER
    from tap_grid.caller_context import supplying_reserved_batch_metadata

    with supplying_reserved_batch_metadata(BATCH_KEYS_OWNER):
        result = create_node(
            "schedule",
            payload,
            caller_context=_as_requested(
                replace(ctx, batch_name=f"Create schedule: {name}"),
                requested_by,
                "create_schedule",
                f"Scheduler: create schedule {name!r} ({cron_expression}) "
                f"targeting run configuration {run_configuration.name!r}.",
            ),
        )
    if not result.success:
        raise SchedulerError(f"create_schedule failed: {[(e.code, e.message) for e in result.errors]}")

    schedule = Schedule.objects.get(entity_id=result.entity_id)
    create_edge(
        from_entity=schedule.entity,
        to_entity=run_configuration.entity,
        edge_type="SCHEDULED_TARGET",
        caller_context=replace(ctx, batch_id=result.batch_id),
    )
    return schedule


def _schedule_gate(caller_context: CallerContext | None, target: Any, collector_capability: str, operation: str) -> Any:
    """Authorize the caller for this schedule write, and scope the body to that decision, as
    `@requires_capability` does: `cares.schedule_emitters` when the target configuration configures
    an emitter, otherwise `collector_capability`, which gates a collector's schedule and an action's
    alike (req-tap-cares-v0-emitter-22, req-tap-cares-action-capabilities-2)."""
    from tap_auth.actors import SCHEDULER, acting_as, get_builtin_actor
    from tap_auth.capabilities import READ_CAPABILITY
    from tap_auth.enforcement import _resolve_caller_context
    from tap_cares.schedule_consistency import schedule_capability
    from tap_grid.write_guard import gated_body

    # Which gate applies is read from the graph as the scheduler program actor (a lookup, not a
    # decision); the decision is then made for the caller.
    scheduler = get_builtin_actor(SCHEDULER)
    with acting_as(scheduler), authorized(CallerContext(user=scheduler), READ_CAPABILITY, operation=operation):
        capability = schedule_capability(target, collector_capability)
    from contextlib import ExitStack

    stack = ExitStack()
    stack.enter_context(authorized(_resolve_caller_context({"caller_context": caller_context}), capability, operation=operation))
    stack.enter_context(gated_body(capability))
    # The body's own reads (the schedule it just wrote, the target's edges) are the scheduler's
    # bookkeeping, made on the authorized caller's behalf: an actor holding only the scheduling
    # capability needs no grid.read to schedule.
    stack.enter_context(acting_as(scheduler))
    stack.enter_context(authorized(CallerContext(user=scheduler), READ_CAPABILITY, operation=operation))
    return stack


@gates_per_operation
def set_schedule_enabled(
    schedule: Schedule | uuid.UUID | str,
    enabled: bool,
    *,
    caller_context: CallerContext | None = None,
) -> Schedule:
    """Toggle a schedule's `enabled` flag (see `_set_schedule_enabled`).

    Gated on `cares.toggle_schedules`, or `cares.schedule_emitters` when the schedule targets an
    emitter's configuration (req-tap-cares-v0-emitter-22).

    `schedule` is the schedule or its entity id. A caller who gives an id is told whether it exists
    only where they could learn that anyway (`_resolve_target`, req-tap-cares-scheduler-command-4).
    """
    target: Schedule = (
        schedule
        if isinstance(schedule, Schedule)
        else _resolve_target(
            caller_context,
            Schedule,
            _entity_id(schedule, "schedule"),
            what="schedule",
            ordinary_capability="cares.toggle_schedules",
            operation="set_schedule_enabled",
        )
    )
    requested_by = _requester(caller_context)
    with _schedule_gate(caller_context, target, "cares.toggle_schedules", "set_schedule_enabled"):
        return _set_schedule_enabled(target, enabled, caller_context=caller_context, requested_by=requested_by)


def _set_schedule_enabled(
    schedule: Schedule,
    enabled: bool,
    *,
    caller_context: CallerContext | None = None,
    requested_by: Any = None,
) -> Schedule:
    """Toggle a schedule's `enabled` flag, updating `enabled_at` on transitions.

    Transitioning False -> True sets `enabled_at` to the current UTC time so
    the missed-count walk's lower bound excludes the disabled stretch
    (req-tap-cares-scheduler-missed-count-4).

    The `enabled` flip goes through `patch_node` so the policy change shows
    up in history. The `enabled_at` stamp on transitions goes through direct
    ORM `.update()` because the field is scheduler-owned and intentionally
    absent from FIELD_CRUD_SCHEMA (same pattern as `last_schedule_fired` in
    the atomic claim). The two writes are wrapped in one transaction so a
    failure between them doesn't leave the schedule with a stale cursor.
    """
    ctx = _scheduler_ctx(caller_context)
    transitioning = enabled and not schedule.enabled

    from tap_cares.run_record import BATCH_KEYS_OWNER
    from tap_grid.caller_context import supplying_reserved_batch_metadata

    with transaction.atomic(), supplying_reserved_batch_metadata(BATCH_KEYS_OWNER):
        result = patch_node(
            schedule.entity_id,
            {"enabled": enabled},
            caller_context=_as_requested(
                replace(ctx, batch_name=f"{'Enable' if enabled else 'Disable'} schedule: {schedule.name}"),
                requested_by,
                "enable_schedule" if enabled else "disable_schedule",
                f"Scheduler: set schedule {schedule.name!r} enabled={enabled}.",
            ),
        )
        if not result.success:
            raise SchedulerError(f"set_schedule_enabled failed: " f"{[(e.code, e.message) for e in result.errors]}")
        if transitioning:
            # The scheduler's own cursor, not a user-editable field: a named below-pipeline
            # writer, open under this function's cares.toggle_schedules gate. It runs as the
            # caller who toggled the schedule, not as the scheduler program actor.
            with below_pipeline_write("scheduler_cursor"):
                Schedule.objects.filter(pk=schedule.pk).update(
                    enabled_at=datetime.now(UTC)
                )  # TAP-WRITE-COV: scheduler cursor (enabled_at) under the caller's cares.toggle_schedules gate
    schedule.refresh_from_db()
    return schedule


def _claim_and_create_fire(
    schedule: Schedule,
    current_slot: datetime,
    missed: int,
    fired_at: datetime,
    caller_context: CallerContext,
) -> tuple[ScheduleFire, Batch] | None:
    """Stage 1: atomic claim + the fire's batch + provisional PENDING fire + HAS_FIRED edge.

    Returns `(fire, batch)` if the claim succeeded; None if another worker won
    the race (req-tap-cares-scheduler-dedupe). The batch is opened *after* the
    claim wins, never before — a loser must not leave an empty batch behind.
    Everything here shares the batch's transaction, so a failed fire rolls the
    batch back with it.
    """
    with transaction.atomic():
        # The claim is the scheduler's own cursor and must be one SQL UPDATE: a named
        # below-pipeline writer, open under evaluate_tick's cares.run_scheduler gate.
        # `all_objects`, not the live manager: the live manager's join to the spine turns this UPDATE
        # into `WHERE id IN (SELECT ... WHERE last_schedule_fired < slot)`, and under READ COMMITTED
        # PostgreSQL re-checks only `id IN (...)` after waiting on the row lock, not the subquery's
        # predicate. Two scheduler processes racing one slot then both claimed it and fired twice
        # (found by test_scheduler_scenarios, two schedulers racing one slot). A plain predicate on
        # the target row is re-checked against the committed version, so exactly one claim wins.
        # The schedule was read live by evaluate_tick, so retirement needs no re-check here.
        with below_pipeline_write("scheduler_cursor"):
            claimed = (
                Schedule.all_objects.filter(  # type: ignore[misc]
                    pk=schedule.pk
                )  # TAP-WRITE-COV: atomic compare-and-set claim must be one SQL UPDATE (req-tap-cares-scheduler-dedupe)
                .filter(Q(last_schedule_fired__lt=current_slot) | Q(last_schedule_fired__isnull=True))
                .update(last_schedule_fired=current_slot)
            )
        if claimed == 0:
            return None

        batch = _open_fire_batch(schedule, current_slot, caller_context)
        fire_context = _fire_ctx(caller_context, batch)

        fire_result = _create_node_internal(  # TAP-AUTHZ-COV: bound tap_cares.scheduler via _scheduler_ctx, carried into the fire's batch by _fire_ctx; grid.write re-checked at the write backstop
            "schedule_fire",
            {
                # Clamped: `Schedule.name` is itself 255, so this composite
                # overflows `ScheduleFire.name` for any long-named schedule — and
                # it is built inside the claim transaction, so the overflow rolls
                # the claim back and the schedule fails identically on every tick,
                # never firing at all. (Predates the fire-batch work; the batch
                # name has the same shape and is clamped in `create_batch`.)
                "name": clamp_to_fields(
                    f"{schedule.name} fire {current_slot.isoformat()}",
                    (ScheduleFire, "name"),
                    (Entity, "name"),
                ),
                "description": (
                    f"Scheduler decision for {schedule.name!r} at cron " f"slot {current_slot.isoformat()}."
                ),
                "scheduled_for": current_slot.isoformat(),
                "fired_at": fired_at.isoformat(),
                "missed_count": missed,
                "status": ScheduleFireStatus.PENDING.value,
                "summary": "",
            },
            caller_context=fire_context,
        )
        if not fire_result.success:
            raise SchedulerError(f"ScheduleFire create failed: " f"{[(e.code, e.message) for e in fire_result.errors]}")
        fire = ScheduleFire.objects.get(entity_id=fire_result.entity_id)

        _create_edge_internal(  # TAP-AUTHZ-COV: bound tap_cares.scheduler via _scheduler_ctx, carried into the fire's batch by _fire_ctx; grid.write re-checked at the write backstop
            from_entity=schedule.entity,
            to_entity=fire.entity,
            edge_type="HAS_FIRED",
            caller_context=fire_context,
        )
        return fire, batch


def _finalize_fire_skipped(
    fire: ScheduleFire,
    summary: str,
    caller_context: CallerContext,
) -> None:
    """Stage 2 SKIPPED transition. PENDING -> SKIPPED with a summary."""
    result = _patch_node_internal(  # TAP-AUTHZ-COV: bound tap_cares.scheduler via _scheduler_ctx, carried into the fire's batch by _fire_ctx; grid.write re-checked at the write backstop
        fire.entity_id,
        {"status": ScheduleFireStatus.SKIPPED.value, "summary": summary},
        caller_context=caller_context,
    )
    if not result.success:
        logger.exception(
            "[14b5] scheduler: SKIPPED patch failed for fire %s: %s",
            fire.entity_id,
            result.errors,
        )


def _finalize_fire_failed(
    fire: ScheduleFire,
    summary: str,
    caller_context: CallerContext,
) -> None:
    """Stage 2 FAILED transition. PENDING -> FAILED with a summary."""
    result = _patch_node_internal(  # TAP-AUTHZ-COV: bound tap_cares.scheduler via _scheduler_ctx, carried into the fire's batch by _fire_ctx; grid.write re-checked at the write backstop
        fire.entity_id,
        {"status": ScheduleFireStatus.FAILED.value, "summary": summary},
        caller_context=caller_context,
    )
    if not result.success:
        logger.exception(
            "[cd53] scheduler: FAILED patch failed for fire %s: %s",
            fire.entity_id,
            result.errors,
        )


def _finalize_fire_triggered(
    fire: ScheduleFire,
    job: Any,
    summary: str,
    caller_context: CallerContext,
) -> None:
    """Stage 2 TRIGGERED transition: status patch + the trigger edge of the run's kind
    (TRIGGERED_JOB, TRIGGERED_EMISSION, TRIGGERED_ACTION or TRIGGERED_WORKFLOW).

    Wrapped in one transaction so the status and the edge cannot diverge.
    """
    with transaction.atomic():
        result = _patch_node_internal(  # TAP-AUTHZ-COV: bound tap_cares.scheduler via _scheduler_ctx, carried into the fire's batch by _fire_ctx; grid.write re-checked at the write backstop
            fire.entity_id,
            {"status": ScheduleFireStatus.TRIGGERED.value, "summary": summary},
            caller_context=caller_context,
        )
        if not result.success:
            raise SchedulerError(
                f"TRIGGERED patch failed for fire {fire.entity_id}: " f"{[(e.code, e.message) for e in result.errors]}"
            )
        from tap_cares.models import ActionJob, CollectionJob, EmissionJob, WorkflowJob

        # Each kind of run is matched explicitly: nothing falls through to the collector's edge.
        if isinstance(job, CollectionJob):
            edge_type = "TRIGGERED_JOB"
        elif isinstance(job, EmissionJob):
            edge_type = "TRIGGERED_EMISSION"
        elif isinstance(job, ActionJob):
            edge_type = "TRIGGERED_ACTION"
        elif isinstance(job, WorkflowJob):
            edge_type = "TRIGGERED_WORKFLOW"
        else:
            raise SchedulerError(
                f"fire {fire.entity_id} triggered a {type(job).__name__}, which is no collection, emission, "
                "action or workflow job; no trigger edge names it"
            )
        _create_edge_internal(  # TAP-AUTHZ-COV: bound tap_cares.scheduler via _scheduler_ctx, carried into the fire's batch by _fire_ctx; grid.write re-checked at the write backstop
            from_entity=fire.entity,
            to_entity=job.entity,
            edge_type=edge_type,
            caller_context=caller_context,
        )


@requires_capability("cares.run_scheduler")
def evaluate_tick(
    now: datetime | None = None,
    *,
    caller_context: CallerContext | None = None,
) -> list[ScheduleFire]:
    """Evaluate all enabled schedules against the current UTC minute slot.

    Returns the fires this tick produced (zero or more). The list reflects
    fires whose Stage 1 claim succeeded — Stage 2 transitions may have
    already updated them to TRIGGERED, SKIPPED, or FAILED by the time this
    function returns.

    Caller (Huey periodic task) invokes this once per minute. Multiple workers
    may race: the atomic claim in Stage 1 guarantees one fire per slot.

    TAP-IMPLEMENTS: req-tap-cares-workflow-schedule@46a3b4a50cf9/e9d2e700e026 (derivation) —
        the one dispatch of a due schedule: a target configuration that configures a Workflow starts
        through run_workflow as the scheduler, and a start refused at the limit is recorded as skipped.
    """
    ctx = _scheduler_ctx(caller_context)
    wallclock = now if now is not None else datetime.now(UTC)
    current_slot = _floor_to_minute(wallclock)

    # Reconcile before any schedule's _active_run_count is read this tick
    # (unified-systems-com/tap#471): a stale running job left by a dead worker reads as "still
    # active" otherwise, and the guard blocks every fire on it forever rather than for one tick.
    # One sweep closes every run type, collection jobs and emissions included, and dispatches their
    # pending clean-ups (req-tap-cares-run-mopup, req-tap-cares-run-collection-job-3).
    from tap_cares.run_lifecycle import mop_up

    closed = mop_up()
    if closed:
        logger.error("[1e6b] scheduler: mop-up closed %d run(s): %s", len(closed), closed)

    fires: list[ScheduleFire] = []

    enabled_schedules = list(Schedule.objects.filter(enabled=True))
    for schedule in enabled_schedules:
        if not _matches_slot(schedule.cron_expression, current_slot):
            continue

        # Compute the missed-count lower bound: max(last_schedule_fired, enabled_at)
        lower_bound: datetime | None = None
        for candidate in (schedule.last_schedule_fired, schedule.enabled_at):
            if candidate is None:
                continue
            if lower_bound is None or candidate > lower_bound:
                lower_bound = candidate

        missed = _missed_count(schedule.cron_expression, lower_bound, current_slot)

        # Stage 1: atomic claim + fire batch + PENDING fire + HAS_FIRED edge.
        try:
            claim = _claim_and_create_fire(
                schedule=schedule,
                current_slot=current_slot,
                missed=missed,
                fired_at=wallclock,
                caller_context=ctx,
            )
        except Exception:
            logger.exception(
                "[0cd1] scheduler: Stage 1 failed for schedule %s slot %s",
                schedule.entity_id,
                current_slot.isoformat(),
            )
            continue

        if claim is None:
            # Duplicate slot — another worker won the claim. No-op.
            continue
        fire, batch = claim
        fires.append(fire)

        # Every Stage 2 write rides the fire's batch, and the batch is sealed on
        # the way out of this fire however it ends — a fire that reached a
        # terminal status is not in flight, so its batch must not stay open.
        fire_context = _fire_ctx(ctx, batch)
        batch_error = ""

        # Stage 2: concurrency check + dispatch (outside the claim transaction).
        try:
            active = _active_run_count(schedule)
            if active >= schedule.max_active_runs:
                _finalize_fire_skipped(
                    fire,
                    f"Skipped: max_active_runs reached ({active} active).",
                    fire_context,
                )
                continue

            component, configuration = _target_configuration(schedule)
            try:
                # Local import: scheduler.py lives inside the tap_cares.services package
                # now, and run_collection is defined in the package __init__ — a top-level
                # import would be circular at package initialization. Imported at the use
                # site (the established lazy-import pattern in this app).
                # `ctx`, not `fire_context`: the collection run is its own unit of
                # work and owns its own batches. Only the scheduler's decision
                # belongs in the fire's batch.
                # Dispatch on the type of the component the configuration configures
                # (req-tap-cares-v0-emitter, Scheduling); a schedule is the standing policy that
                # authorizes an armed emitter's sends, and arming still decides whether it sends.
                # Each kind is matched explicitly: nothing falls through to the collector's path.
                from tap_cares.models import Action, Collector, Emitter, Workflow
                from tap_cares.services import run_collection

                job: Any
                if isinstance(component, Collector):
                    job = run_collection(component, run_configuration=configuration, caller_context=ctx)
                elif isinstance(component, Emitter):
                    from tap_cares.services import run_emission

                    job = run_emission(component, dry_run=False, run_configuration=configuration, caller_context=ctx)
                elif isinstance(component, Action):
                    # The scheduler's program actor is the run's requester (req-tap-cares-action-job-4);
                    # the run itself executes as the action actor.
                    from tap_cares.services import run_action

                    job = run_action(component, run_configuration=configuration, caller_context=ctx)
                elif isinstance(component, Workflow):
                    # The scheduler's program actor is the run's requester, as for an action, so each step
                    # start is checked against it (Q69a); the run itself executes as the workflow actor.
                    from tap_cares.services import run_workflow

                    job = run_workflow(component, run_configuration=configuration, caller_context=ctx)
                else:
                    raise TypeError(
                        f"a schedule's configuration configures a {type(component).__name__}, "
                        "which is no collector, emitter, action or workflow"
                    )
            except Exception as exc:  # noqa: BLE001
                logger.exception(
                    "[48df] scheduler: the run raised for schedule %s",
                    schedule.entity_id,
                )
                from tap_cares.models import Action as _Action
                from tap_cares.models import Emitter as _Emitter
                from tap_cares.models import Workflow as _Workflow

                if isinstance(component, _Emitter):
                    verb = "run_emission"
                elif isinstance(component, _Action):
                    verb = "run_action"
                elif isinstance(component, _Workflow):
                    verb = "run_workflow"
                else:
                    verb = "run_collection"
                batch_error = f"{verb} failed: {type(exc).__name__}: {exc}"
                _finalize_fire_failed(
                    fire,
                    f"Scheduler error: {type(exc).__name__}: {exc}",
                    fire_context,
                )
                continue

            if job.refusal_reason:
                # At a limit: the run is refused and recorded on its own closed job; the fire is
                # skipped naming the blocking run, never queued or caught up later (-concurrency-7).
                _finalize_fire_skipped(fire, f"Skipped: {getattr(job, 'summary', '') or job.failure}", fire_context)
                continue
            _finalize_fire_triggered(
                fire,
                job,
                f"Triggered run for {schedule.name!r}.",
                fire_context,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "[9f18] scheduler: Stage 2 failed for fire %s",
                fire.entity_id,
            )
            batch_error = f"Stage 2 failed: {type(exc).__name__}: {exc}"
            try:
                _finalize_fire_failed(
                    fire,
                    f"Scheduler error: {type(exc).__name__}: {exc}",
                    fire_context,
                )
            except Exception:
                logger.exception(
                    "[0b38] scheduler: even fire FAILED patch failed for %s",
                    fire.entity_id,
                )
        finally:
            # A fire that is still PENDING here never had its terminal patch
            # land (Stage 2 raised and so did the FAILED patch); a fire whose
            # status cannot be read is not known to be either. Seal the batch
            # regardless — never leave it open — but carry the reason, so the
            # batch is never a record that quietly contradicts its own fire.
            if note := _unfinished_fire_note(fire):
                batch_error = f"{batch_error}; {note}" if batch_error else note
            _seal_fire_batch(batch, ctx, batch_error)

    return fires
