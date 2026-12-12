"""`run_emission`: the sole entry point of an emitter run (req-tap-cares-v0-emitter-11).

Same contract shape as `run_collection`: one transaction opens the run's lifecycle batch
(`source = "tap_cares.emitter"`), judges admission at the declared overlap limits, opens the
`EmissionJob` through `open_run` (its own owner job, in that same write, req-tap-cares-run-node-5,
req-tap-cares-run-helper; a start refused at its limit is one closed record), writes `Emitter --HAS_EMISSION_JOB--> EmissionJob`, and enqueues
`run_emitter` with JSON-safe ids. The job and its task commit together or not at all.

Two authorization decisions, never collapsed: the trigger (`cares.run_emitters`, the caller), and
the execution identity (the `tap_cares.emitter` program actor, whoever triggered it).
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast

from django.db import transaction

from tap_auth.capabilities import READ_CAPABILITY, WRITE_CAPABILITY
from tap_auth.enforcement import authorized, requires_capability
from tap_cares.emission import LIFECYCLE_BATCH_SOURCE, run_emitter, seal_emission_batch
from tap_cares.models import EmissionJob, Emitter, RunConfiguration
from tap_cares.run_report import core_report
from tap_cares.runs import ClosedBy, RunStatus
from tap_grid.batch import create_batch
from tap_grid.caller_context import CallerContext
from tap_grid.services import _create_edge_internal, _create_node_internal, _patch_node_internal

logger = logging.getLogger(__name__)


def _job_for_key(run_configuration_id: Any, idempotency_key: str) -> EmissionJob | None:
    return cast(
        "EmissionJob | None",
        EmissionJob.objects.filter(run_configuration_id=run_configuration_id, idempotency_key=idempotency_key).first(),
    )


def _emitter_for(registry_key: str) -> Emitter:
    """The Emitter node registered as `registry_key`."""
    from tap_cares.exceptions import EmitterNotFoundError

    emitter = cast("Emitter | None", Emitter.objects.filter(emitter_registry=registry_key).first())
    if emitter is None:
        raise EmitterNotFoundError(f"no Emitter node carries emitter_registry {registry_key!r}")
    return emitter


@requires_capability("cares.run_emitters")
def run_emission(
    emitter: Emitter,
    *,
    dry_run: bool,
    run_configuration: RunConfiguration | uuid.UUID | str | None = None,
    caller_context: CallerContext | None = None,
    manual_run: bool = False,
    manual_run_source: str = "",
    idempotency_key: str = "",
    self_test_only: bool = False,
) -> EmissionJob:
    """Start one emitter run. `dry_run=True` is a requested dry run; otherwise arming decides.

    `self_test_only=True` runs only the emitter's self-test, phase 1, and sends nothing: the job is a
    dry run with `dry_run_reason = self_test_only` and reads no arming (req-tap-cares-v0-emitter-27).
    An emitter that declares `SELF_TEST = NO_SELF_TEST` has nothing to run, so it is refused.

    The configuration is chosen per req-tap-cares-runconfig-selection: the emitter's only one, or
    the one named. A start at a declared overlap limit is recorded as a `failed` job naming the run
    that held the slot, and is never queued (req-tap-cares-runconfig-concurrency-7). A repeated
    manual request with the same `idempotency_key` returns the run the first opened.
    """
    from tap_auth.actors import EMITTER, acting_as, get_builtin_actor
    from tap_cares.run_record import OVERLAP_REFUSED, check_admission, select_configuration
    from tap_cares.runs import SELF, open_run

    del caller_context  # the trigger was authorized above; the run executes as the emitter actor
    if self_test_only:
        from tap_cares.registry import get_emitter, has_self_test

        if not has_self_test(get_emitter(emitter.emitter_registry)):
            raise ValueError(
                f"emitter {emitter.emitter_registry} declares SELF_TEST = NO_SELF_TEST; it has no self-test to run"
            )
        dry_run = True
    actor = get_builtin_actor(EMITTER)
    # Every read and write from here is the emitter actor's, whoever triggered the run: the trigger
    # needs cares.run_emitters only (req-tap-cares-runconfig-capabilities-2).
    # A stale run of a dead task must not hold the slot this run wants (req-tap-cares-run-mopup-2):
    # swept here, before admission is judged. `open_run` sweeps the type again at the open itself,
    # inside the admission transaction, as it does for every run type.
    from tap_cares.run_lifecycle import mop_up

    mop_up(EmissionJob)
    with acting_as(actor), authorized(CallerContext(user=actor), READ_CAPABILITY, operation="tap_cares.emitter.select"):
        configuration = select_configuration(emitter, run_configuration)
        if idempotency_key:
            existing = _job_for_key(configuration.entity_id, idempotency_key)
            if existing is not None:
                return existing

    ctx = CallerContext(user=actor)
    now = datetime.now(UTC)
    label = emitter.name or emitter.emitter_registry
    kind = "Self-test" if self_test_only else ("Dry run" if dry_run else "Run")
    description = (
        f"{kind} of emitter {label!r} with configuration {configuration.entity_id}"
        + (f", triggered from {manual_run_source}" if manual_run and manual_run_source else "")
        + f", at {now.isoformat()}."
    )
    try:
        with transaction.atomic(), acting_as(actor):
            with authorized(ctx, WRITE_CAPABILITY, operation="tap_cares.emitter.open_lifecycle_batch"):
                batch = create_batch(
                    name=f"Emission lifecycle: {label} @ {now.isoformat()}",
                    description=(
                        f"One emitter run's own bookkeeping for {label!r}: the EmissionJob, its HAS_EMISSION_JOB "
                        "edge, its send records and its close."
                    ),
                    source=LIFECYCLE_BATCH_SOURCE,
                    actor=actor,
                )
            batch_id = str(batch.entity_id)
            ctx = replace(ctx, batch_id=batch_id)
            # A self-test takes no slot and is never refused (-concurrency-13, aws-box Q77a).
            refusal = None if self_test_only else check_admission(emitter, configuration)
            from tap_cares.run_provenance import current_request_provenance

            payload: dict[str, Any] = {
                "name": f"{label} {now.isoformat()}",
                "description": description,
                "enqueued_at": now.isoformat(),
                "dry_run": dry_run,
                # The opened run and a refused one both record it (Q13c).
                "request_provenance": current_request_provenance(),
                "dry_run_reason": "self_test_only" if self_test_only else ("requested" if dry_run else ""),
                "run_mode": "self_test_only" if self_test_only else "full",
                "manual_run": manual_run,
                "manual_run_source": manual_run_source,
                "run_configuration_id": str(configuration.entity_id),
                "idempotency_key": idempotency_key,
            }
            if refusal is None:
                # The run opens through the one opener (req-tap-cares-run-helper): `running` from
                # kickoff to close, its own owner in the same write (req-tap-cares-run-node-5). Its
                # close is the task's.
                with acting_as(actor, batch_id=batch_id):
                    job_id = open_run(EmissionJob, owner_job_id=SELF, **payload).run_id
            else:
                # Refused at the limit: one closed record that never opened (-concurrency-7).
                job_id = uuid.uuid7()
                payload.update(
                    {
                        "started_at": now.isoformat(),
                        "owner_job_id": str(job_id),  # its own owner, in the same write (req-tap-cares-run-node-5)
                        "status": RunStatus.FAILED.value,
                        "finished_at": now.isoformat(),
                        "closed_by": ClosedBy.RUN.value,
                        "failure_kind": OVERLAP_REFUSED,
                        "failure": refusal.summary().replace("collector", "emitter"),
                        # A core-only ending: no emitter code ran (req-tap-cares-run-report).
                        "conclusion": "failed",
                        "conclusion_reason": OVERLAP_REFUSED,
                        "report": core_report(
                            summary=refusal.summary().replace("collector", "emitter"),
                            diagnostics=[
                                (
                                    "warn",
                                    "4d2c",
                                    "RUN_REFUSED_AT_LIMIT",
                                    "The run was refused at its configuration's concurrency limit and never queued.",
                                    {"blocked_by_job_id": str(refusal.blocking_job_id)},
                                )
                            ],
                        ),
                        "refusal_reason": OVERLAP_REFUSED,
                        "blocked_by_job_id": str(refusal.blocking_job_id),
                    }
                )
                created = _create_node_internal("emission_job", payload, caller_context=ctx, entity_id=job_id)
                if not created.success:
                    raise RuntimeError(
                        f"run_emission: EmissionJob create failed: {[(e.code, e.message) for e in created.errors]}"
                    )
            job = cast("EmissionJob", EmissionJob.objects.get(entity_id=job_id))
            _create_edge_internal(
                from_entity=emitter.entity, to_entity=job.entity, edge_type="HAS_EMISSION_JOB", caller_context=ctx
            )
            if refusal is not None:
                seal_emission_batch(batch_id, str(job_id))
            else:
                task_result = run_emitter.enqueue(str(emitter.entity_id), str(job_id), batch_id)
                if task_result.id:
                    try:
                        with transaction.atomic():
                            _patch_node_internal(str(job_id), {"task_result_id": task_result.id}, caller_context=ctx)
                    except Exception:
                        logger.exception("[6e21] emitter: could not record task_result_id on job %s", job_id)
    except Exception:
        if idempotency_key:
            with (
                acting_as(actor),
                authorized(CallerContext(user=actor), READ_CAPABILITY, operation="tap_cares.emitter.select"),
            ):
                existing = _job_for_key(configuration.entity_id, idempotency_key)
            if existing is not None:
                return existing
        raise
    with acting_as(actor), authorized(CallerContext(user=actor), READ_CAPABILITY, operation="tap_cares.emitter.select"):
        job.refresh_from_db()
    return job


ARM_EMITTER_BATCH_SOURCE = "cares.arm_emitters"
ARM_EMITTER_AUDIT_KEY = "arm_emitter"


class ArmingRefused(RuntimeError):
    """`arm_emitter` refused before any write; the message says why."""


@requires_capability("cares.arm_emitters")
def arm_emitter(
    run_configuration_id: uuid.UUID | str,
    *,
    on: bool,
    caller_context: CallerContext | None = None,
) -> dict[str, Any]:
    """Arm (`on=True`) or disarm one run configuration of an emitter (req-tap-cares-runconfig-emitter-arming).

    The one writer of the arming fields (-arming-3), on a batch of its own whose metadata is the
    audit record: operator, shell OS user, emitter, configuration, before, after. Arming binds the
    emitter's `EMITTER_VERSION` and `source_hash`, the configuration's latest history row as it
    stands before this write (`armed_history_id`, with `armed_version` for display), and its
    `secret_ref`. Refused when the source hash cannot be computed: an empty hash approves nothing.
    Disarming clears `send_authority` and keeps the last arming record for comparison.
    """
    import getpass

    from tap_auth.actors import EMITTER, acting_as, get_builtin_actor
    from tap_auth.errors import MissingActor
    from tap_cares.models import arming_write
    from tap_cares.registry import get_emitter
    from tap_cares.run_configuration_consistency import component_of
    from tap_cares.run_record import source_hash
    from tap_grid.batch import close_batch, fail_batch
    from tap_grid.caller_context import get_caller_context
    from tap_grid.models import Entity

    ctx = caller_context if caller_context is not None else get_caller_context()
    if ctx is None or ctx.user is None:
        raise MissingActor("arm_emitter needs a named operator; refused before any read")
    operator = getattr(ctx.user, "username", None)
    try:
        shell_user: str | None = getpass.getuser()
    except Exception:  # noqa: BLE001 - no OS identity available
        shell_user = None
    config_id = uuid.UUID(str(run_configuration_id))
    actor = get_builtin_actor(EMITTER)
    now = datetime.now(UTC)
    with (
        transaction.atomic(),
        acting_as(actor),
        authorized(CallerContext(user=actor), WRITE_CAPABILITY, operation="tap_cares.emitter.arm"),
    ):
        locked = Entity.objects.select_for_update().filter(pk=config_id).first()
        if locked is None or locked.deleted_at is not None:
            raise ArmingRefused(f"run configuration {config_id} is retired or missing")
        config = cast("RunConfiguration", RunConfiguration.objects.get(entity_id=config_id))
        component = component_of(config)
        if component is None or component.entity_type != "emitter":
            raise ArmingRefused(f"run configuration {config_id} does not configure an emitter; only emitters are armed")
        cls = get_emitter(component.registry_key)
        before = {name: getattr(config, name) for name in RunConfiguration.ARMING_FIELDS}
        if on:
            digest = source_hash(cls)
            if not digest:
                raise ArmingRefused(
                    f"{component.registry_key}'s source hash cannot be computed, and an empty hash approves "
                    "nothing; not armed (req-tap-cares-v0-emitter-12)"
                )
            history = RunConfiguration.history.model.objects.filter(entity_id=config_id)
            latest = history.order_by("-history_id").values_list("history_id", flat=True).first()
            after: dict[str, Any] = {
                "send_authority": True,
                "armed_emitter_version": str(cls.__dict__["EMITTER_VERSION"]),
                "armed_source_hash": digest,
                "armed_history_id": latest,
                "armed_version": int(locked.version),
                "armed_secret_ref": config.secret_ref or "",
            }
        else:
            after = {**before, "send_authority": False}
        audit = {
            ARM_EMITTER_AUDIT_KEY: {
                "operator": operator,
                "shell_user": shell_user,
                "emitter": component.registry_key,
                "run_configuration_id": str(config_id),
                "before": before,
                "after": after,
                "at": now.isoformat(),
            }
        }
        batch = create_batch(
            name=f"Emitter arming {'ON' if on else 'OFF'}: {component.registry_key} / {config_id}",
            description=(
                f"Operator {operator!r} {'armed' if on else 'disarmed'} run configuration {config_id} of emitter "
                f"{component.registry_key!r} at {now.isoformat()}."
            ),
            source=ARM_EMITTER_BATCH_SOURCE,
            actor=actor,
            metadata=audit,
        )
        with arming_write(config_id):
            result = _patch_node_internal(
                str(config_id), after, caller_context=CallerContext(user=actor, batch_id=str(batch.entity_id))
            )
        if not result.success:
            fail_batch(batch, "; ".join(f"{e.code}: {e.message}" for e in result.errors)[:500])
            raise ArmingRefused(f"arm_emitter failed: {[(e.code, e.message) for e in result.errors]}")
        close_batch(batch)
    logger.warning(
        "[c41f] emitter %s configuration %s %s by operator %r; audit batch %s",
        component.registry_key,
        config_id,
        "ARMED" if on else "DISARMED",
        operator,
        batch.entity_id,
    )
    return {**audit[ARM_EMITTER_AUDIT_KEY], "batch": str(batch.entity_id)}
