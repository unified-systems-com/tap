"""Closing runs from outside, and their abort clean-up (req-tap-cares-run-mopup, -abort-cleanup).

The mop-up is the one sweep for every run type carrying `RunMixin`, `CollectionJob` included: the
job reaper keeps its derive steps but no status write of its own (req-tap-cares-run-collection-job-3).
It runs at the scheduler tick (before any overlap count is read) and when a run of a type opens, for
that type's rows. It adds no number: it reads the reaper's 30-minute flat-age fallback and
steady_queue's own `process_alive_threshold`, through the reaper's derive steps.

For each `running` run, in order (req-tap-cares-run-mopup):

1. its owner job resolves and is terminal: `abandoned`, `failure_kind = abandoned`;
2. it records a `deadline_at` that has passed: `abandoned`, `failure_kind = deadline_exceeded`;
3. its owner job is not terminal but the reaper's derive steps find its task dead: a run that is
   its own owner (a `CollectionJob` or an `EmissionJob`) is closed directly; another run's owner
   job is closed first, then the run as in 1 (req-tap-cares-run-collection-job-3: the one sweep);
4. its owner job does not resolve at all: the reaper's flat-age fallback from `started_at`;
5. otherwise it is left alone.

The abandon is the conditional close from `running`, under a row lock, `closed_by = mop_up`, written
as the owning capability's program actor on a batch labelled `Run mop-up`. In the same transaction,
a run whose class overrides `on_abort` and that recorded an effect gets `cleanup_status = pending`:
the outbox row. `dispatch_cleanups` turns pending rows into `run_abort_cleanup` tasks and recovers
lost dispatches; the task claims under the row lock before it calls the hook, so exactly one task
ever calls it.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any, cast

from django.apps import apps
from django.db import transaction
from django.tasks import task

from tap_cares import run_progress
from tap_cares.run_report import abandoned_report
from tap_cares.runs import (
    FAILURE_ABANDONED,
    FAILURE_DEADLINE_EXCEEDED,
    CleanupStatus,
    ClosedBy,
    RunMixin,
    RunStatus,
)

logger = logging.getLogger(__name__)

CODE_CHANGED = "code_changed"
BINDING_CHANGED = "binding_changed"


def run_types() -> list[type[RunMixin]]:
    """Every installed concrete model carrying `RunMixin`, so a type is swept after a restart."""
    return [
        m
        for m in apps.get_models()
        if issubclass(m, RunMixin) and not m._meta.abstract and not m.__name__.startswith("Historical")
    ]


def _label(model: type[Any]) -> str:
    return f"{model._meta.app_label}.{model._meta.model_name}"


def _model(label: str) -> type[Any]:
    app_label, model_name = label.split(".", 1)
    return apps.get_model(app_label, model_name)


# ---------------------------------------------------------------------------
# The owner and its capability class
# ---------------------------------------------------------------------------


def _owner(run: Any) -> Any:
    """The run's owner job: a CollectionJob or an EmissionJob (itself, for either job), or None."""
    from tap_cares.models import CollectionJob, EmissionJob

    if run.owner_job_id is None:
        return None
    if isinstance(run, (CollectionJob, EmissionJob)) and run.owner_job_id == run.entity_id:
        return run
    return (
        CollectionJob.objects.filter(entity_id=run.owner_job_id).first()
        or EmissionJob.objects.filter(entity_id=run.owner_job_id).first()
    )


def _owner_terminal(owner: Any) -> bool:
    return bool(owner.status != RunStatus.RUNNING.value)


