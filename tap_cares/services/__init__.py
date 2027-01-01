"""tap_cares orchestration services.

`run_collection` is the public entry point for starting a collector run. It
opens the on-grid CollectionJob through `open_run` (the one opener of every run,
req-tap-cares-run-helper; a start refused at its limit is one closed record), links it to the Collector via HAS_COLLECTION_JOB through `_create_edge_internal`
(HAS_COLLECTION_JOB is an internal-only edge type), then enqueues the Django Task that will execute
the registered collector class.

Per `req-tap-cares-collector-job-sole-writer`, the task body owns all
post-creation writes to CollectionJob — `run_collection` does not write to the
row again after handing off to `.enqueue()`.

Spec: req-tap-cares-collector-run-collection (spec-tap-cares-collector.md).
"""

from __future__ import annotations

import dataclasses
import logging
import time
import uuid
from datetime import UTC, datetime
from typing import Any, cast

from django.db import transaction

from tap import serving
from tap.secret_masker import mask, safe_exception_text
from tap_auth.capabilities import WRITE_CAPABILITY
from tap_auth.enforcement import authorized, requires_capability
from tap_cares.collectors.config import CollectorConfig
from tap_cares.collectors.readiness import (
    CollectorReadinessStatus,
    CollectorSelfTestResult,
    check_fail,
)
from tap_cares.exceptions import CollectorNotFoundError
from tap_cares.models import (
    CollectionJob,
    CollectionJobRunMode,
    Collector,
)
from tap_cares.registry import get_collector
from tap_cares.run_report import core_report, sanitize
from tap_cares.runs import TERMINAL_RUN_STATUSES, ClosedBy, RunConclusion, RunStatus
from tap_cares.tasks import run_collector
from tap_grid.batch import close_batch, create_batch, fail_batch
from tap_grid.caller_context import CallerContext
from tap_grid.models import Batch, BatchStatus
from tap_grid.reconcile import RUN_CONFIG_KEY
from tap_grid.services import _create_edge_internal, _create_node_internal, _patch_node_internal

logger = logging.getLogger(__name__)

# `source` stamped on the batch that carries one CollectionJob's own lifecycle
# writes. The collector runtime is a named producer, so it names itself rather
# than falling through to the service layer's auto-created scaffolding
# (tap_grid.services._impl.AUTO_BATCH_SOURCE).
LIFECYCLE_BATCH_SOURCE = "tap_cares.collector"

# CollectionJob statuses at which the run is over and its lifecycle batch may be
# sealed: the run convention's terminal states (req-tap-cares-run-collection-job).
# Anything else means the job is still in flight — or that the worker holding it
# died, which the run mop-up closes, not this module.
_TERMINAL_JOB_STATUSES = tuple(s.value for s in TERMINAL_RUN_STATUSES)

# Gateway export manifest (spec-service-layer-boundary.md req-service-boundary-contract-surface):
# the reviewable list of gated operations, and nothing else. Every name here carries a
# capability gate — the service-boundary guard fails the build on any ungated entry, and on
# any ungated public function defined in a gateway module (this __init__ + the scheduler
# submodule) whether or not it is listed. The scheduler ops are defined in the scheduler
# gateway submodule and re-exported below.
__all__ = [
    # Collector-execution ops (defined here)
    "run_collection",
    "self_test_collector",
    "fire_collector_and_await",
    # Configuration service (defined in services/run_configuration.py, re-exported below)
    "create_run_configuration",
    "update_run_configuration",
    "delete_run_configuration",
    # Run-configuration reads for the web surfaces (services/run_configuration_status.py)
    "run_status",
    "runs_of_configuration",
    "configuration_revisions",
    "configuration_state",
    "configuration_states",
    "admission_blocker",
    "schedule_target",
    "configurations_by_id",
    "schedule_active_runs",
    # Emitter ops (defined in services/emission.py, re-exported below)
    "run_emission",
    "arm_emitter",
    # Action ops (defined in services/action.py, re-exported below)
    "run_action",
    "run_workflow",
    # Scheduler ops (defined in services/scheduler.py, re-exported below)
    "create_schedule",
    "set_schedule_enabled",
    "evaluate_tick",
]

# Loud, self-diagnosing detail for the RUNNER_UNAVAILABLE readiness failure.
# This failure is most often NOT a real misconfiguration: the Steady Queue
# supervisor is long-lived and forks workers from its boot-time memory image,
# and Steady Queue does not hot-reload (req-tap-cares-task-backend-deployment-3).
# A collector registered AFTER the supervisor booted is therefore absent from
# every worker it forks, surfacing here as a confusing mid-job failure on a
# collector that demonstrably works from a fresh `manage.py` process. Name the
# likely cause and the one-line fix at the point of failure rather than leaving
# the next operator to rediscover it. (Resolution stays trusted-startup only —
# this never imports from Collector node data; see
# req-tap-cares-collector-registry-6.)
_RUNNER_UNAVAILABLE_DETAIL = (
    "No collector runner is registered for {key!r} in this worker process. "
    "If this collector exists in the codebase, the most likely cause is a "
    "stale Steady Queue supervisor: it forks workers from its boot-time image "
    "and does not hot-reload (req-tap-cares-task-backend-deployment-3), so a "
    "collector registered after the supervisor started is absent from every "
    "worker it forks. Fix: restart the supervisor to pick up newly-registered "
    "collectors — `scripts/dc restart web`. If the collector genuinely does "
    "not exist in the codebase, this is a real Collector-node misconfiguration."
)
_RUNNER_UNAVAILABLE_SUMMARY = (
    "Collector runner is not registered in this worker process — most likely a "
    "stale Steady Queue supervisor; restart it: `scripts/dc restart web` "
    "(req-tap-cares-task-backend-deployment-3)."
)


