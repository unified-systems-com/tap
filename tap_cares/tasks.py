"""Django Tasks runtime for tap_cares collectors.

req-tap-cares-collector-task-execution, req-tap-cares-collector-job-sole-writer,
req-tap-cares-collector-failure-mode, req-tap-cares-collector-self-test
(spec-tap-cares-collector.md).

A single task — `run_collector` — runs a `CollectionJob` as two phases:

  - **Phase 1 — self-test.** Always runs (default-on gate,
    req-tap-cares-collector-self-test-10). Calls the
    `self_test_collector(collector)` service entry point and records the
    structured result onto `CollectionJob.self_test`. A non-runnable result
    fails the job via the standard collector failure mode before any
    external work. A `self_test_only` job stops here `complete`.
  - **Phase 2 — collect.** Only for a `full`, runnable job: looks up the
    registered collector class, builds a CollectorConfig, instantiates,
    invokes run(), and writes terminal state.

The task body is the sole writer to CollectionJob after row creation, apart
from the run mop-up's abandon (req-tap-cares-run-collection-job-3). Writes per run:
  - run_collection opens the run (`open_run`, req-tap-cares-run-helper): the row `running`, its
    own owner, with started_at (kickoff)
  - this task body writes task_started_at (task start), only while the row is
    still `running`
  - this task body closes the run through its handle (`attach_run`), the one conditional close
    from `running` (req-tap-cares-run-lifecycle-3): `status`, `conclusion`, `conclusion_reason`, the sealed
    `report` and `self_test` in one row update (req-tap-cares-run-report-1), and, just before it,
    one `CollectionJob --PRODUCED_BATCH--> Batch` edge per produced batch
    (req-tap-cares-collector-grift-import-6).

All of those writes — plus `run_collection`'s own kickoff writes — ride ONE
batch per run, opened by `run_collection` and threaded here through the task
payload (`req-tap-cares-collector-run-collection-10`). It is sealed on the way
out of the task, and only when the job actually reached a terminal status.

The collector reports through the `CollectionContext` core hands to `run(ctx)`; core reads the
context, never the collector instance, and seals the context's report at the close
(req-tap-cares-run-report).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from django.tasks import task

from tap.secret_masker import mask, safe_exception_text
from tap_auth.actors import COLLECTOR, acting_as, get_builtin_actor
from tap_cares import run_progress
from tap_cares.collectors.config import CollectorConfig
from tap_cares.exceptions import CollectorNotReadyError
from tap_cares.models import (
    CollectionJob,
    CollectionJobRunMode,
    Collector,
)
from tap_cares.queue_boundary import QueueBoundary, at_queue_boundary
from tap_cares.registry import get_collector
from tap_cares.run_context import CollectionContext
from tap_cares.run_lifecycle import RunHandle
from tap_cares.run_provenance import carries_request_provenance
from tap_cares.run_report import (
    RunReport,
    Sealed,
    core_report,
    misconfigured_report,
    seal,
    self_test_report,
)
from tap_cares.runs import FAILURE_ERROR, RunStatus, attach_run
from tap_grid.services import _patch_node_internal
from tap_grid.write_identity import RUN_COLLECTOR, outside_run_scope, run_write_scope

logger = logging.getLogger(__name__)

_SUMMARY_CAP = 2048

# Core's reason codes for a run it ends before or without the collector's code
# (spec-tap-cares-run.md, the conclusion table): a self-test that found the collector not runnable,
# and a configuration or class that does not resolve. FAILURE_ERROR is the code raising.
FAILURE_NOT_READY = "not_ready"
FAILURE_MISCONFIGURED = "misconfigured"


def _patch_job(job_entity_id: str, fields: dict[str, Any]) -> None:
    """Patch the CollectionJob row — the sole-writer's single write primitive.

    The `run_collector` task body is the sole writer to CollectionJob after row
    creation (req-tap-cares-collector-job-sole-writer); every one of its terminal
    and transition writes funnels through here. The task body runs under
    `acting_as(get_builtin_actor(COLLECTOR))`, so this inherits the named
    `tap_cares.collector` program actor from the contextvar — a no-request worker
    has no middleware to bind one (req-tap-auth-actor-model). The write backstop
    independently re-checks the bound actor holds `grid.write`.
    """
    # The job is core's record of the run, in the lifecycle batch core opened as the collector actor,
    # so it is written as that actor even when the collector's own code triggers it from inside the
    # run's write scope (a run's record is written under its lifecycle batch's identity).
    with outside_run_scope():
        _patch_node_internal(  # TAP-AUTHZ-COV: bound tap_cares.collector via acting_as; grid.write re-checked at the write backstop
            job_entity_id,
            fields,
        )


def _persist_declaration(job_entity_id: str) -> Callable[[list[dict[str, str]]], None]:
    """The hook that writes a collector's scope declaration onto its job when it is made.

    Owner ruling 2026-12-01 (Q112a): the declaration, and only the declaration, is persisted at
    declare time, so a run the mop-up abandons still shows the scopes it declared
    (req-tap-cares-run-report-5). Written only while the job is `running`, under its row lock, so it
    never touches a run someone else already closed.
    """

    def write(scopes: list[dict[str, str]]) -> None:
        from django.db import transaction

        with transaction.atomic():
            job = cast(
                "CollectionJob | None", CollectionJob.objects.select_for_update().filter(entity_id=job_entity_id).first()
            )
            if job is None or job.status != RunStatus.RUNNING.value:
                logger.warning(
                    "[58a8] collection job %s is not running; its scope declaration is not recorded", job_entity_id
                )
                return
            _patch_job(job_entity_id, {"declared_scopes": scopes})

    return write


class _AlreadyClosed(Exception):
    """The run was closed by someone else (the mop-up) before this close; nothing was written."""


def _collapse_claims(produced_batches: list[tuple[str, str]]) -> dict[str, str]:
    """One claim per batch, in the order first seen; ``imported`` beats ``skipped``.

    A document submitted twice in one run reports its batch twice: once imported, then skipped,
    because the importer found it present the second time. Both are one fact about one (job,
    batch) pair (req-grid-edge-produced-batch-claims-2).
    """
    claims: dict[str, str] = {}
    for batch_id, disposition in produced_batches:
        if claims.get(batch_id) != "imported":
            claims[batch_id] = disposition
    return claims


def _link_produced_batches(job: CollectionJob, produced_batches: list[tuple[str, str]]) -> list[dict[str, Any]]:
    """Link each batch the run produced to its job with one PRODUCED_BATCH edge; return what did not link.

    req-tap-cares-collector-grift-import-6. Called by the run_collector body, the sole
    CollectionJob writer, on both terminal paths and before the terminal patch, from the collector
    context's ``produced_batches``, so partial progress on a failed run stays
    visible.

    PRODUCED_BATCH is a plain key (job, batch) (req-grid-edge-produced-batch-claims): repeats
    collapse to one claim per batch, and the edge is found by identity before one is created, so
    linking twice makes no second edge. At most one job may hold ``imported`` for a batch: an
    ``imported`` claim locks the batch's row, reads who already holds ``imported``, and writes in
    the same savepoint, so two jobs' checks cannot interleave. A claim another job already holds
    is not written. A later job's ``skipped`` edge to a batch it did not produce is designed
    behaviour and is written as usual; a ``skipped`` claim has nothing to check, so it locks
    nothing. Claims are linked in batch-id order, never the order the run reported them, so two
    jobs locking the same batches take the locks in one order and neither waits on the other.

    The batches themselves landed via ``grift_import`` before this runs, so a claim that fails
    for any other reason is logged and skipped, never crashing an already-committed collection.
    Every claim that did not become an edge, refused or failed, is returned for the task body to
    record on the job, so a missing edge is never only a log line.

    TAP-IMPLEMENTS: req-grid-edge-produced-batch-claims@573c12406621/d81e7ca6b6fa (derivation) —
        the one place a run's batch claims become edges: collapse, find-or-create by identity, and
        the locked check that keeps one imported claim per batch.
    """
    if not produced_batches:
        return []
    from django.db import transaction

    from tap_grid.batch import imported_by
    from tap_grid.models import Entity
    from tap_grid.services import _create_edge_internal, _replace_edge_internal, resolve_edge_identity

    job_id = str(job.entity_id)
    unlinked: list[dict[str, Any]] = []
    for batch_id, disposition in sorted(_collapse_claims(produced_batches).items()):
        try:
            with transaction.atomic():
                if disposition != "imported":
                    batch_entity = Entity.objects.get(id=batch_id)
                else:
                    batch_entity = Entity.objects.select_for_update(no_key=True).get(id=batch_id)
                    holders = [producer for producer in imported_by(batch_id) if producer != job_id]
                    if holders:
                        logger.error(
                            "[d812] PRODUCED_BATCH claim refused: job %s claims to have imported batch %s, "
                            "which job(s) %s already hold as imported",
                            job_id,
                            batch_id,
                            holders,
                        )
                        unlinked.append(
                            {"code": "PRODUCED_BATCH_CONFLICT", "batch_entity_id": batch_id, "imported_by": holders}
                        )
                        continue
                found = resolve_edge_identity("PRODUCED_BATCH", job_id, batch_id, {})
                if found.found:
                    if disposition == "imported":
                        _replace_edge_internal(  # TAP-AUTHZ-COV: bound tap_cares.collector via acting_as; grid.write re-checked at the write backstop
                            found.entity_id, {"properties": {"disposition": "imported"}}
                        )
                    continue
                _create_edge_internal(  # TAP-AUTHZ-COV: bound tap_cares.collector via acting_as; grid.write re-checked at the write backstop
                    from_entity=job.entity,
                    to_entity=batch_entity,
                    edge_type="PRODUCED_BATCH",
                    properties={"disposition": disposition},
                )
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "[f381] PRODUCED_BATCH edge creation failed: job %s -> batch %s (disposition=%s)",
                job.entity_id,
                batch_id,
                disposition,
            )
            unlinked.append(
                {
                    "code": "PRODUCED_BATCH_LINK_FAILED",
                    "batch_entity_id": batch_id,
                    "disposition": disposition,
                    # The class only: an exception's text can carry SQL or values, and the job's
                    # results are read through the API; the full detail is in the log line above.
                    "error": type(exc).__name__,
                }
            )
    return unlinked


def _record_unlinked_claims(report: RunReport, unlinked: list[dict[str, Any]]) -> None:
    """Record each claim that did not become an edge on the run's report: loud, persisted, status unchanged.

    A core diagnostic, so it survives a fallback report; the run's conclusion does not change, because
    its data already committed (req-grid-edge-produced-batch-claims-4). A refused ``imported`` claim
    is ``PRODUCED_BATCH_CONFLICT``; a claim that failed for any other reason is
    ``PRODUCED_BATCH_LINK_FAILED``.
    """
    for claim in unlinked:
        data = {key: value for key, value in claim.items() if key != "code"}
        if claim["code"] == "PRODUCED_BATCH_CONFLICT":
            report.core(
                "error",
                "4ffa",
                "PRODUCED_BATCH_CONFLICT",
                f"Batch {claim['batch_entity_id']} is already held as imported by job(s) "
                f"{', '.join(claim['imported_by'])}; this job's imported claim was not recorded.",
                message_data=data,
            )
        else:
            report.core(
                "error",
                "d874",
                "PRODUCED_BATCH_LINK_FAILED",
                f"Batch {claim['batch_entity_id']} ({claim['disposition']}) was not linked to this job "
                f"({claim['error']}; the server log has the detail).",
                message_data=data,
            )


class CollectionFailed(RuntimeError):
    """A collector run failed; carries only the scrubbed failure text (req-tap-cares-secrets-masker-5).

    The task body raises this, `from None`, in place of the collector's own exception: the queue
    logs a failing task's traceback and stores its text in its own table, and the collector's
    message may echo its credential.
    """


def _safe_summary(exc: BaseException) -> str:
    msg = safe_exception_text(exc)
    if len(msg) > _SUMMARY_CAP:
        msg = msg[:_SUMMARY_CAP]
    return msg


def _failure_summary(report: RunReport, failure_text: str) -> None:
    """Give a failed run a summary when the collector set none (req-tap-cares-collector-failure-mode-3).

    Precedence: the collector's own summary; then the count of error diagnostics, "Failed with N
    error(s)"; then the scrubbed exception text.
    """
    if report.summary:
        return
    errors = report.error_count()
    if errors:
        report.set_summary(f"Failed with {errors} error{'s' if errors != 1 else ''}")
    else:
        report.set_summary(failure_text)


@task()
@carries_request_provenance(CollectionJob, "collection_job_entity_id")
def run_collector(
    collector_entity_id: str,
    collection_job_entity_id: str,
    lifecycle_batch_entity_id: str = "",
) -> None:
    """Execute one collector run as the named tap_cares.collector program actor.

    A no-request Django-Tasks worker has no middleware to bind an actor onto the
    `CallerContext`, so the task binds its own named `tap_cares.collector` program
    actor at entry; every downstream service-layer write — the CollectionJob
    transition/terminal patches and the collector's `submit_grift` GRIFT import —
    inherits it from the contextvar (req-tap-auth-actor-model). This boundary is
    what closes the "green in CI, denied in prod" class: CI runs under an ambient
    test actor, a real worker thread has none, and an unbound write fails closed
    at the backstop. The run itself is `_run_collection_job` below.

    The run's own lifecycle writes — the task-start write, the close,
    the `PRODUCED_BATCH` correlation edges — share the batch `run_collection`
    opened for them (req-tap-cares-collector-run-collection-10). Its id arrives
    in the task payload rather than through a context manager because these
    writes are on the far side of a task boundary from the ones that opened it.
    Binding it via `acting_as(..., batch_id=...)` scopes every ambient write in
    this body to that batch without threading a `CallerContext` through each
    call; the collector's GRIFT import is unaffected — `grift_import` builds its
    own per-batch context and ignores the ambient scope, so imported data stays
    in its own named batch. The batch is sealed on the way out, and only if the
    job actually reached a terminal status (`_seal_lifecycle_batch`).

    Args:
        collector_entity_id: UUIDv7 of the Collector node (as string).
        collection_job_entity_id: UUIDv7 of the CollectionJob node (as string).
        lifecycle_batch_entity_id: UUIDv7 of the batch carrying this run's own
            lifecycle writes (as string). Empty means no lifecycle batch was
            opened — the pre-#473 payload shape, still accepted so a task
            enqueued before this change can drain.

    Note on `takes_context`: this task does NOT use Django Tasks'
    `takes_context=True` mechanism. Steady Queue 0.2.0 doesn't honor that
    flag — its `ClaimedExecution.perform()` calls `task.func(*args, **kwargs)`
    without injecting a `TaskContext`, so a context-taking task fails with
    a "missing positional argument" error when picked up by a steady_queue
    worker. We capture `task_result.id` on the enqueue side instead
    (see `tap_cares.services.run_collection`). Restore `takes_context=True`
    once upstream gains support.

    Whatever escapes reaches the queue scrubbed with the run's redact values, as its own class
    (`tap_cares.queue_boundary`).
    """
    at_queue_boundary(
        lambda boundary: _run_collector(
            boundary, collector_entity_id, collection_job_entity_id, lifecycle_batch_entity_id
        )
    )


def _run_collector(
    boundary: QueueBoundary, collector_entity_id: str, collection_job_entity_id: str, lifecycle_batch_entity_id: str
) -> None:
    # Verify the payload's batch id BEFORE it scopes a single write. The seal
    # checks the same binding on the way out, but a check only at the end would
    # refuse to close a foreign batch after this body had already written the
    # run's status patches and PRODUCED_BATCH edges into it — and a closed batch
    # is not an append barrier, so those events would stay. A payload that does
    # not verify runs UNSCOPED: the run still happens (a bad third argument must
    # not stop collection), its bookkeeping falls back to batches of its own
    # (labelled below), and the ERROR log names both sides
    # (req-tap-cares-collector-run-collection-16).
    from tap_cares.services import _is_lifecycle_batch_of

    scoped_batch_id = (
        lifecycle_batch_entity_id
        if _is_lifecycle_batch_of(lifecycle_batch_entity_id, collection_job_entity_id, operation="bind")
        else None
    )

    # An unscoped run's bookkeeping writes mint their own batches, and a minted batch
    # must say what it is (req-grid-service-batch-label-required); a scoped run joins
    # the lifecycle batch and the label goes unused.
    with acting_as(
        get_builtin_actor(COLLECTOR),
        batch_id=scoped_batch_id,
        batch_name=f"Collection run (unscoped): job {collection_job_entity_id}",
        batch_description=(
            f"Bookkeeping for collection job {collection_job_entity_id}, run without a verified "
            "lifecycle batch, so each write carries its own batch."
        ),
    ):
        try:
            started = _start_collection_job(collector_entity_id, collection_job_entity_id)
            if started is not None:
                # The run kickoff opened (`open_run`, req-tap-cares-run-helper), closed here.
                with started.run:
                    boundary.watch(started.run)
                    _run_collection_job(
                        collector_entity_id, collection_job_entity_id, started, scoped_batch_id=scoped_batch_id
                    )
        finally:
            # Seal in `finally` so a raised failure — the standard collector
            # failure mode re-raises after its terminal patch — closes the batch
            # too. `_seal_lifecycle_batch` re-reads the job and seals only if it
            # is terminal, so a body that died before writing terminal state
            # leaves the batch open on purpose; see its docstring and
            # unified-systems-com/tap#471.
            from tap_cares.services import _seal_lifecycle_batch

            _seal_lifecycle_batch(scoped_batch_id or "", collection_job_entity_id)


def _bookkeeping_scope(operation: str) -> Any:
    """The service write scope for the task body's own records on its lifecycle batch.

    The completeness statement and the candidate record are metadata the run writes on its
    own lifecycle batch, as `_seal_lifecycle_batch` writes its status, and like the seal
    they go through the service boundary: `authorized` opens the write scope for a
    write-class capability, so the batch write passes the write guard instead of tripping
    it (unified-systems-com/tap#906). The task body already acts as the collector.
    """
    from tap_auth.capabilities import WRITE_CAPABILITY
    from tap_auth.enforcement import authorized
    from tap_grid.caller_context import CallerContext

    return authorized(CallerContext(user=get_builtin_actor(COLLECTOR)), WRITE_CAPABILITY, operation=operation)


def _refusal_code(exc: Exception) -> str:
    """The error's code (or class), never its text, which can carry statement values (tap#906)."""
    return str(getattr(exc, "code", "") or type(exc).__name__)


def _record_completeness(scoped_batch_id: str | None, ctx: CollectionContext, pointers: dict[str, Any]) -> None:
    """Record the collector's surface statements on the run's lifecycle batch, and point at them.

    Runs after `run()` on both terminal paths and before the close, while the lifecycle batch is
    still open (`_seal_lifecycle_batch` closes it afterwards). The recorder validates the statement,
    binds every cited `applied_batches` entry to the batches THIS run produced, and derives `applied`
    (req-grid-reconcile-evidence-6). A refused statement is logged at ERROR and swallowed:
    bookkeeping never turns a completed collection into a failed one. The report copies none of it;
    it points (req-tap-cares-run-report-pointers): `recorded` exactly when the batch holds a
    statement, `not_recorded` with the refusal's code, `no_surfaces` when the run stated nothing.
    """
    if scoped_batch_id:
        pointers["lifecycle_batch_id"] = scoped_batch_id
    if not ctx.surfaces_declared:
        pointers["completeness"] = "no_surfaces"
        return
    if not scoped_batch_id:
        logger.error(
            "[79ec] collector recorded %d completeness surface(s) but the run is unscoped; nothing recorded",
            len(ctx.surfaces),
        )
        pointers["completeness"] = "not_recorded"
        pointers["completeness_error"] = "UNSCOPED_RUN"
        return
    from tap_grid.completeness import completeness_of, record_completeness
    from tap_grid.models import Batch

    try:
        with _bookkeeping_scope("tap_cares.collector.record_completeness"):
            record_completeness(
                Batch.objects.get(entity_id=scoped_batch_id),
                list(ctx.surfaces),
                produced_batches={batch_id for batch_id, _ in ctx.produced_batches},
            )
    except Exception as exc:
        logger.exception(
            "[23f6] collector: completeness statement refused for lifecycle batch %s; not recorded: %s",
            scoped_batch_id,
            exc,
        )
        pointers["completeness"] = "not_recorded"
        pointers["completeness_error"] = _refusal_code(exc)
        return
    recorded = completeness_of(Batch.objects.get(entity_id=scoped_batch_id)) is not None
    pointers["completeness"] = "recorded" if recorded else "not_recorded"


def _previous_run(collector_entity_id: str, job_entity_id: str) -> tuple[Any, set[str]]:
    """The previous good run of this run's series: its lifecycle batch and the batches it produced.

    The series is the run configuration, and within it the `secret_ref` its pinned revision named
    (req-tap-cares-runconfig-series): another configuration's run, or one under another credential,
    is never this run's previous run. A good run concluded `complete` (req-tap-cares-run-conclusion);
    a partial one licenses no comparison.

    The previous run's completeness statement is what candidate derivation compares this run's
    against for withdrawal (req-grid-reconcile-candidates-4); its produced batches are the evidence
    that a withdrawn child was ever observed. Its lifecycle batch is read through the same
    verification the worker and the seal use (`_is_lifecycle_batch_of`), so a job whose batch pointer
    does not check out yields no previous run rather than a foreign one. ``(None, set())`` when
    there is none.
    """
    from tap_cares.run_record import previous_series_job
    from tap_cares.services import _is_lifecycle_batch_of
    from tap_grid.batch import produced_batches
    from tap_grid.models import Batch

    previous = previous_series_job(collector_entity_id, job_entity_id)
    if previous is None:
        return None, set()
    lifecycle_batch_id = str(previous.entity.last_changed_batch_id)
    if not _is_lifecycle_batch_of(lifecycle_batch_id, str(previous.entity_id), operation="candidate derivation"):
        return None, set()
    produced = produced_batches(previous.entity_id)
    # Both dispositions: this run's set is the context's produced batches, which `submit_grift` fills
    # with both imported and skipped batch ids, and the derivation keeps only the closed ones.
    return Batch.objects.get(entity_id=lifecycle_batch_id), set(produced["imported"]) | set(produced["skipped"])


def _record_candidates(
    scoped_batch_id: str | None,
    ctx: CollectionContext,
    collector_entity_id: str,
    job_entity_id: str,
    pointers: dict[str, Any],
) -> None:
    """Derive and record this run's retirement candidates beside its completeness statement.

    Runs right after `_record_completeness`, on the same batch and under the same discipline:
    authority is off, so the record licenses nothing and retires nothing
    (req-grid-reconcile-candidates); a refused derivation is logged at ERROR and swallowed, and the
    report points at the outcome (req-tap-cares-run-report-pointers). A run with no recorded
    statement has nothing to derive from and records nothing.
    """
    if not scoped_batch_id or not ctx.surfaces_declared:
        return
    from tap_grid.candidates import candidates_of, record_candidates
    from tap_grid.completeness import completeness_of
    from tap_grid.models import Batch

    try:
        batch = Batch.objects.get(entity_id=scoped_batch_id)
        if completeness_of(batch) is None:
            return
        previous_batch, previous_produced = _previous_run(collector_entity_id, job_entity_id)
        from tap_cares.run_record import observed_by_other_configurations

        run_configuration_id = (
            CollectionJob.objects.filter(entity_id=job_entity_id)
            .values_list("run_configuration_id", flat=True)  # type: ignore[misc]  # django-stubs: BaseModel manager
            .first()
        )
        with _bookkeeping_scope("tap_cares.collector.record_candidates"):
            record_candidates(
                batch,
                produced_batches={batch_id for batch_id, _ in ctx.produced_batches},
                previous_batch=previous_batch,
                previous_produced_batches=previous_produced,
                # One configuration never withdraws, or cascades into, what another last observed
                # (req-tap-cares-runconfig-series-5, -6).
                observed_elsewhere=(
                    observed_by_other_configurations(run_configuration_id) if run_configuration_id else None
                ),
            )
    except Exception as exc:
        logger.exception(
            "[be00] collector: candidate derivation refused for lifecycle batch %s; not recorded: %s",
            scoped_batch_id,
            exc,
        )
        pointers["candidates"] = "not_recorded"
        pointers["candidates_error"] = _refusal_code(exc)
        return
    recorded = candidates_of(Batch.objects.get(entity_id=scoped_batch_id)) is not None
    pointers["candidates"] = "recorded" if recorded else "not_recorded"


def _reconcile_stamp(scoped_batch_id: str | None) -> dict[str, Any] | None:
    """The run's reconcile configuration as the verb reads it, for the collector context's view.

    Read through the verb's own reader (``run_config_of``), so the context and the verb cannot
    disagree, and it fails closed the same way. None when the run has no lifecycle batch.
    """
    from tap_grid.models import Batch
    from tap_grid.reconcile import run_config_of

    if not scoped_batch_id:
        return None
    batch = Batch.objects.filter(entity_id=scoped_batch_id).first()
    return run_config_of(batch) if batch is not None else None


def _reconcile(scoped_batch_id: str | None, ctx: CollectionContext) -> None:
    """The run's final phase (req-grid-reconcile-verb): the one reconcile verb, called once, and only
    for a run whose report sealed valid with `status = complete` and `conclusion = complete`
    (req-tap-cares-run-report, "Reconciliation waits on the conclusion"). A partial or failed run's
    evidence licenses no retirement.

    Authority and budget are the run's: stamped on the lifecycle batch by `run_collection` before any
    collector code ran; the verb reads them from the stamp and nowhere else, so nothing here, or in a
    collector, can arm a run. The verb runs as the bound `tap_cares.collector` program actor. A
    refusal is logged at ERROR and recorded as a core diagnostic: the collection succeeded, the
    reconcile phase did not, and a reader of the run must be able to tell.
    """
    if not scoped_batch_id or not ctx.surfaces_declared:
        return
    from tap_grid.candidates import candidates_of
    from tap_grid.models import Batch
    from tap_grid.services import reconcile

    try:
        batch = Batch.objects.get(entity_id=scoped_batch_id)
        if candidates_of(batch) is None:
            return
        record = reconcile(scoped_batch_id)
        _report_edge_authority(ctx.report, scoped_batch_id, record)
    except Exception as exc:
        logger.exception(
            "[5bd1] collector: reconcile refused for lifecycle batch %s; not applied: %s", scoped_batch_id, exc
        )
        ctx.report.core(
            "error",
            "e7c4",
            "RECONCILE_NOT_APPLIED",
            "The reconcile phase failed and applied nothing; the server log has the detail.",
            message_data={"lifecycle_batch_entity_id": scoped_batch_id, "error": _refusal_code(exc)},
        )


def _report_edge_authority(report: RunReport, scoped_batch_id: str, record: Any) -> None:
    """Put the run's edge-authority outcome on its report, where a reader of the run looks
    (``req-grid-reconcile-edge-authority-13``): the removals applied, and each held claim with the
    command that releases it. With authority off the reconcile record says what stands unapplied,
    and the report says nothing more."""
    from tap_grid.reconcile import EDGE_AUTHORITY_KEY

    edge = (record or {}).get(EDGE_AUTHORITY_KEY) or {}
    if edge.get("authority") != "on":
        return
    counts = edge.get("counts") or {}
    # Held proposals were not applied: they are the warning below, never "applied".
    worked = {outcome: n for outcome, n in sorted(counts.items()) if outcome != "held" and n}
    if worked:
        report.core(
            "info",
            "4e14",
            "EDGE_AUTHORITY_APPLIED",
            "The reconcile phase applied the run's edge-authority proposals: "
            + ", ".join(f"{n} {outcome}" for outcome, n in worked.items()),
            message_data={"counts": counts},
        )
    for claim in edge.get("held_claims", []):
        report.core(
            "warn",
            "2802",
            "EDGE_AUTHORITY_HELD",
            f"An edge-authority claim asserted none of the {claim['in_scope']} live {claim['edge_type']} edge(s) "
            f"{claim['direction']} of {claim['anchor_entity_id']}, so nothing was removed for it. A later run "
            f"that reads the scope again supersedes the hold; if the scope really is empty, an operator "
            f"releases it: manage.py release_edge_authority_hold {scoped_batch_id} "
            f"--claim {claim['claim_event_id']} --as <operator>",
            message_data=dict(claim),
        )


class _MISCONFIGURED(Exception):
    """A run refused at start because of its configuration; already recorded on the job."""


def _core_close(
    run: RunHandle,
    status: str,
    *,
    reason: str,
    report: dict[str, Any],
    failure: str = "",
    extra: dict[str, Any] | None = None,
) -> bool:
    """Close a run with a report core wrote alone (req-tap-cares-run-report, "Endings core writes alone").

    Through the run's handle, the one conditional close from `running` (req-tap-cares-run-lifecycle-3):
    the task body and the run mop-up cannot both close it; whichever takes the row lock first wins,
    and the other changes nothing and is logged.
    """
    conclusion = "complete" if status == RunStatus.COMPLETE.value and not reason else "failed"
    return bool(
        run.close(
            status,
            conclusion=conclusion,
            conclusion_reason=reason,
            report=report,
            failure_kind=reason if status != RunStatus.COMPLETE.value else "",
            failure=failure,
            fields=extra,
        )
    )


def _close_misconfigured(run: RunHandle, collector_registry: str, summary: str) -> None:
    """Close a run misconfigured: a phase-1 failure carrying RUN_CONFIGURATION_INVALID (-self-test-2).

    `summary` is already scrubbed (`_safe_summary`). Called only by the task's start, inside the
    transaction that holds the job's row lock and has found the start unclaimed; the start raises
    for the task once that transaction has committed.
    """
    from tap_cares.collectors.readiness import CollectorReadinessStatus, CollectorSelfTestResult, check_fail

    readiness = CollectorSelfTestResult.from_checks(
        [
            check_fail(
                "RUN_CONFIGURATION_INVALID",
                summary,
                readiness_status=CollectorReadinessStatus.ERROR,
                context={"collector_registry": collector_registry},
            )
        ],
        summary=summary,
        collector_registry=collector_registry,
    ).with_checked_at(datetime.now(UTC))
    _core_close(
        run,
        RunStatus.FAILED.value,
        reason=FAILURE_MISCONFIGURED,
        report=misconfigured_report(
            summary=summary,
            code="RUN_CONFIGURATION_INVALID",
            message="The run's configuration was refused before the collector was constructed.",
            site="a3d0",
        ),
        failure=summary,
        extra={"self_test": readiness.to_dict()},
    )


def _close_failed_start(run: RunHandle, start_failure: str) -> None:
    """Close a run that failed before its collector ran; the start raises for the task afterwards."""
    _core_close(
        run,
        RunStatus.FAILED.value,
        reason=FAILURE_ERROR,
        report=core_report(
            summary=start_failure,
            diagnostics=[
                ("error", "b19e", "RUN_START_FAILED", "The run failed before its collector was resolved.", None)
            ],
        ),
        failure=start_failure,
    )


def _close_refused_import_workers(run: RunHandle, refusal: Any) -> str:
    """Close a run whose import workers no longer fit the instance's total as it starts (rule 20).

    Nothing is downgraded: a run that declared workers and cannot have them is closed, failed, with
    the refusal reason, and no component code runs. The judgement and this close are one
    transaction (`_start_collection_job`), under the job's row lock, so the run is closed only by
    the delivery that would have started it. Returns the summary the start raises with.
    """
    summary: str = refusal.summary()[:_SUMMARY_CAP]
    blocked_by = str(refusal.blocking_job_id) if refusal.blocking_job_id else None
    _core_close(
        run,
        RunStatus.FAILED.value,
        reason=refusal.reason,
        report=core_report(
            summary=summary,
            diagnostics=[
                (
                    "warn",
                    "67bb",
                    "RUN_REFUSED_IMPORT_WORKERS",
                    "The run was refused as it started: the import workers its pinned configuration "
                    "declares do not fit this instance's total. Nothing was run on fewer.",
                    {"blocked_by_job_id": blocked_by, "rule": refusal.rule},
                )
            ],
        ),
        failure=summary,
        extra={"refusal_reason": refusal.reason, "blocked_by_job_id": blocked_by},
    )
    return summary


@dataclass(frozen=True, slots=True)
class _Started:
    """What the task's start resolved and claimed, for the run's body."""

    run: RunHandle
    job: CollectionJob
    collector: Collector
    cls: type | None
    snapshot: Any


def _start_collection_job(collector_entity_id: str, collection_job_entity_id: str) -> _Started | None:
    """Resolve what this run is and claim the task's start; None when there is nothing to run.

    The run was opened at kickoff (`open_run` in `run_collection`); its handle here is attached, and
    every ending before the claim (a run that fails to start, a refused configuration) goes through
    that handle's conditional close.

    One delivery starts the run, and only that delivery may end it from here
    (req-tap-cares-run-collection-job-5). Everything before the transaction below only reads: what
    this delivery found (a configuration it cannot read, a failure, a refusal) is kept and acted on
    in that one transaction, under the job's row lock, after the lock has shown the run still
    `running` and its start unclaimed. So each write a start can make sits behind the same check:
    the close of a misconfigured run, of a run that failed to start, of a run refused its import
    workers (each a status, the failure and refusal fields, the report and what the handle's close
    adds), and the task-start write (the start time, the pin, the code identity). A delivery that
    finds the start claimed writes none of them (Issue# 1747 - tap).
    """
    # Task start. Before the task-start write, resolve what this run is: the Collector node, its loaded
    # class, and the configuration revision it reads now (req-tap-cares-runconfig-delivery,
    # req-tap-cares-collector-version rule 3). The task-start write records all of it, so the job
    # names the code and the revision that actually ran. The configuration's row lock is held
    # only inside take_snapshot and released before any plugin code (-delivery-7). The
    # task_result_id is set on the enqueue side in run_collection.
    from tap_cares.run_record import code_identity, take_snapshot

    job = CollectionJob.objects.get(entity_id=collection_job_entity_id)
    if job.status != RunStatus.RUNNING.value:
        # Closed before its task started it (the mop-up abandoned a reservation whose task looked
        # dead): nothing runs, and nothing is written (req-tap-cares-run-collection-job-3).
        logger.warning(
            "[0c4d] collection job %s is already %s before its task started; not running it",
            collection_job_entity_id,
            job.status,
        )
        return None
    if job.task_started_at is not None:
        # Another delivery of this task already claimed the start. Read here, before anything a
        # start can write (a refused configuration closes the run), so this delivery changes
        # nothing; the claim below reads it again under the row lock, where it is decided.
        _refuse_second_delivery(collection_job_entity_id, job.task_started_at)
        return None
    run = attach_run(CollectionJob, collection_job_entity_id)
    snapshot = None
    identity: dict[str, Any] = {}
    start_failure: str | None = None
    misconfigured: str | None = None
    try:
        collector = Collector.objects.get(entity_id=collector_entity_id)
        try:
            cls = get_collector(collector.collector_registry)
        except Exception:
            # Not loaded in this worker (an uninstalled plugin, a stale supervisor): the code fields stay
            # empty and phase 1 fails it with RUNNER_UNAVAILABLE, as before (collector-version rule 3).
            cls = None
        if cls is not None:
            if job.run_configuration_id is None:
                raise RuntimeError(
                    f"collection job {collection_job_entity_id} names no run configuration; every run has one "
                    "(req-tap-cares-runconfig-selection-2)"
                )
            try:
                snapshot = take_snapshot(job.run_configuration_id, collector)
            except Exception as refused:
                # Core checks the configuration before any component code: a refusal ends the run
                # misconfigured, by phase 1's standard failure mode (req-tap-cares-runconfig-self-test-2).
                # Only the scrubbed summary is kept; the run is closed with it below, under the lock.
                misconfigured = f"misconfigured: {_safe_summary(refused)}"[:_SUMMARY_CAP]  # TAP-SECRET-FLOW: only _safe_summary(refused) leaves the handler
            if misconfigured is None:
                identity = code_identity(cls, collector.collector_registry)
    except Exception as exc:
        # A missing Collector node fails the job before phase 1; self_test never ran, so it is not
        # written. Kept as text, so no later write can chain the original exception in.
        start_failure = safe_exception_text(exc)[:_SUMMARY_CAP]

    now = datetime.now(UTC)
    from django.db import transaction

    from tap_cares.run_record import readmit_import_workers

    refusal = None
    refusal_summary = ""
    with transaction.atomic():
        # The instance's import workers must have room for the run at the revision it is about to
        # pin: the start is the authoritative moment, not the kickoff
        # (req-tap-cares-collector-parallel rule 20). The judgement, the claim of the task's start
        # and the write that publishes the pin are this one transaction, under the admission
        # claim the judgement takes. So the pin a run is counted at is only ever written by a
        # delivery of its task that claims the start here: one that is judged and then turned
        # away has written nothing, and no edit can fall between the judgement and the pin
        # (PR# 1715 - tap, Codex and Grok). A self-test starts no worker and is not judged.
        if (
            misconfigured is None
            and start_failure is None
            and snapshot is not None
            and job.run_mode != CollectionJobRunMode.SELF_TEST_ONLY
        ):
            try:
                # Its own savepoint, so an error while judging leaves this transaction usable; the
                # claim it takes is kept when the savepoint is released, to the end of the transaction.
                with transaction.atomic():
                    refusal = readmit_import_workers(job.entity_id, snapshot.import_workers)
            except Exception as exc:
                # A total that cannot be read (not a count) is an error where it is read, never a
                # fallback: the run fails to start, and says so, like any other failure before its
                # collector runs. Nothing is written in this transaction.
                start_failure = safe_exception_text(exc)[:_SUMMARY_CAP]
        # The task's start (req-tap-cares-run-collection-job): the row is already `running`, and is
        # written only while it still is and no delivery has started it, under its row lock. So a
        # run the mop-up closed first stays closed, a run already started is not started again,
        # and nothing runs.
        locked = cast("CollectionJob", CollectionJob.objects.select_for_update().get(entity_id=collection_job_entity_id))
        if locked.status != RunStatus.RUNNING.value:
            logger.warning("[0c4e] collection job %s was closed as its task started; not running it", job.entity_id)
            return None
        if locked.task_started_at is not None:
            # The start is claimed only while `task_started_at` is empty: the first claim wins
            # (req-tap-cares-run-collection-job, "One delivery starts the run"; Issue# 1747 - tap). Whether the execution
            # that claimed it is still alive is not judged here: a run whose task died is
            # abandoned by the mop-up, by age. Nothing was written in this transaction, and
            # neither the misconfiguration, the failure nor the refusal read above is acted on:
            # they are this delivery's, and this delivery is not the run.
            _refuse_second_delivery(collection_job_entity_id, locked.task_started_at)
            return None
        # This delivery holds the row lock on a run that is `running` and unstarted: it is the one
        # that starts the run, so it is the one that may end it. Exactly one of the four writes
        # follows, in this transaction: no other delivery can claim the start between the check
        # above and the write (Codex on PR# 1752 - tap). A run closed here pins no revision.
        if misconfigured is not None:
            _close_misconfigured(run, collector.collector_registry, misconfigured)
        elif start_failure is not None:
            _close_failed_start(run, start_failure)
        elif refusal is not None:
            refusal_summary = _close_refused_import_workers(run, refusal)
        else:
            _write_task_start(collection_job_entity_id, now, snapshot, identity)
    # Raised for the task once the close has committed, from None: the texts are scrubbed and the
    # original exception stays out of the chain.
    if misconfigured is not None:
        raise _MISCONFIGURED(misconfigured) from None
    if start_failure is not None:
        raise CollectionFailed(start_failure) from None
    if refusal is not None:
        # Already recorded on the job, like a configuration refused at start: the start passes it on.
        raise _MISCONFIGURED(refusal_summary) from None
    job.refresh_from_db()
    return _Started(run=run, job=job, collector=collector, cls=cls, snapshot=snapshot)


def _refuse_second_delivery(collection_job_entity_id: str, task_started_at: datetime) -> None:
    """Say that a delivery of a task whose start is already claimed was turned away; write nothing."""
    logger.warning(
        "[0c4f] collection job %s already started at %s in another execution; not run again",
        collection_job_entity_id,
        task_started_at.isoformat(),
    )


def _write_task_start(collection_job_entity_id: str, now: datetime, snapshot: Any, identity: dict[str, Any]) -> None:
    """The task-start write: the start time, the revision the run pins and the code it runs."""
    pinned = (
        {"run_configuration_history_id": snapshot.history_id, "run_configuration_version": snapshot.version}
        if snapshot is not None
        else {}
    )
    _patch_job(collection_job_entity_id, {"task_started_at": now.isoformat(), **pinned, **identity})


def _run_collection_job(
    collector_entity_id: str,
    collection_job_entity_id: str,
    started: _Started,
    *,
    scoped_batch_id: str | None = None,
) -> None:
    """Run the two collector phases under the caller-bound program actor, inside the run's handle.

    Split out from `run_collector` so the actor-binding boundary stays a single
    visible line. This body assumes the `tap_cares.collector` context is already
    bound (see `run_collector`); its CollectionJob writes funnel through
    `_patch_job` and the run's handle, and its GRIFT import through the collector's
    `submit_grift`, all of which inherit that actor from the contextvar. Every ending
    goes through the handle's conditional close; anything that escapes, a shutdown
    included, is closed on the way out (req-tap-cares-run-helper, step 5).
    """
    run, job, collector, cls, snapshot = started.run, started.job, started.collector, started.cls, started.snapshot
    # The one config this run's code receives: the self-test hook and the run both get it
    # (req-tap-cares-runconfig-delivery-1, -self-test-1). None only when the class is not loaded.
    config = (
        CollectorConfig(
            collector_entity_id=collector.entity_id,
            collection_job_entity_id=uuid.UUID(str(collection_job_entity_id)),
            run_configuration_entity_id=snapshot.entity_id,
            run_configuration_history_id=snapshot.history_id,
            run_configuration_version=snapshot.version,
            settings=snapshot.settings,
            secret_ref=snapshot.secret_ref,
            stamp_dimensions=dict(snapshot.stamp_dimensions),
        )
        if snapshot is not None
        else None
    )
    if config is not None and scoped_batch_id:
        # The lifecycle batch was opened at enqueue, before any class was loaded; stamp it now, in
        # place, from the class this worker loaded (req-tap-cares-collector-version-13). Only a
        # verified batch: an unverified payload runs unscoped and stamps nothing.
        from tap_cares.run_record import batch_stamp, stamp_lifecycle_batch

        with _bookkeeping_scope("tap_cares.collector.stamp_lifecycle_batch"):
            if cls is None:  # a snapshot is taken only for a loaded class
                raise RuntimeError("lifecycle stamp without a loaded collector class")
            stamp_lifecycle_batch(scoped_batch_id, batch_stamp(config, cls, collector.collector_registry))

    # ------------------------------------------------------------------
    # Phase 1 — self-test. Default-on gate for every CollectionJob
    # (req-tap-cares-collector-self-test-10). The service entry point owns
    # registry resolution (RUNNER_UNAVAILABLE), exception trapping
    # (SELF_TEST_EXCEPTION), stamping, and the redaction-safe site-ID log;
    # it returns the result, never persists. Local import: services.py
    # imports run_collector, so a module-level import here is circular.
    # ------------------------------------------------------------------
    from tap_cares.services import self_test_collector

    readiness = self_test_collector(collector, config=config)
    self_test_payload = readiness.to_dict()

    if not readiness.runnable:
        # Non-runnable: a core-only ending, no phase-2 work, no GRIFT (req-tap-cares-run-report-10). A
        # class this worker cannot load is `misconfigured`; any other non-runnable self-test is
        # `not_ready`. The self-test detail stays in the typed `self_test` field.
        summary = (readiness.summary or "")[:_SUMMARY_CAP]
        if cls is None:
            reason = FAILURE_MISCONFIGURED
            report = misconfigured_report(
                summary=summary,
                code="RUNNER_UNAVAILABLE",
                message="The collector's class is not loaded in this worker.",
                site="5a7d",
            )
        else:
            reason = FAILURE_NOT_READY
            report = self_test_report(passed=False, summary=summary)
        _core_close(
            run,
            RunStatus.FAILED.value,
            reason=reason,
            report=report,
            # The summary is the component's text, so it is masked like the report beside it and the
            # emitter's failure on the same path (req-tap-cares-run-node-4).
            failure=mask(readiness.summary or ""),
            extra={"self_test": self_test_payload},
        )
        # Re-raise so Django Tasks' own failure machinery sees the failure
        # (req-tap-cares-collector-failure-mode-5). The exception carries
        # only the operator-facing summary — no secret-bearing detail.
        raise CollectorNotReadyError(readiness.summary)

    if job.run_mode == CollectionJobRunMode.SELF_TEST_ONLY:
        # self_test_only: phase 1 passed; a core-only ending `complete` / `complete`, with no
        # collection performed (req-tap-cares-collector-self-test-16, req-tap-cares-run-report-10).
        _core_close(
            run,
            RunStatus.COMPLETE.value,
            reason="",
            report=self_test_report(passed=True, summary="Self-test passed; no collection performed."),
            extra={"self_test": self_test_payload},
        )
        return

    # ------------------------------------------------------------------
    # Phase 2 — collect (full + runnable only). Core builds the run's context and hands it in; the
    # collector reports through it, and core reads the context, never the instance, after `run`
    # returns or raises (req-tap-cares-run-report-2, -3). Construction failures flow through the
    # same close as a raise.
    # ------------------------------------------------------------------
    if config is None or cls is None:  # unreachable: phase 1 fails a run whose class is not loaded
        raise RuntimeError("no run-configuration snapshot was taken for this run")
    ctx = CollectionContext(
        config,
        collector_class=cls,
        registry_key=collector.collector_registry,
        # The job every landed batch's rows are counted on (`results_written`, owner ruling Q78a).
        run=run,
        # Core's own reading of the configuration, not part of what the plugin is handed.
        import_workers=snapshot.import_workers if snapshot is not None else None,
        # The run's authority and budget as the verb will read them: the lifecycle batch's stamp.
        reconcile=_reconcile_stamp(scoped_batch_id),
        on_declare=_persist_declaration(collection_job_entity_id),
        on_progress=run_progress.publisher(collection_job_entity_id),
    )
    # The run's report is the context's: if anything escapes the block (a shutdown, a core error
    # below), the handle seals what the collector recorded and closes the run on the way out.
    run.report = ctx.report
    run_failure: str | None = None
    raised_kind = ""
    try:
        # Every batch the collector's code opens from here is recorded as this collector's, whether
        # it comes from `submit_grift` or from a service call of its own (req-grift-yield rule 1).
        # The key is the one on the Collector node core started, and the configuration the one whose
        # revision core pinned for this run, not anything the context carries.
        # The scope also carries the pinned revision's dimension stamp, read from the config before
        # the collector's code is given it (req-grid-import-grift-run-stamp rule 1).
        from tap_cares.stamp_dimensions import scope_stamp

        with run_write_scope(
            RUN_COLLECTOR,
            collector.collector_registry,
            config.run_configuration_entity_id,
            **scope_stamp(config),
        ):
            cls(config).run(ctx)
    except Exception as exc:
        # Only the scrubbed text leaves the handler; the close happens below, outside it, so an error
        # there cannot chain the collector's exception into the queue's traceback.
        run_failure = safe_exception_text(exc)[:_SUMMARY_CAP]
        raised_kind = str(getattr(exc, "failure_kind", "") or FAILURE_ERROR)
    if run_failure is None and ctx.instance_refusal is not None:
        # A collector that caught confirm_instance's refusal and returned still ends misconfigured, so the
        # close takes the failure path and reconciles nothing by absence (owner rulings IR5, ID6).
        run_failure = ctx.instance_refusal[:_SUMMARY_CAP]
        raised_kind = FAILURE_MISCONFIGURED

    pointers: dict[str, Any] = {}
    # The account the credential reached, where the collector confirmed one, goes on the lifecycle
    # batch: the next run of this series compares against it (req-tap-cares-runconfig-credential-5).
    if run_failure is None and ctx.account_identity is not None and scoped_batch_id:
        from tap_cares.run_record import record_account_identity

        with _bookkeeping_scope("tap_cares.collector.record_account_identity"):
            record_account_identity(scoped_batch_id, ctx.account_identity)
    # The confirmed instance goes on the job: the next run of any configuration naming it compares
    # against it (owner ruling IR5, req-tap-cares-secrets-instance).
    if run_failure is None and ctx.instance is not None:
        kind, name, vendor_id = ctx.instance
        with _bookkeeping_scope("tap_cares.collector.record_instance"):
            _patch_job(
                collection_job_entity_id,
                {"instance_kind": kind, "instance_name": name, "instance_id": vendor_id},
            )
    # The completeness statement lands on the lifecycle batch first, while it is still open, and the
    # candidate record derived from it beside it; on both paths, so a failed run's evidence is kept.
    _record_completeness(scoped_batch_id, ctx, pointers)
    _record_candidates(scoped_batch_id, ctx, collector_entity_id, collection_job_entity_id, pointers)
    if run_failure is not None:
        _failure_summary(ctx.report, run_failure)
        # Link the batches produced before the failure so partial progress stays visible
        # (req-tap-cares-collector-grift-import-6). Best-effort per batch.
        _record_unlinked_claims(ctx.report, _link_produced_batches(job, ctx.produced_batches))
        sealed = seal(ctx.report, raised=True, raised_kind=raised_kind, failure=run_failure, pointers=pointers)
        _close_sealed(run, sealed, self_test_payload)
        # Raise so Django Tasks' own failure machinery sees the failure
        # (req-tap-cares-collector-failure-mode-5), scrubbed and with no chained original.
        raise CollectionFailed(run_failure) from None

    # The reconcile phase and the close are one transaction, and the conclusion is decided before
    # the reconcile, never after it: only a valid `complete` / `complete` seal retires anything
    # (req-tap-cares-run-report-9). A run the mop-up closed first is not completed: the close writes
    # nothing, and the transaction rolls back.
    try:
        sealed = _close_with_reconcile(scoped_batch_id, ctx, job, run, self_test_payload, pointers)
    except _AlreadyClosed:
        logger.warning(
            "[6f2b] collection job %s was closed before its run finished; its reconcile was rolled back",
            collection_job_entity_id,
        )
        return
    if sealed.status != RunStatus.COMPLETE.value:
        # An invalid report or undeclared scopes: the run failed without its code raising.
        raise CollectionFailed(sealed.failure or sealed.conclusion_reason) from None


def _close_sealed(run: RunHandle, sealed: Sealed, self_test_payload: dict[str, Any]) -> bool:
    """Write a sealed report in the run's conditional close (req-tap-cares-run-report-1)."""
    return bool(run.close_sealed(sealed, fields={"self_test": self_test_payload}))


class _ConclusionMoved(Exception):
    """The re-seal after the reconcile phase changed the conclusion; the reconcile is rolled back."""

    def __init__(self, sealed: Sealed) -> None:
        super().__init__(sealed.conclusion)
        self.sealed = sealed


def _close_with_reconcile(
    scoped_batch_id: str | None,
    ctx: CollectionContext,
    job: CollectionJob,
    run: RunHandle,
    self_test_payload: dict[str, Any],
    pointers: dict[str, Any],
) -> Sealed:
    """Seal, reconcile only on a valid complete conclusion, link produced batches and close, in one transaction.

    The seal decides the conclusion first. The reconcile phase may add core diagnostics (its
    edge-authority outcome, or its own refusal), so the report is sealed again before the write; if
    that second seal concluded differently, the reconcile is rolled back and the second seal is
    written without it, so a retirement never stands beside a conclusion that does not license it.
    """
    from django.db import transaction

    collection_job_entity_id = str(run.run_id)
    try:
        with transaction.atomic():
            # Link each produced batch to the job (req-tap-cares-collector-grift-import-6) in the
            # same transaction as the close, so a refused imported claim rides it.
            _record_unlinked_claims(ctx.report, _link_produced_batches(job, ctx.produced_batches))
            decided = seal(ctx.report, pointers=pointers)
            sealed = decided
            if decided.valid and decided.status == RunStatus.COMPLETE.value and decided.conclusion == "complete":
                _reconcile(scoped_batch_id, ctx)
                sealed = seal(ctx.report, pointers=pointers)
                if (sealed.status, sealed.conclusion) != (decided.status, decided.conclusion):
                    raise _ConclusionMoved(sealed)
            if not _close_sealed(run, sealed, self_test_payload):
                raise _AlreadyClosed(collection_job_entity_id)
            return sealed
    except _ConclusionMoved as moved:
        logger.error(
            "[c2f1] collection job %s: the report sealed after the reconcile concluded %s; the reconcile was "
            "rolled back",
            collection_job_entity_id,
            moved.sealed.conclusion,
        )
        with transaction.atomic():
            # The links rolled back with the reconcile; write them again. Any claim that did not link
            # is already a diagnostic of the second seal.
            _link_produced_batches(job, ctx.produced_batches)
            if not _close_sealed(run, moved.sealed, self_test_payload):
                raise _AlreadyClosed(collection_job_entity_id) from None
        return moved.sealed