def _capability_of(run: Any) -> tuple[str, str, type[Any] | None]:
    """(kind, registry key, class) of the collector or emitter whose job owns `run`."""
    from tap_cares.models import CollectionJob, Collector, EmissionJob, Emitter
    from tap_cares.registry import collector_registry, emitter_registry
    from tap_grid.models import Edge

    owner = _owner(run)
    if isinstance(owner, EmissionJob):
        source = cast("Any", Edge.objects.filter(to_entity_id=owner.entity_id, edge_type="HAS_EMISSION_JOB").first())
        row = cast("Any", Emitter.all_objects.filter(entity_id=source.from_entity_id).first() if source else None)
        key = row.emitter_registry if row else ""
        return "emitter", key, emitter_registry.get_optional(key) if key else None
    if isinstance(owner, CollectionJob):
        source = cast("Any", Edge.objects.filter(to_entity_id=owner.entity_id, edge_type="HAS_COLLECTION_JOB").first())
        row = cast("Any", Collector.all_objects.filter(entity_id=source.from_entity_id).first() if source else None)
        key = row.collector_registry if row else ""
        return "collector", key, collector_registry.get_optional(key) if key else None
    return "", "", None


def _overrides_on_abort(cls: type[Any] | None) -> bool:
    from tap_cares.collectors.base import CollectorBase
    from tap_cares.emitters.base import EmitterBase

    if cls is None:
        return False
    for base in (EmitterBase, CollectorBase):
        if issubclass(cls, base):
            return getattr(cls, "on_abort", None) is not getattr(base, "on_abort", None)
    return False


def _actor_for(kind: str) -> Any:
    from tap_auth.actors import COLLECTOR, EMITTER, get_builtin_actor

    return get_builtin_actor(EMITTER if kind == "emitter" else COLLECTOR)


# ---------------------------------------------------------------------------
# The abandon
# ---------------------------------------------------------------------------


def _as_owner(model: type[Any], capability: str = "grid.write") -> Any:
    """Bind the owning capability's program actor and record its authorization for this bookkeeping."""
    from contextlib import ExitStack

    from tap_auth.actors import acting_as
    from tap_auth.enforcement import authorized
    from tap_cares.models import EmissionJob
    from tap_grid.caller_context import CallerContext

    actor = _actor_for("emitter" if model is EmissionJob else "collector")
    stack = ExitStack()
    stack.enter_context(acting_as(actor))
    stack.enter_context(authorized(CallerContext(user=actor), capability, operation="tap_cares.run.mop_up"))
    return stack


def abandon(model: type[Any], run_id: uuid.UUID | str, failure_kind: str, why: str) -> bool:
    """The conditional close from `running` by the mop-up, setting the clean-up outbox row."""
    from tap_auth.actors import acting_as
    from tap_grid.services import _patch_node_internal

    with _as_owner(model), transaction.atomic():
        run = model.objects.select_for_update().filter(entity_id=run_id).first()
        if run is None or run.status != RunStatus.RUNNING.value:
            return False
        kind, key, cls = _capability_of(run)
        fields: dict[str, Any] = {
            "status": RunStatus.ABANDONED.value,
            "closed_by": ClosedBy.MOP_UP.value,
            "finished_at": datetime.now(UTC).isoformat(),
            "failure_kind": failure_kind,
            "failure": f"Abandoned: {why}",
            # The mop-up writes the report of a run it abandons (req-tap-cares-run-report-5): the
            # run's own report died with its process, so `scopes_declared` is `lost`. The scopes
            # it declared were persisted at declare time (owner ruling 2026-12-01, Q112a), and each
            # is marked failed / run_abandoned.
            "conclusion": "failed",
            "conclusion_reason": failure_kind,
            "report": abandoned_report(
                failure_kind=failure_kind, visible_scopes=getattr(run, "declared_scopes", None) or []
            ),
        }
        if _overrides_on_abort(cls) and run.recorded_effects() and _cleanup_applies(run):
            fields["cleanup_status"] = CleanupStatus.PENDING.value
        with acting_as(
            _actor_for(kind),
            batch_name="Run mop-up",
            batch_description=f"The mop-up closed {_label(model)} {run_id} ({key or 'unknown owner'}): {why}",
        ):
            result = _patch_node_internal(  # TAP-AUTHZ-COV: inside _as_owner, which authorizes grid.write for the owning program actor
                str(run_id), fields
            )
        if not result.success:
            raise RuntimeError(f"mop-up of {run_id} failed: {[(e.code, e.message) for e in result.errors]}")
    run_progress.clear(str(run_id))
    logger.error("[7d1c] mop-up: %s %s abandoned (%s): %s", _label(model), run_id, failure_kind, why)
    return True