def _masked_self_test(result: CollectorSelfTestResult) -> CollectorSelfTestResult:
    """`result` with its summary, every check message and every context string masked.

    The result classes are frozen, so this rebuilds them. Contexts go through the run report's
    `sanitize` (req-tap-cares-run-report-6): every string at any depth, mapping keys included, and
    everything under a sensitive key name. Codes, statuses and doc references are the collector's
    identifiers, not free text, and pass through.
    """
    checks = tuple(
        dataclasses.replace(check, message=mask(check.message), context=sanitize(dict(check.context)))
        for check in result.checks
    )
    return dataclasses.replace(
        result, summary=mask(result.summary), checks=checks, context=sanitize(dict(result.context))
    )


@requires_capability("cares.self_test_collectors")
def self_test_collector(
    collector: Collector,
    *,
    config: CollectorConfig | None,
    caller_context: CallerContext | None = None,
) -> CollectorSelfTestResult:
    """Run a collector's readiness self-test and return a normalized result.

    Single caller-facing entry point (req-tap-cares-collector-self-test-11).
    Owns the cross-cutting concerns the pure hook deliberately excludes:
    registry resolution (`RUNNER_UNAVAILABLE`), exception trapping
    (`SELF_TEST_EXCEPTION`), stamping (`collector_registry` + `checked_at`),
    and the redaction-safe site-ID log summary.

    Returns the result synchronously; it does NOT write the grid. The
    run-task body records it onto `CollectionJob.self_test` and, on a
    non-runnable result, fails the job via the standard failure mode — that
    preserves the `CollectionJob` sole-writer invariant.
    """
    now = datetime.now(UTC)
    try:
        cls = get_collector(collector.collector_registry)
    except CollectorNotFoundError:
        result = CollectorSelfTestResult.from_checks(
            [
                check_fail(
                    "RUNNER_UNAVAILABLE",
                    _RUNNER_UNAVAILABLE_DETAIL.format(key=collector.collector_registry),
                    readiness_status=CollectorReadinessStatus.ERROR,
                    context={"collector_registry": collector.collector_registry},
                )
            ],
            summary=_RUNNER_UNAVAILABLE_SUMMARY,
            collector_registry=collector.collector_registry,
        )
    else:
        try:
            if config is None:
                raise RuntimeError(
                    "a self-test needs the run's CollectorConfig: the hook receives the configuration the run "
                    "will get (req-tap-cares-runconfig-self-test-1)"
                )
            result = cls.self_test(config).with_collector_registry(collector.collector_registry)
        except Exception as exc:  # noqa: BLE001
            logger.exception(  # TAP-SECRET-FLOW: the tap formatter masks registered values in the traceback (masker-2)
                "[8797] collector_self_test_failed collector=%s registry=%s",
                collector.entity_id,
                collector.collector_registry,
            )
            result = CollectorSelfTestResult.from_checks(
                [
                    check_fail(
                        "SELF_TEST_EXCEPTION",
                        f"Collector self-test failed with {safe_exception_text(exc)}",
                        readiness_status=CollectorReadinessStatus.ERROR,
                        context={
                            "collector_registry": collector.collector_registry,
                            "exception_type": type(exc).__name__,
                        },
                    )
                ],
                summary="Collector self-test raised an exception.",
                collector_registry=collector.collector_registry,
            )

    # Stamp collector_registry + checked_at so every branch (success,
    # RUNNER_UNAVAILABLE, SELF_TEST_EXCEPTION) returns a self-describing
    # result carrying one authoritative instant
    # (req-tap-cares-collector-self-test-11, stamping).
    result = result.with_collector_registry(collector.collector_registry).with_checked_at(now)

    # The result's text is the collector's own, so it is masked here, once, before any caller stores,
    # logs or raises it: the job's `self_test`, its `failure`, the not-ready error and the queue's
    # failed-execution row all read this copy (Issue# 1466 - tap). Masking never shortens the text.
    result = _masked_self_test(result)

    # One redaction-safe site-ID summary per invocation
    # (req-tap-cares-collector-self-test-8): INFO when runnable, WARNING
    # when not. Per-check detail is DEBUG only.
    counts = {"pass": 0, "warn": 0, "fail": 0, "skip": 0}
    for check in result.checks:
        counts[check.status.value] = counts.get(check.status.value, 0) + 1
    log = logger.info if result.runnable else logger.warning
    log(
        "[fa20] collector_self_test collector=%s registry=%s status=%s pass=%s warn=%s fail=%s skip=%s summary=%s",
        collector.entity_id,
        collector.collector_registry,
        result.status.value,
        counts["pass"],
        counts["warn"],
        counts["fail"],
        counts["skip"],
        result.summary,
    )
    return result


ARM_RECONCILE_BATCH_SOURCE = "cares.arm_reconcile"
ARM_RECONCILE_AUDIT_KEY = "arm_reconcile"


@requires_capability("cares.arm_reconcile")
def arm_reconcile(
    collector_registry: str,
    *,
    authority: bool,
    caller_context: CallerContext | None = None,
) -> dict[str, Any]:
    """The operator's switch (Issue# 655 - tap): set a collector's reconcile authority.

    Arming sets the collector's switch and nothing else; the budget is not the collector's to
    hold (``req-tap-cares-runconfig-reconcile-10``).

    ``Collector`` is INTERNAL_ONLY (``req-tap-cares-collector-model-9``), so the public verbs
    refuse it and holding ``grid.write`` never arms a collector. This verb is the one sanctioned
    path: the OPERATOR is gated by ``cares.arm_reconcile`` — an operator act, distinct from
    running the verb (``grid.reconcile``) and from triggering a run (``cares.run_collectors``) —
    and the write itself is made as the collector program actor through the trusted-internal
    patch, on a batch of its own whose metadata is the audit record: who armed what, from what,
    to what, when. The next run's lifecycle batch carries the new switch
    (``_reconcile_config``) and the verb reads it from there and nowhere else.

    This is one of two switches. A run retires only when this one and its run configuration's
    ``reconcile_authority`` are both on, and its budget is that configuration's
    ``reconcile_budget`` (``req-tap-cares-runconfig-reconcile``): arming takes no budget
    (``-10``). Off stays the default.

    Raises:
        CollectorNotFoundError: no Collector node carries ``collector_registry``.
        ReconcileError: ``invalid_config`` — ``authority`` is not a bool.
    """
    import getpass

    from tap_auth.actors import COLLECTOR, acting_as, get_builtin_actor
    from tap_auth.errors import MissingActor
    from tap_cares.models import Collector
    from tap_grid.reconcile import ReconcileError

    ctx = caller_context if caller_context is not None else _ambient_context()
    if ctx is None or ctx.user is None:
        raise MissingActor("arm_reconcile needs a named operator; refused before any read")
    operator = getattr(ctx.user, "username", None)
    try:
        shell_user: str | None = getpass.getuser()  # the OS principal behind a shell invocation, for the audit
    except Exception:  # noqa: BLE001 — no OS identity available (a request thread, a container without passwd)
        shell_user = None
    if authority is not True and authority is not False:
        raise ReconcileError("invalid_config", f"authority must be a bool, got {authority!r}")
    after = {"authority": authority}
    now = datetime.now(UTC)
    actor = get_builtin_actor(COLLECTOR)
    pctx = CallerContext(user=actor)
    # The operator holds cares.arm_reconcile and need hold nothing else: the read of the
    # Collector node and the write both happen as the collector program actor, which holds
    # grid.read and grid.write — the operator's name rides on the audit record. One
    # transaction, the Collector row locked: the before/after pair is exact under concurrent
    # calls, and the switch cannot flip with its audit batch left open (Codex on PR# 665).
    with (
        transaction.atomic(),
        acting_as(actor),
        authorized(pctx, WRITE_CAPABILITY, operation="tap_cares.collector.arm_reconcile"),
    ):
        row = Collector.objects.select_for_update().filter(collector_registry=collector_registry).first()  # type: ignore[misc]  # django-stubs sees the BaseModel manager
        if row is None:
            raise CollectorNotFoundError(f"no Collector node carries collector_registry {collector_registry!r}")
        collector = cast(Collector, row)  # django-stubs sees the BaseModel manager
        before = {"authority": collector.reconcile_authority}
        audit = {
            ARM_RECONCILE_AUDIT_KEY: {
                "operator": operator,
                "shell_user": shell_user,
                "collector": collector_registry,
                "collector_entity_id": str(collector.entity_id),
                "before": before,
                "after": after,
                "at": now.isoformat(),
            }
        }
        batch = create_batch(
            name=f"Reconcile authority {'ON' if after['authority'] else 'OFF'}: {collector_registry}",
            description=(
                f"Operator {operator!r} set reconcile authority for {collector_registry!r} to "
                f"{after['authority']} at {now.isoformat()}; before: authority {before['authority']}."
            ),
            source=ARM_RECONCILE_BATCH_SOURCE,
            actor=actor,
            metadata=audit,
        )
        result = _patch_node_internal(
            collector.entity_id,
            {"reconcile_authority": after["authority"]},
            caller_context=CallerContext(user=actor, batch_id=str(batch.entity_id)),
        )
        if not result.success:
            fail_batch(batch, "; ".join(f"{e.code}: {e.message}" for e in result.errors)[:500])
            raise RuntimeError(f"arm_reconcile failed: {[(e.code, e.message) for e in result.errors]}")
        close_batch(batch)
    logger.warning(
        "[9bac] reconcile authority for %s set to %s by operator %r — before: %s; audit batch %s",
        collector_registry,
        after["authority"],
        operator,
        before["authority"],
        batch.entity_id,
    )
    return {**audit[ARM_RECONCILE_AUDIT_KEY], "batch": str(batch.entity_id)}


def _ambient_context() -> CallerContext | None:
    from tap_grid.caller_context import get_caller_context

    return get_caller_context()