def _cleanup_applies(run: Any) -> bool:
    """An emitter's clean-up fires once, for the EmissionJob; never for its own run nodes."""
    from tap_cares.models import EmissionJob

    owner = _owner(run)
    return not (isinstance(owner, EmissionJob) and owner is not run and owner.entity_id != run.entity_id)


def _mop_up_one(model: type[Any], run: Any) -> bool:
    from tap_cares.models import CollectionJob
    from tap_cares.services.reaper import _dead_reason, _timeout_reason

    with _as_owner(model, "grid.read"):
        owner = _owner(run)
    if owner is not None and owner is not run and _owner_terminal(owner):
        return abandon(model, run.entity_id, FAILURE_ABANDONED, f"its owner job {owner.entity_id} is {owner.status}")
    deadline = getattr(run, "deadline_at", None)
    if deadline is not None and datetime.now(UTC) > deadline:
        return abandon(
            model, run.entity_id, FAILURE_DEADLINE_EXCEEDED, f"it passed its deadline {deadline.isoformat()}"
        )
    if owner is None:
        reason = _timeout_reason(run)
        return bool(reason) and abandon(model, run.entity_id, FAILURE_ABANDONED, f"no owner job resolves; {reason}")
    if owner is run:  # an owner job (a collection or an emission): the derive steps on its own task
        # Not yet started by its task: judged as the reaper judged a READY reservation, never by age
        # (req-tap-cares-runconfig-concurrency-12); a queued run waits its turn.
        reason = _dead_reason(run, ready=run.task_started_at is None)
        return bool(reason) and abandon(model, run.entity_id, FAILURE_ABANDONED, f"its task is dead: {reason}")
    if isinstance(owner, CollectionJob):
        reason = _dead_reason(owner, ready=owner.task_started_at is None)
        if reason and abandon(CollectionJob, owner.entity_id, FAILURE_ABANDONED, f"its task is dead: {reason}"):
            return abandon(
                model, run.entity_id, FAILURE_ABANDONED, f"its owner job {owner.entity_id} was abandoned: {reason}"
            )
    return False


def mop_up(only: type[Any] | None = None) -> list[str]:
    """Close every `running` run of `only` (or of every run type) the evidence says is over.

    Never raises: one bad row is logged and skipped (req-tap-cares-run-mopup-6). Then dispatches
    pending clean-ups for the same types.
    """
    from tap_auth.actors import acting_as
    from tap_auth.capabilities import READ_CAPABILITY
    from tap_auth.enforcement import authorized
    from tap_cares.models import EmissionJob
    from tap_grid.caller_context import CallerContext

    closed: list[str] = []
    models: list[Any] = [only] if only is not None else list(run_types())
    for model in models:
        actor = _actor_for("emitter" if model is EmissionJob else "collector")
        with acting_as(actor), authorized(CallerContext(user=actor), READ_CAPABILITY, operation="tap_cares.run.mop_up"):
            running = list(model.objects.filter(status=RunStatus.RUNNING.value))
        for run in running:
            try:
                if _mop_up_one(model, run):
                    closed.append(str(run.entity_id))
            except Exception:
                logger.exception(
                    "[4b9e] mop-up check failed for %s %s; leaving it running", _label(model), run.entity_id
                )
        try:
            with _as_owner(model):
                dispatch_cleanups(model)
        except Exception:
            logger.exception("[90f3] clean-up dispatch failed for %s", _label(model))
    return closed


# ---------------------------------------------------------------------------
# The clean-up outbox (req-tap-cares-run-abort-cleanup)
# ---------------------------------------------------------------------------