def _reconcile_config(collector: Any, configuration: Any) -> dict[str, Any]:
    """The run's reconcile configuration: the two switches, and the configuration's budget.

    TAP-IMPLEMENTS: req-tap-cares-runconfig-reconcile@eff48e867547/fc12483d9bb5 (derivation) — a run retires only when the
        collector's switch and its configuration's are both on, and its budget is the
        configuration's alone.

    Authority is the collector's switch AND the configuration's; the stamp names which was off
    (``authority_off``), so a run that never reaches the verb still says why it would retire
    nothing. The budget is the configuration's ``reconcile_budget`` and nothing else: no collector
    field, no class default and no built-in number stands behind it. Carried into the lifecycle
    batch at creation, so no row is written outside the service for it.

    Raises:
        RunConfigurationSelectionError: the configuration states no ``reconcile_authority`` or no
            ``reconcile_budget``. Every write path refuses such a configuration, so this is a row
            written below the pipeline; the run is refused before any write, and nothing is filled in.
    """
    from tap_cares.run_record import RunConfigurationSelectionError
    from tap_grid.reconcile import authority_off, run_config

    missing = [
        name
        for name in ("reconcile_authority", "reconcile_budget")
        if getattr(configuration, name, None) is None
    ]
    if missing:
        raise RunConfigurationSelectionError(
            f"run configuration {configuration.entity_id} of {collector.collector_registry} states no "
            f"{' and no '.join(missing)}; a collector configuration states both, and nothing fills either in "
            "(req-tap-cares-runconfig-reconcile-2). Set them on the configuration, then run again."
        )
    return run_config(
        authority_off=authority_off(
            collector=bool(getattr(collector, "reconcile_authority", False)),
            configuration=configuration.reconcile_authority,
        ),
        budget=configuration.reconcile_budget,
        collector=str(collector.entity_id),
    )


def _open_lifecycle_batch(
    collector_label: str, now: datetime, ctx: CallerContext, *, reconcile: dict[str, Any] | None = None
) -> Batch:
    """Open the one batch that carries a collection job's own lifecycle writes.

    A collection run's bookkeeping is one logical unit of work made of several
    writes spread across a task boundary — the `CollectionJob` node, its
    `HAS_COLLECTION_JOB` edge, the enqueue-side `task_result_id` patch, the
    RUNNING transition, the terminal patch, and the `PRODUCED_BATCH`
    correlation edges. They share this batch so a run reads back as one unit
    instead of four or five unrelated ones, none of them sealed
    (req-tap-cares-collector-run-collection-10).

    Deliberately NOT inherited from the caller: a caller-supplied batch scope is
    dropped for these writes because the run outlives its caller. The writes
    continue on a worker after `run_collection` has returned, so a caller's batch
    could never be sealed by the thing that finishes the work — which is the
    exact defect this opens a batch to fix. The scheduler already says this in
    prose at its `run_collection` call site; this is where it becomes mechanism.
    The GRIFT batch the collector imports is separate again, and stays separate:
    `grift_import` builds its own `CallerContext` per batch and ignores the
    ambient scope.

    `create_batch` writes an Entity and a Batch row, so it must sit inside a
    service-write scope. The collector trigger gate (`cares.run_collectors`) is
    not a write capability and does not open one, so authorize `grid.write`
    here — the same pattern `_open_fire_batch` uses in the scheduler.
    """
    from tap_auth.actors import COLLECTOR, acting_as, get_builtin_actor

    # `create_batch` reaches the batch spine write, which resolves its actor from the
    # ambient context rather than from an argument. Bind the collector actor
    # there too, so the batch's backing Entity is attributed to the same actor
    # `ctx` names — not to whoever happened to be bound by the surface that
    # triggered the run (a request user, on the Administrivia run button).
    with (
        acting_as(get_builtin_actor(COLLECTOR)),
        authorized(ctx, WRITE_CAPABILITY, operation="tap_cares.collector.open_lifecycle_batch"),
    ):
        return create_batch(
            name=f"Collection job lifecycle: {collector_label} @ {now.isoformat()}",
            description=(
                f"One collection run's own bookkeeping for {collector_label!r} enqueued at "
                f"{now.isoformat()}: the CollectionJob node, its HAS_COLLECTION_JOB edge, "
                f"the status transitions to terminal, and the PRODUCED_BATCH correlation "
                f"edges. The imported GRIFT batches are their own batches."
            ),
            source=LIFECYCLE_BATCH_SOURCE,
            actor=ctx.user,
            # The run's reconcile configuration rides in at creation (req-grid-reconcile-verb-2/-3):
            # the verb reads authority and budget from here and nowhere else, and nothing that
            # runs later — collector code included — wrote it.
            metadata={RUN_CONFIG_KEY: reconcile} if reconcile else None,
        )


def _is_lifecycle_batch_of(batch_entity_id: str, job_entity_id: str, *, operation: str) -> bool:
    """True only if `batch_entity_id` is demonstrably `job_entity_id`'s lifecycle batch.

    The batch id reaches the worker in a task payload, beside a *separately
    supplied* job id. Nothing in that pairing is self-evident, so it is verified
    rather than trusted, from two facts the system already derives
    (req-tap-cares-collector-run-collection-16):

      1. `Batch.source` says the collector runtime produced this batch.
      2. The job's spine row names this batch as the last to change it
         (`Entity.last_changed_batch_id`, which replaced the typed `CollectionJob.batch_id`
         with Issue# 1288 - tap): its writes rode this batch. `run_collection` creates the job
         *inside* the batch, so this
         holds from the moment the task can first see the row.

    Called at BOTH ends, and that is the point: the worker checks it before
    `acting_as(..., batch_id=...)` scopes any write, and the seal checks it again
    before closing anything. Checking only at the seal would refuse to close a
    foreign batch *after* having written a run's status patches and
    `PRODUCED_BATCH` edges into it — and a closed batch is not an append barrier,
    so those events would stay. One derivation, two call sites, no second copy of
    the rule.

    A mismatch is logged at ERROR with both sides named, and is the caller's cue
    to fail closed: run unscoped rather than write somewhere it does not belong.
    """
    if not batch_entity_id:
        return False
    try:
        batch = Batch.objects.get(entity_id=batch_entity_id)
        job = CollectionJob.objects.select_related("entity").get(entity_id=job_entity_id)
    # PEP 758 (Python 3.14): an except clause may list exception types without
    # parentheses. This is valid, and black removes the parentheses if you write
    # them — noted because it reads as a pre-3.14 SyntaxError at a glance, and has
    # now been flagged as one by two independent reviewers.
    except Batch.DoesNotExist, CollectionJob.DoesNotExist:
        logger.error(
            "[cfde] collector: %s refused — batch %s or job %s does not exist",
            operation,
            batch_entity_id,
            job_entity_id,
        )
        return False
    job_batch = job.entity.last_changed_batch_id
    if batch.source != LIFECYCLE_BATCH_SOURCE or str(job_batch) != str(batch_entity_id):
        logger.error(
            "[004e] collector: %s refused — batch %s has source %r (expected %r) and job %s "
            "records its batch as %r; this is not that job's lifecycle batch",
            operation,
            batch_entity_id,
            batch.source,
            LIFECYCLE_BATCH_SOURCE,
            job_entity_id,
            job_batch,
        )
        return False
    return True


def _seal_lifecycle_batch(batch_entity_id: str, job_entity_id: str) -> None:
    """Close (or fail) a job's lifecycle batch once the job is terminal.

    Level-triggered from observed state, never from the caller's belief about it:
    the job row is re-read and the batch is sealed only if that row says the run
    is over. `complete` closes the batch; `failed` or `abandoned` fails it carrying
    the job's own failure text, so the batch and the job agree about how the run ended
    (req-tap-cares-collector-run-collection-11).

    **A non-terminal job leaves the batch open on purpose**
    (req-tap-cares-collector-run-collection-12). A worker pruned mid-run never
    reaches its terminal patch, so the job stays `RUNNING` and this batch stays
    `open` — the same orphan, observable the same way. That is
    unified-systems-com/tap#471's reconciliation to resolve, from the same
    authority that will move the job off `RUNNING`, and this module deliberately
    builds no second reaper to race it: two writers of terminal state is how the
    first one got lost. Until #471 lands, an `open` batch with
    `source = "tap_cares.collector"` whose `CollectionJob` is non-terminal is an
    interrupted run, and that is a truer signal than a batch some timer swept
    closed while the run may still have been alive.

    Fail-soft: this is bookkeeping. A seal that raises is logged at ERROR with
    the batch id and swallowed rather than being allowed to turn a completed
    collection into a failed task.
    """
    if not batch_entity_id:
        return
    from tap_auth.actors import COLLECTOR, acting_as, get_builtin_actor

    try:
        batch = Batch.objects.get(entity_id=batch_entity_id)
        if batch.status != BatchStatus.OPEN:
            return
        if not _is_lifecycle_batch_of(batch_entity_id, job_entity_id, operation="seal"):
            return
        job = CollectionJob.objects.get(entity_id=job_entity_id)
        if job.status not in _TERMINAL_JOB_STATUSES:
            logger.warning(
                "[fc56] collection job %s is %s, not terminal; its lifecycle batch %s stays open "
                "for reconciliation (unified-systems-com/tap#471)",
                job_entity_id,
                job.status,
                batch_entity_id,
            )
            return
        ctx = CallerContext(user=get_builtin_actor(COLLECTOR))
        with (
            acting_as(get_builtin_actor(COLLECTOR)),
            authorized(ctx, WRITE_CAPABILITY, operation="tap_cares.collector.seal_lifecycle_batch"),
        ):
            # Keyed on the conclusion as well as the status, as the emitter's seal is: a collector
            # that returned normally but concluded partial or failed does not close its lifecycle
            # batch as a success (req-tap-cares-run-conclusion-9).
            if job.status == RunStatus.COMPLETE.value and job.conclusion == RunConclusion.COMPLETE.value:
                close_batch(batch)
            else:
                fail_batch(
                    batch,
                    job.failure
                    or (f"Collection job concluded {job.conclusion}: {job.conclusion_reason}" if job.conclusion else "")
                    or f"Collection job {job.status}.",
                )
    except Exception:
        logger.exception(
            "[3a06] collector: could not seal lifecycle batch %s; it stays open",
            batch_entity_id,
        )


def _job_for_key(run_configuration_id: Any, idempotency_key: str) -> CollectionJob | None:
    """The run a manual Run request with this key already opened, if any (-concurrency-8)."""
    return cast(
        "CollectionJob | None",
        CollectionJob.objects.filter(
            run_configuration_id=run_configuration_id, idempotency_key=idempotency_key
        ).first(),
    )