def dispatch_cleanups(model: type[Any]) -> list[str]:
    """Recover lost dispatches, then enqueue one task per pending row of `model`."""
    from tap_cares.services.reaper import _dead_reason

    for run in list(model.objects.filter(cleanup_status=CleanupStatus.ENQUEUED.value)):
        probe = _Probe(run.cleanup_task_id, run.finished_at)
        reason = _dead_reason(probe)
        if reason is None:
            continue
        with transaction.atomic():
            row = model.objects.select_for_update().get(entity_id=run.entity_id)
            if row.cleanup_status != CleanupStatus.ENQUEUED.value:
                continue
            if row.cleanup_started_at is None:
                _patch_run(row, {"cleanup_status": CleanupStatus.PENDING.value}, f"clean-up task lost: {reason}")
            else:
                _patch_run(
                    row,
                    {
                        "cleanup_status": CleanupStatus.FAILED.value,
                        "cleanup_failure": f"the clean-up task died after it started the hook: {reason}",
                    },
                    "clean-up task died mid-hook",
                )
    enqueued: list[str] = []
    for run in list(model.objects.filter(cleanup_status=CleanupStatus.PENDING.value)):
        with transaction.atomic():
            row = model.objects.select_for_update().get(entity_id=run.entity_id)
            if row.cleanup_status != CleanupStatus.PENDING.value:
                continue  # deduplicated by run id under the lock
            result = run_abort_cleanup.enqueue(_label(model), str(row.entity_id))
            _patch_run(
                row,
                {"cleanup_status": CleanupStatus.ENQUEUED.value, "cleanup_task_id": str(result.id or "")},
                "clean-up dispatched",
            )
        enqueued.append(str(run.entity_id))
    return enqueued


class _Probe:
    """The reaper's derive steps read `task_result_id`, `started_at` and `entity`; a clean-up task has those."""

    def __init__(self, task_id: str, started_at: Any) -> None:
        self.task_result_id = task_id
        self.started_at = started_at
        self.entity = type("E", (), {"created_at": started_at})()


def _patch_run(row: Any, fields: dict[str, Any], why: str) -> None:
    from tap_auth.actors import acting_as
    from tap_grid.services import _patch_node_internal

    kind, _, _ = _capability_of(row)
    with acting_as(
        _actor_for(kind), batch_name="Run clean-up", batch_description=f"{_label(type(row))} {row.entity_id}: {why}"
    ):
        result = _patch_node_internal(  # TAP-AUTHZ-COV: every caller holds _as_owner, which authorizes grid.write for the owning program actor
            str(row.entity_id), fields
        )
    if not result.success:
        raise RuntimeError(
            f"clean-up bookkeeping on {row.entity_id} failed: {[(e.code, e.message) for e in result.errors]}"
        )


def _refusal(run: Any, cls: type[Any]) -> str:
    """Why a clean-up must not run (req-tap-cares-run-abort-cleanup, req-tap-cares-v0-emitter-23), or ""."""
    from tap_cares.models import EmissionJob, RunConfiguration
    from tap_cares.run_record import source_hash

    owner = _owner(run)
    recorded = getattr(owner, "source_hash", "") if owner is not None else ""
    if not recorded or source_hash(cls) != recorded:
        return f"{CODE_CHANGED}: the registered class's source hash differs from the one the run recorded"
    if isinstance(owner, EmissionJob):
        history = RunConfiguration.history.model.objects.filter(entity_id=owner.run_configuration_id)
        latest = history.order_by("-history_id").values_list("history_id", flat=True).first()
        config = cast("Any", RunConfiguration.objects.filter(entity_id=owner.run_configuration_id).first())
        if config is None or latest != owner.run_configuration_history_id or config.secret_ref != owner.secret_ref:
            return (
                f"{BINDING_CHANGED}: the configuration's current revision or secret_ref differs from what the run "
                "recorded; a clean-up never acts under a binding the operator did not arm for that run"
            )
    return ""