@requires_capability("cares.run_collectors")
def run_collection(
    collector: Collector,
    *,
    run_configuration: Any = None,
    caller_context: CallerContext | None = None,
    manual_run: bool = False,
    manual_run_source: str = "",
    run_mode: str = CollectionJobRunMode.FULL,
    idempotency_key: str = "",
    parent_run_id: str = "",
    step_name: str = "",
) -> CollectionJob:
    """Start a collection run for the given Collector.

    `parent_run_id` and `step_name` are the parent link of a step a workflow started (spec-tap-cares-workflow,
    "Parent Link"). Both are empty for a top-level run, which is every run except a workflow step's.

    Two authorization decisions, never collapsed (req-tap-auth-actor-model):

      1. **Trigger gate** — `@requires_capability("cares.run_collectors")` checks
         the *triggering* actor: the request user (passed through from tap_web's
         middleware-bound `CallerContext`), the `tap_cares.scheduler` on a tick, or
         the `tap_bootloader` firing boot collectors. tap_web is a pure pass-through
         here — it adds no actor of its own; it hands its request context to this
         service, which confirms that actor may run collectors.
      2. **Execution identity** — the collection itself then runs as the
         least-privilege `tap_cares.collector` program actor (the swap below), never
         as the triggering actor, so the collector's blast radius is bounded
         regardless of who triggered it (the Kubernetes-CronJob ServiceAccount
         model).

    `run_collection` is the sole creator of `CollectionJob` rows
    (req-tap-cares-collector-job-model-18). `run_mode` selects the vehicle:
    `full` (phase 1 → phase 2 if runnable) or `self_test_only` (phase 1 →
    stop) — a one-off readiness probe is just a `self_test_only` job on the
    same async path (req-tap-cares-collector-self-test-16). Manual Run and
    the scheduler use the default `full`.

    Performs, in order:
      0. Opens the one batch that carries this run's own lifecycle writes
         (`_open_lifecycle_batch`), so the node, the edge, the status
         transitions and the `PRODUCED_BATCH` edges read back as one unit of
         work rather than four unsealed ones
         (req-tap-cares-collector-run-collection-10). A caller-supplied batch
         scope is deliberately not inherited for these writes — the run
         outlives its caller, so only the run can seal them. The GRIFT batches
         the collector imports stay separate; `grift_import` scopes each to
         itself.
      1. Opens the CollectionJob through `open_run` (its own owner, in the one
         write that creates it; req-tap-cares-run-helper), persisting
         `manual_run`, `manual_run_source`, and `run_mode` on the row
         (req-tap-cares-collector-run-collection-9). A start refused at its
         limit is created closed, as one record, via `_create_node_internal`.
      2. Creates a HAS_COLLECTION_JOB edge from collector.entity to the new job via
         `tap_grid.services._create_edge_internal` (an internal-only edge type,
         req-grid-edge-internal).
      3. Enqueues the `run_collector` Django Task with the JSON-safe
         collector + job + lifecycle-batch entity IDs. The batch id rides the
         task payload because the remaining lifecycle writes happen in the
         worker, across a task boundary a context manager cannot span.
      4. Returns the CollectionJob in its post-enqueue state.

    Manual surfaces (Administrivia run button today) call with
    `manual_run=True` and a short `manual_run_source` identifier. Scheduler
    invocations leave both at defaults; the scheduler-trigger relationship
    is recorded by the inbound `ScheduleFire --TRIGGERED_JOB--> CollectionJob`
    edge (req-tap-cares-scheduler-trigger-provenance-2).

    With ImmediateBackend (v0 default) the returned job will already reflect
    the terminal task outcome by the time this function returns; with a worker
    backend the job will be `running`, with or without `task_started_at`
    depending on worker pickup latency.
    """
    # Collection ALWAYS runs as the least-privilege tap_cares.collector program actor —
    # never as the human or schedule that triggered it (model 2: own service
    # identity, like a Kubernetes CronJob's ServiceAccount). The trigger is
    # recorded as metadata (manual_run / manual_run_source; the schedule's
    # HAS_FIRED/TRIGGERED_JOB provenance), not as the runtime principal, so the
    # collector's blast radius is bounded regardless of who set it up. A batch
    # scope the caller supplied is NOT kept: the run's lifecycle writes get their
    # own batch below, because they outlive the caller and only the run can seal
    # them (req-tap-cares-collector-run-collection-10). (req-tap-auth-actor-model;
    # the on-behalf-of delegation alternative is deferred —
    # req-tap-auth-ai-placeholder.)
    # A workflow step starts only through its admitted call (tap_cares.workflows.admission); this refuses before any row.
    from tap_cares.workflows.admission import require_admission
    from tap_grid.caller_context import get_caller_context as _ambient

    require_admission(
        caller_context if caller_context is not None else _ambient(),
        kind="collector",
        key=collector.collector_registry,
        parent_run_id=parent_run_id,
        step_name=step_name,
    )

    from tap_auth.actors import COLLECTOR, get_builtin_actor
    from tap_cares.run_record import select_configuration

    # Every run has a configuration (req-tap-cares-runconfig-selection-2): the collector's only one,
    # or the one named. Refused here, before any write. The job records the configuration's id now;
    # the task body pins the revision it reads at start (-traceability).
    configuration = select_configuration(collector, run_configuration)
    # Its reconcile switch and budget, read once and carried on the lifecycle batch. A configuration
    # that states neither refuses the run here too (req-tap-cares-runconfig-reconcile-2).
    reconcile = _reconcile_config(collector, configuration)

    ctx = CallerContext(user=get_builtin_actor(COLLECTOR))
    now = datetime.now(UTC)

    if run_mode not in CollectionJobRunMode.values:
        raise ValueError(
            f"run_collection: invalid run_mode {run_mode!r}; expected one of {CollectionJobRunMode.values}."
        )
    # Normalize enum-member or string input to the canonical stored string,
    # mirroring how `status` is persisted as its `.value`.
    run_mode = CollectionJobRunMode(run_mode).value

    collector_label = collector.name or "Collection"
    if run_mode == CollectionJobRunMode.SELF_TEST_ONLY:
        description = f"Self-test-only run of {collector_label!r} enqueued at {now.isoformat()}."
    elif manual_run and manual_run_source:
        description = f"Manual run of {collector_label!r} triggered from {manual_run_source} at {now.isoformat()}."
    elif manual_run:
        description = f"Manual run of {collector_label!r} at {now.isoformat()}."
    else:
        description = f"Collection run of {collector_label!r} enqueued at {now.isoformat()}."

    # A manual Run request carries a client key; a repeat of it returns the run the first opened
    # (req-tap-cares-runconfig-concurrency-8).
    if idempotency_key:
        existing = _job_for_key(configuration.entity_id, idempotency_key)
        if existing is not None:
            return existing

    # Two-phase admission (req-tap-cares-runconfig-concurrency). One transaction holds the
    # lifecycle batch, the admission locks (configuration row, then collector row), the job (the
    # reservation) and its task: Steady Queue keeps task rows in this same database, so the job and
    # its task commit together or not at all and no reservation is left without a task (-11). A
    # kickoff that raises anywhere in here leaves nothing: no batch, no job, no task
    # (req-tap-cares-collector-run-collection-13). Under the test suite's ImmediateBackend the task
    # body runs inline, inside this transaction; the lock-release rule (-delivery-7) is a property of
    # the real queue, where the worker runs on its own connection after this commits.
    from tap_auth.actors import acting_as
    from tap_cares.run_lifecycle import mop_up
    from tap_cares.run_record import IMPORT_WORKERS_RULE, check_admission
    from tap_cares.runs import SELF, open_run

    # A stale run of a dead task must not hold the slot this run wants (req-tap-cares-run-mopup-2):
    # swept here, durably and before admission is judged, as `run_emission` does. `open_run` sweeps
    # the type again at the open itself, inside the admission transaction.
    mop_up(CollectionJob)

    try:
        with transaction.atomic():
            # One batch for this run's own lifecycle writes, opened before the first of them so every
            # one of them lands in it, including the worker's (req-tap-cares-collector-run-collection-10).
            lifecycle_batch = _open_lifecycle_batch(collector_label, now, ctx, reconcile=reconcile)
            lifecycle_batch_entity_id = str(lifecycle_batch.entity_id)
            ctx = CallerContext(user=ctx.user, batch_id=lifecycle_batch_entity_id, scope_ceiling=ctx.scope_ceiling)

            # A self-test takes no slot and is never refused (-concurrency-13, aws-box Q77a).
            refusal = (
                None if run_mode == CollectionJobRunMode.SELF_TEST_ONLY else check_admission(collector, configuration)
            )
            from tap_cares.run_provenance import current_request_provenance

            payload: dict[str, Any] = {
                "name": f"{collector_label} {now.isoformat()}",
                "description": description,
                "run_mode": run_mode,
                "parent_run_id": parent_run_id or None,
                "step_name": step_name,
                # The opened run and a refused one both record it (Q13c).
                "request_provenance": current_request_provenance(),
                "enqueued_at": now.isoformat(),
                "manual_run": manual_run,
                "manual_run_source": manual_run_source,
                "run_configuration_id": str(configuration.entity_id),
                "idempotency_key": idempotency_key,
            }
            if refusal is None:
                # The run opens through the one opener (req-tap-cares-run-helper): `running` from
                # kickoff to close, queued until the task sets task_started_at
                # (req-tap-cares-run-collection-job), and its own owner in the same write
                # (req-tap-cares-run-node-5, -collection-job-1). Its close is the task's.
                with acting_as(get_builtin_actor(COLLECTOR), batch_id=lifecycle_batch_entity_id):
                    opened = open_run(CollectionJob, owner_job_id=SELF, **payload)
                job_id = opened.run_id
            else:
                # Refused at the limit: recorded, closed at once, never queued, nothing cancelled
                # (-concurrency-7, -10). It never opened, so it is one closed record, not a run
                # `open_run` opens and closes. It binds no revision, so no history pin.
                job_id = uuid.uuid7()
                # The run that holds the limit. A refusal for import workers may name none.
                blocked_by = str(refusal.blocking_job_id) if refusal.blocking_job_id else None
                payload.update(
                    {
                        "started_at": now.isoformat(),
                        # Its own owner, in the same write (req-tap-cares-run-node-5).
                        "owner_job_id": str(job_id),
                        "status": RunStatus.FAILED.value,
                        "finished_at": now.isoformat(),
                        "closed_by": ClosedBy.RUN.value,
                        "failure_kind": refusal.reason,
                        "failure": refusal.summary(),
                        # A core-only ending: no component code ran (req-tap-cares-run-report).
                        "conclusion": "failed",
                        "conclusion_reason": refusal.reason,
                        "report": core_report(
                            summary=refusal.summary(),
                            diagnostics=[
                                (
                                    "warn",
                                    "c8a1",
                                    "RUN_REFUSED_AT_LIMIT",
                                    "The run was refused at admission and never queued: "
                                    + (
                                        "its declared import workers do not fit this instance's total."
                                        if refusal.rule == IMPORT_WORKERS_RULE
                                        else "its configuration's concurrency limit is reached."
                                    ),
                                    {"blocked_by_job_id": blocked_by, "rule": refusal.rule},
                                )
                            ],
                        ),
                        "refusal_reason": refusal.reason,
                        "blocked_by_job_id": blocked_by,
                    }
                )
                job_create = _create_node_internal("collection_job", payload, caller_context=ctx, entity_id=job_id)
                if not job_create.success:
                    raise RuntimeError(
                        f"run_collection: CollectionJob create failed: {[(e.code, e.message) for e in job_create.errors]}"
                    )
            job = CollectionJob.objects.get(entity_id=job_id)
            _create_edge_internal(
                from_entity=collector.entity,
                to_entity=job.entity,
                edge_type="HAS_COLLECTION_JOB",
                caller_context=ctx,
            )
            job_entity_id = str(job.entity_id)
            if refusal is not None:
                _seal_lifecycle_batch(lifecycle_batch_entity_id, job_entity_id)
            else:
                # A self-test goes to the preflight queue, whose worker runs from stage 2, so
                # boot's preflight has a worker while no real job can run (req-tap-aws-runtime-8).
                collector_task = (
                    run_collector.using(queue_name=serving.PREFLIGHT_QUEUE)
                    if run_mode == CollectionJobRunMode.SELF_TEST_ONLY
                    else run_collector
                )
                task_result = collector_task.enqueue(str(collector.entity_id), job_entity_id, lifecycle_batch_entity_id)
                if task_result.id:
                    # Correlation metadata only; nothing depends on it (the task body never reads
                    # it), so a failure here is logged and the admission still commits.
                    try:
                        with transaction.atomic():
                            _patch_node_internal(job_entity_id, {"task_result_id": task_result.id}, caller_context=ctx)
                    except Exception:
                        logger.exception(
                            "[04dc] collector: could not record task_result_id on job %s; the run is unaffected",
                            job_entity_id,
                        )
    except Exception:
        # A concurrent request with the same key won the unique constraint: return its run.
        if idempotency_key:
            existing = _job_for_key(configuration.entity_id, idempotency_key)
            if existing is not None:
                return existing
        raise

    # Refresh once to pick up whatever terminal state the task body wrote
    # under ImmediateBackend. Under a worker backend the row may still be
    # `running` at this point; either way we return the latest visible
    # state. We do NOT write to the row here — that would violate the
    # sole-writer invariant (req-tap-cares-collector-job-sole-writer).
    job.refresh_from_db()
    return job


@requires_capability("cares.run_collectors")
def fire_collector_and_await(
    collector: Collector,
    *,
    run_configuration: Any = None,
    caller_context: CallerContext | None = None,
    run_mode: str = CollectionJobRunMode.FULL,
    manual_run_source: str = "boot",
    timeout_seconds: float = 600.0,
    poll_interval_seconds: float = 2.0,
) -> tuple[bool, CollectionJob]:
    """Fire one collector via `run_collection` and block until its job is terminal.

    The reusable fire-collector mechanic shared by `tap_boot`'s population phase
    (`fire-collector` step, req-boot-population) and the dev `fire_boot_collectors`
    command. A real Steady Queue worker drains the job out-of-process, so this
    polls `CollectionJob.status` to a terminal state rather than reading an inline
    result; under ImmediateBackend the first check already sees the terminal state.

    Boot-agnostic: it inherits the ambient actor context the caller bound (the
    trigger gate checks that actor; the collection itself swaps to
    `tap_cares.collector` inside `run_collection`). Returns `(succeeded, job)` —
    `succeeded` is True iff the job closed `complete` and concluded `complete` within `timeout_seconds`:
    a run that finished its code but concluded `partial` or `failed` is not a good run
    (req-tap-cares-run-conclusion).
    """
    # Round 2 (tap#1958): a workflow actor may not start a collector through this path without the admission that
    # only start_run gives. It opens no parent link, so the gate refuses the workflow actor here, before run_collection.
    from tap_cares.workflows.admission import require_admission
    from tap_grid.caller_context import get_caller_context as _ambient

    require_admission(
        caller_context if caller_context is not None else _ambient(),
        kind="collector",
        key=collector.collector_registry,
        parent_run_id="",
        step_name="",
    )
    job = run_collection(
        collector,
        run_configuration=run_configuration,
        caller_context=caller_context,
        manual_run=True,
        manual_run_source=manual_run_source,
        run_mode=run_mode,
    )

    terminal = _TERMINAL_JOB_STATUSES
    deadline = time.monotonic() + timeout_seconds
    while True:
        job.refresh_from_db()
        if job.status in terminal:
            break
        if time.monotonic() >= deadline:
            return False, job
        time.sleep(poll_interval_seconds)

    return job.status == RunStatus.COMPLETE.value and job.conclusion == "complete", job


# Scheduler gateway ops live in the scheduler submodule (they carry a large body of
# below-gate helpers). Re-exported here so `__all__` advertises the whole gateway surface
# from one place and callers use `from tap_cares.services import evaluate_tick`. Imported at
# the bottom, after the collector ops above are defined, so scheduler.py's own lazy
# `run_collection` import resolves against a fully-initialized package.
from tap_cares.services.action import run_action  # noqa: E402
from tap_cares.services.emission import arm_emitter, run_emission  # noqa: E402
from tap_cares.services.run_configuration import (  # noqa: E402
    create_run_configuration,
    delete_run_configuration,
    update_run_configuration,
)
from tap_cares.services.run_configuration_status import (  # noqa: E402
    admission_blocker,
    configuration_revisions,
    configuration_state,
    configuration_states,
    configurations_by_id,
    run_status,
    runs_of_configuration,
    schedule_active_runs,
    schedule_target,
)
from tap_cares.services.scheduler import (  # noqa: E402
    create_schedule,
    evaluate_tick,
    set_schedule_enabled,
)
from tap_cares.services.workflow import run_workflow  # noqa: E402