@task()
def run_abort_cleanup(model_label: str, run_id: str) -> None:
    """Claim, check and run one abort clean-up; record its outcome. Never retried once started."""
    from tap.secret_masker import safe_exception_text
    from tap_auth.actors import acting_as

    model = _model(model_label)
    with _as_owner(model), transaction.atomic():
        row = model.objects.select_for_update().filter(entity_id=run_id).first()
        if row is None or row.cleanup_started_at is not None:
            return
        if row.cleanup_status not in (CleanupStatus.ENQUEUED.value, CleanupStatus.PENDING.value):
            return
        kind, key, cls = _capability_of(row)
        refusal = "the capability class is not registered here" if cls is None else _refusal(row, cls)
        if refusal:
            _patch_run(row, {"cleanup_status": CleanupStatus.REFUSED.value, "cleanup_failure": refusal}, "refused")
            return
        _patch_run(row, {"cleanup_started_at": datetime.now(UTC).isoformat()}, "clean-up started")
    secret_data: dict[str, Any] = {}
    with _as_owner(model):
        row = model.objects.get(entity_id=run_id)
        try:
            instance, secret_data = _construct(kind, cls, row)
        except Exception as exc:
            failure = safe_exception_text(exc, [secret_data])
            _patch_run(
                row, {"cleanup_status": CleanupStatus.FAILED.value, "cleanup_failure": failure}, "clean-up failed"
            )
            return
    try:
        with acting_as(_actor_for(kind)):
            instance.on_abort(row)
    except Exception as exc:
        failure = safe_exception_text(exc, [secret_data])
        with _as_owner(model):
            _patch_run(
                row, {"cleanup_status": CleanupStatus.FAILED.value, "cleanup_failure": failure}, "clean-up failed"
            )
        return
    with _as_owner(model):
        _patch_run(row, {"cleanup_status": CleanupStatus.SUCCEEDED.value}, "clean-up succeeded")
    del key


def _construct(kind: str, cls: Any, run: Any) -> tuple[Any, dict[str, Any]]:
    """The capability class with its CURRENT configuration and envelope, as a run builds it."""
    from tap_cares.models import RunConfiguration
    from tap_cares.secrets.models import SecretRef
    from tap_cares.secrets.registry import resolve_secret

    owner = _owner(run)
    config = cast("Any", RunConfiguration.objects.get(entity_id=owner.run_configuration_id))
    secret_data: dict[str, Any] = {}
    ref = getattr(owner, "secret_ref", "") or config.secret_ref
    if ref:
        scope, _, key = ref.partition(":")
        secret_data = dict(resolve_secret(SecretRef(scope=scope, key=key)).data)
    if kind == "emitter":
        from tap_cares.emitters.base import EmitterConfig
        from tap_grid.models import Edge

        source = cast("Any", Edge.objects.filter(to_entity_id=owner.entity_id, edge_type="HAS_EMISSION_JOB").first())
        return (
            cls(
                EmitterConfig(
                    emitter_entity_id=source.from_entity_id,
                    emission_job_entity_id=owner.entity_id,
                    run_configuration_entity_id=config.entity_id,
                    run_configuration_history_id=owner.run_configuration_history_id,
                    run_configuration_version=owner.run_configuration_version,
                    settings=dict(config.settings or {}),
                    secret_ref=ref,
                    secret_data=secret_data,
                )
            ),
            secret_data,
        )
    from tap_cares.collectors.config import CollectorConfig
    from tap_grid.models import Edge

    source = cast("Any", Edge.objects.filter(to_entity_id=owner.entity_id, edge_type="HAS_COLLECTION_JOB").first())
    return (
        cls(
            CollectorConfig(
                collector_entity_id=source.from_entity_id,
                collection_job_entity_id=owner.entity_id,
                run_configuration_entity_id=config.entity_id,
                run_configuration_history_id=owner.run_configuration_history_id,
                run_configuration_version=owner.run_configuration_version,
                settings=dict(config.settings or {}),
                secret_ref=ref,
            )
        ),
        secret_data,
    )
