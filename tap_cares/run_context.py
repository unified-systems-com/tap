"""The run context core hands a component: `run(self, ctx)` and `emit(self, ctx)` (req-tap-cares-run-report).

The context is core's object and lives in core's frame, not on the component's instance, so a run
that raises still leaves core holding everything it recorded (req-tap-cares-run-report-3). Every fact
core needs at the close lives here: the report the component builds (`ctx.report`), and for a
collector the batches it produced, its completeness surfaces and the account it confirmed. After
`run` / `emit` returns or raises, core reads the context and never the instance
(req-tap-cares-run-report-2).
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from tap_cares.exceptions import GriftRejectedError, ParallelImportRefused
from tap_cares.run_report import RunReport

if TYPE_CHECKING:
    from concurrent.futures import ProcessPoolExecutor

    from tap_cares.collectors.config import CollectorConfig
    from tap_cares.parallel_import import GriftBatchOutcomes
    from tap_cares.run_lifecycle import RunHandle

# Call-site tokens (minted via scripts/log-site-id; unique within this file).
_SITE_GRIFT_REJECTED = "4613"
_SITE_GRIFT_EDGES_SKIPPED = "7381"
_SITE_EDGE_AUTHORITY = "a19a"
#: How many skipped edges a diagnostic lists by event id; the count is always exact.
_SKIPS_RECORDED = 100
#: How many authority claims a diagnostic lists; the counts are always exact.
_CLAIMS_RECORDED = 100


@dataclass(frozen=True, slots=True)
class ImportDescriptor:
    """What a worker process needs to import one document as the run would (rule 8).

    Built by core from the run's own context, and plain data, so it crosses a process boundary.
    The worker entry point takes this and the document, and nothing else: no component and no
    live object of the run goes with it.

    Each kind of context builds its own (``RunContext.import_descriptor``), and the descriptor
    itself says how one document is imported as that kind (``import_one``). The worker knows no
    kind: it binds the actor and calls ``import_one``. This one is a collector run's.
    """

    #: The primary key of the actor the run is bound to. The worker loads it and binds it again.
    actor_id: Any
    #: The component's registry key, which names the write scope. Empty names none.
    registry_key: str
    #: Whether the import keeps a document's derived dimension values (the derivation scope).
    derivation_trusted: bool
    #: The batch stamp core puts on every batch of the run.
    stamp: dict[str, Any]
    #: Every value the run's own process masks: the secrets it has loaded and the run's own
    #: redaction values. A worker is a new process whose masker holds none of them, so it masks
    #: each before it imports, and its log lines are scrubbed as the run's are.
    redact_values: tuple[str, ...] = ()
    #: The batch scope the run's own process is bound to while it runs (its lifecycle batch, or the
    #: label a bare context's caller stated): the worker binds the same, so a write the import
    #: makes beside its own batch, such as the count on the job's row, joins the batch it would
    #: join in the run's process and never mints an unlabelled one.
    scope_batch_id: str | None = None
    scope_batch_name: str | None = None
    scope_batch_description: str | None = None
    #: The run's job, by id: the row whose `results_written` each batch this descriptor imports
    #: raises, in the batch's own transaction, wherever it commits. None for a context that is
    #: no run, which counts nothing. Only the id crosses: the worker holds no handle of the run.
    job_id: Any = None

    def import_one(self, document: Any, *, dangling_edge_mode: str) -> Any:
        """Import one document as a collector run: its stamp, inside its write and derivation scopes."""
        return import_under_run_scopes(
            document,
            stamp=self.stamp,
            registry_key=self.registry_key,
            dangling_edge_mode=dangling_edge_mode,
            on_landing=self._count_landing if self.job_id is not None else None,
        )

    def _count_landing(self, batch_entity_id: str, rows: int) -> None:
        """`grift_import`'s `on_landing` in a worker: the run's own counter, reached by the job's id."""
        from tap_cares.models import CollectionJob
        from tap_cares.run_lifecycle import count_rows_written

        count_rows_written(CollectionJob, self.job_id, rows)


def import_under_run_scopes(
    document: Any,
    *,
    stamp: dict[str, Any],
    registry_key: str,
    dangling_edge_mode: str,
    on_landing: Callable[[str, int], None] | None,
) -> Any:
    """Stamp one document and import it inside a collector run's write and derivation scopes.

    The one function that enters the scopes for an import. ``submit_grift`` calls it in the run's
    own process and a worker process calls it for ``submit_grift_batches``, so the guards that pin
    who may enter them keep one caller (req-tap-cares-collector-parallel rule 8). It records
    nothing on a context: the accounting is the run's own, in its own process.
    """
    from tap_cares.run_record import stamp_document
    from tap_grid.grift import collector_derivation_scope, grift_import
    from tap_grid.write_identity import collector_write_scope

    document = stamp_document(document, stamp)
    # The batch this import opens is recorded as this collector's (req-grift-yield rule 1). The
    # runner already holds the scope around the whole run; entering it here too covers a context
    # used outside the runner, and a worker process, which inherits nothing. A context built with
    # no registry key (a test's bare context) names no collector, and its import is the acting user's.
    identity_scope = collector_write_scope(registry_key) if registry_key else contextlib.nullcontext()
    with collector_derivation_scope(), identity_scope:
        return grift_import(  # TAP-AUTHZ-COV: grift_import self-authorizes grid.import_grift; runs as bound tap_cares.collector
            document,
            dangling_edge_mode=dangling_edge_mode,  # type: ignore[arg-type]
            # Each landed batch raises the job's `results_written` by its rows in the batch's own
            # transaction, so the count commits with it (Q78a). Stated by both callers; None only
            # for a context with no job row behind it, which counts nothing.
            on_landing=on_landing,
        )


class RunContext:
    """What every component's run is given: the report it builds."""

    def __init__(
        self,
        *,
        owner_slug: str = "",
        on_declare: Callable[[list[dict[str, str]]], None] | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        redact_values: Iterable[Any] = (),
    ) -> None:
        self.report = RunReport(
            owner_slug=owner_slug, on_declare=on_declare, on_progress=on_progress, redact_values=redact_values
        )

    # -- a phase of independent documents (req-tap-cares-collector-parallel) ---

    def submit_grift_batches(
        self,
        documents: Iterable[Any],
        *,
        on_rejection: str,
        dangling_edge_mode: str = "strict",
    ) -> GriftBatchOutcomes:
        """Import a phase of independent single-batch GRIFT documents; one outcome each, in input order.

        The component declares the documents independent: none refers to another of the same
        call, and no two write the same object. Core does not check that and never splits a
        document; ordered or dependent work is separate calls. ``documents`` is read lazily, one
        document at a time, so a generator that fetches or builds as it goes holds only what is
        in flight.

        ``on_rejection`` has no default. ``"return"`` gives every document its outcome and the
        caller reads them; ``"abort"`` stops at the first rejected document, takes no more from
        the iterable, and raises :class:`GriftRejectedError` carrying the outcomes so far.

        A later phase (a seal, a watermark) is gated on ``outcomes.all_landed``, never on a count.

        It lives on the shared context so every kind of component that imports gets the one call.
        A context whose kind imports no GRIFT refuses it.
        """
        from tap_cares import parallel_import

        return parallel_import.submit(self, documents, on_rejection=on_rejection, dangling_edge_mode=dangling_edge_mode)

    def declared_import_workers(self) -> int:
        """How many workers this run's configuration declares for the call; refuses when it cannot say."""
        raise ParallelImportRefused(f"a {type(self).__name__} imports no GRIFT, so it has no phase to submit")

    def import_grift(self, document: Any, *, dangling_edge_mode: str) -> Any:
        """Import one document as this run's result and account it on the context; never raises on rejection."""
        raise ParallelImportRefused(f"a {type(self).__name__} imports no GRIFT")

    def reject_grift(self, result: Any, *, outcomes: GriftBatchOutcomes | None = None) -> None:
        """Record a rejected import on the report and raise :class:`GriftRejectedError`."""
        raise ParallelImportRefused(f"a {type(self).__name__} imports no GRIFT")

    def record_rejection(self, result: Any) -> str:
        """Record a rejected import on the report, and return the message; raises nothing for it."""
        raise ParallelImportRefused(f"a {type(self).__name__} imports no GRIFT")

    def import_descriptor(self) -> ImportDescriptor:
        """What a worker process needs to import a document as this run (rule 8)."""
        raise ParallelImportRefused(f"a {type(self).__name__} imports no GRIFT")

    def import_job_id(self) -> Any:
        """The run's job, for the count admission took (rule 20). None: this context is no run with one."""
        return None

    def account_grift(self, result: Any) -> Any:
        """Account one import's result on the context, as the run's own process does after it."""
        raise ParallelImportRefused(f"a {type(self).__name__} imports no GRIFT")

    def import_pool(self, workers: int) -> ProcessPoolExecutor:
        """The run's worker pool, started on first use (rule 7)."""
        raise ParallelImportRefused(f"a {type(self).__name__} imports no GRIFT")

    def discard_import_pool(self) -> None:
        """Forget a pool a worker death broke, so the next call starts a fresh one (Q148a)."""

    def close_import_pool(self) -> None:
        """End the run's worker pool, if it started one. Core calls it when the run's code returns."""


class CollectionContext(RunContext):
    """A collector run's context: the report, GRIFT submission, completeness surfaces and account."""

    def __init__(
        self,
        config: CollectorConfig,
        *,
        collector_class: type,
        registry_key: str,
        run: RunHandle | None,
        import_workers: int | None = None,
        on_declare: Callable[[list[dict[str, str]]], None] | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        super().__init__(
            owner_slug=registry_key.split(":", 1)[0] if registry_key else "",
            on_declare=on_declare,
            on_progress=on_progress,
        )
        self.config = config
        # The run whose `results_written` every batch this context lands raises, inside the batch's
        # own transaction (owner ruling 2026-12-05, Q78a): the `CollectionJob` the runner opened.
        # Stated by every caller; None only for a context with no job row behind it (a test's bare
        # context), which counts nothing.
        self._run = run
        # The run configuration's declared import workers, read by core at run start. It is not on
        # `config`: that is what the plugin's code is handed, and its shape is the plugin's contract.
        self._import_workers = import_workers
        # The run's worker processes, started by its first call that needs them and ended with
        # the run (rule 7). None until then, and again after a worker death broke the pool.
        self._import_pool: ProcessPoolExecutor | None = None
        self._collector_class = collector_class
        self._registry_key = registry_key
        # One (batch_entity_id, disposition) pair per batch this run produced (req-tap-cares-collector-grift-import-5).
        self.produced_batches: list[tuple[str, str]] = []
        # The completeness surfaces this run stated, and whether it said anything about surfaces
        # (req-grid-reconcile-evidence: "recorded zero surfaces" and "recorded nothing" differ).
        self.surfaces: list[dict[str, Any]] = []
        self.surfaces_declared: bool = False
        # The account the run's credential reached, once `confirm_account` accepted it.
        self.account_identity: str | None = None

    # -- completeness (req-grid-reconcile-evidence) ---------------------------

    def record_surface(self, **surface: Any) -> None:
        """Accumulate what this run can say about one listing surface it read.

        The keyword arguments are the authored fields of one surface statement, as described in
        ``tap_grid/schemas/completeness.schema.json``; ``applied`` and ``reconcilable`` are derived
        at the close. Nothing is validated here: a bad surface is refused when core records the
        statement, and that refusal is visible in the report's pointers.
        """
        self.surfaces_declared = True
        self.surfaces.append(dict(surface))

    def declare_no_surfaces(self) -> None:
        """Say, on the record, that this run read no listing surface at all."""
        self.surfaces_declared = True

    # -- account (req-tap-cares-runconfig-credential-5, -6) -------------------

    def confirm_account(self, identity: str) -> None:
        """Say which account this run's credential reached; refuse a run that reached another.

        Call it before submitting any GRIFT. It raises `AccountMismatchError` (the run ends
        misconfigured, before any batch) when the identity differs from the one this
        configuration's previous run recorded; otherwise every batch this run writes records it.
        """
        from tap_cares.run_record import AccountMismatchError, previous_account_identity

        identity = str(identity)
        if not identity:
            raise ValueError("confirm_account needs the account identity the vendor reported")
        previous = previous_account_identity(self.config)
        if previous is not None and previous != identity:
            raise AccountMismatchError(
                f"misconfigured: this run's credential reached account {identity!r}, and the configuration's "
                f"previous run observed {previous!r}; a different account is a different secret_ref "
                "(req-tap-cares-runconfig-credential-5)"
            )
        self.account_identity = identity

    # -- GRIFT (req-tap-cares-collector-grift-import) -------------------------

    def submit_grift(
        self,
        document: dict[str, Any] | str | bytes,
        *,
        dangling_edge_mode: str = "strict",
        on_rejection: str = "abort",
    ) -> Any:
        """Import a GRIFT document as this run's result, and account its batches on the context.

        Wraps `tap_grid.grift.grift_import`. Each imported or skipped batch is recorded on the
        context, and core links it to the job with a `PRODUCED_BATCH` edge at the close.

        Rejection contract (`req-tap-cares-collector-grift-import-9..13`): a batch rejected before it
        runs is in neither ``imported_batches`` nor ``skipped_batches``; one rejected while it runs
        keeps an ``imported_batches`` entry with ``landed`` false, which is never claimed. An
        ``on_rejection="return"`` caller reading the result should check ``landed``. With ``on_rejection="abort"`` (the
        default) a non-empty ``result.errors`` records a ``GRIFT_BATCH_REJECTED`` error diagnostic and
        raises :class:`GriftRejectedError`; with ``"return"`` the caller owns ``result.errors``.

        The run executes as the bound ``tap_cares.collector`` program actor; `grift_import` resolves
        it from the caller context and self-authorizes ``grid.import_grift``.
        """
        result = self.import_grift(document, dangling_edge_mode=dangling_edge_mode)
        if result.errors and on_rejection == "abort":
            self.reject_grift(result)
        return result

    def declared_import_workers(self) -> int:
        """The workers this run's configuration declares (req-tap-cares-collector-parallel rule 11).

        Refuses where the component does not declare ``PARALLEL_IMPORT = True``, and where the
        configuration declares no ``import_workers``: nothing defaults either.
        """
        if getattr(self._collector_class, "PARALLEL_IMPORT", False) is not True:
            raise ParallelImportRefused(
                f"{self._collector_class.__name__} does not declare PARALLEL_IMPORT = True, so it may not call "
                "submit_grift_batches (req-tap-cares-collector-parallel rule 11)"
            )
        workers = self._import_workers
        if workers is None:
            raise ParallelImportRefused(
                "this run's configuration declares no import_workers; set it (1 imports in the run's own "
                "process) before a run submits a phase (req-tap-cares-collector-parallel rule 11)"
            )
        return int(workers)

    def import_grift(self, document: Any, *, dangling_edge_mode: str) -> Any:
        """Import one document as this run's result and account its batches; never raises on rejection.

        The one import `submit_grift` and `submit_grift_batches` both go through, so a phase
        submitted one document at a time and a phase submitted in one call leave the same report,
        batches and stamps (req-tap-cares-collector-parallel rule 10).
        """
        return self.account_grift(
            import_under_run_scopes(
                document,
                stamp=self._batch_stamp(),
                registry_key=self._registry_key,
                dangling_edge_mode=dangling_edge_mode,
                on_landing=self._run.count_landing if self._run is not None else None,
            )
        )

    def _batch_stamp(self) -> dict[str, Any]:
        """The stamp every batch of this run carries, with the account the run confirmed."""
        from tap_cares.run_record import batch_stamp

        stamp = batch_stamp(self.config, self._collector_class, self._registry_key)
        if self.account_identity is not None:
            stamp["run_configuration"]["account_identity"] = self.account_identity
        return stamp

    def import_descriptor(self) -> ImportDescriptor:
        """The run's actor, scopes, stamp and redaction values, as plain data for a worker (rule 8)."""
        from tap_grid.caller_context import get_caller_context

        caller = get_caller_context()
        actor = caller.user if caller is not None else None
        if actor is None or actor.pk is None:
            raise ParallelImportRefused(
                "this run is bound to no actor, so a worker process has nothing to import as "
                "(req-tap-cares-collector-parallel rule 8)"
            )
        from tap.secret_masker import masked_values

        # What this process masks, so the worker masks the same: its masker starts empty.
        redact = masked_values() | {value for value in self.report.redact_values if isinstance(value, str) and value}
        return ImportDescriptor(
            actor_id=actor.pk,
            registry_key=self._registry_key,
            derivation_trusted=True,
            stamp=self._batch_stamp(),
            redact_values=tuple(sorted(redact)),
            scope_batch_id=caller.batch_id if caller is not None else None,
            scope_batch_name=caller.batch_name if caller is not None else None,
            scope_batch_description=caller.batch_description if caller is not None else None,
            job_id=self.import_job_id(),
        )

    def import_job_id(self) -> Any:
        """The collection job this context's run is: the run core built it with, by id.

        None for a context built with ``run=None``, which is how a context says it is no run (the
        keyword has no default, so it is always stated). Such a context starts workers under the
        instance's checks only, and nothing it imports is counted on a job.
        """
        return self._run.run_id if self._run is not None else None

    def import_pool(self, workers: int) -> ProcessPoolExecutor:
        """The run's worker pool: started by the first call that needs it, reused by the rest (rule 7)."""
        if self._import_pool is None:
            from tap_cares.parallel_import import start_import_workers

            self._import_pool = start_import_workers(workers)
        return self._import_pool

    def discard_import_pool(self) -> None:
        """Forget a pool a worker death broke; the run's next call starts a fresh one (Q148a)."""
        pool, self._import_pool = self._import_pool, None
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=True)

    def close_import_pool(self) -> None:
        """End the run's worker processes. A call returns only when nothing is in flight, so none is."""
        self.discard_import_pool()

    def account_grift(self, result: Any) -> Any:
        """Account one import's result on this context: its batches and the diagnostics it earns.

        Always in the run's own process, after the import, whichever process ran it. For a phase
        on worker processes core calls it once per document in input order, so the report does
        not depend on which import finished first (req-tap-cares-collector-parallel rule 4).
        """
        # Only a batch that landed is claimed: a batch the import executed and rolled back keeps an
        # entry in `imported_batches` for reporting, but nothing of it exists to link to
        # (req-tap-cares-collector-grift-import-5; tenable job 28, 2026-12-03).
        self.produced_batches.extend(
            (str(b.batch_entity_id), "imported") for b in result.imported_batches if b.landed
        )
        self.produced_batches.extend((str(b.batch_entity_id), "skipped") for b in result.skipped_batches)

        # Edges a permissive import declined to write: each is a `skip` BatchEvent of its batch, and the
        # report names them by event id (req-grid-import-grift-edge-endpoints-8).
        skips = [skip for b in result.imported_batches if b.landed for skip in b.skips]
        if skips:
            self.report.core(
                "warn",
                _SITE_GRIFT_EDGES_SKIPPED,
                "GRIFT_EDGES_SKIPPED",
                f"{len(skips)} edge(s) were not written because an endpoint did not resolve; each is recorded as "
                "a skip event of its batch.",
                message_data={
                    "count": len(skips),
                    "skips": [
                        {
                            "event_id": s["event_id"],
                            "edge_entity_id": s["edge_entity_id"],
                            "edge_type": s["edge_type"],
                            "unresolved": s["unresolved"],
                        }
                        for s in skips[:_SKIPS_RECORDED]
                    ],
                },
            )

        # Authority claims are a dry run: the report counts what they would remove
        # (req-grid-reconcile-edge-authority-7).
        claims = [claim for b in result.imported_batches for claim in b.authority]
        if claims:
            proposed = sum(c["proposed"] for c in claims)
            stale = sum(c["rejected_stale"] for c in claims)
            not_claimed = sum(1 for c in claims if c["outcome"] == "not_claimed")
            self.report.core(
                "info",
                _SITE_EDGE_AUTHORITY,
                "EDGE_AUTHORITY_PROPOSED",
                f"{len(claims)} authority claim(s) would remove {proposed} edge(s); {stale} proposal(s) were "
                f"rejected as stale and {not_claimed} claim(s) proposed nothing. Dry-run: no edge was removed.",
                message_data={
                    "claims": len(claims),
                    "proposed": proposed,
                    "rejected_stale": stale,
                    "not_claimed": not_claimed,
                    "claim_records": [
                        {
                            "event_id": c["event_id"],
                            "edge_type": c["edge_type"],
                            "anchor_entity_id": c["anchor_entity_id"],
                            "direction": c["direction"],
                            "read": c["read"],
                            "outcome": c["outcome"],
                            "reason": c["reason"],
                            "proposed": c["proposed"],
                            "rejected_stale": c["rejected_stale"],
                        }
                        for c in claims[:_CLAIMS_RECORDED]
                    ],
                },
            )

        return result

    def reject_grift(self, result: Any, *, outcomes: GriftBatchOutcomes | None = None) -> None:
        """Record ``GRIFT_BATCH_REJECTED`` for a rejected import and raise :class:`GriftRejectedError`."""
        raise GriftRejectedError(self.record_rejection(result), outcomes=outcomes)

    def record_rejection(self, result: Any) -> str:
        """Record ``GRIFT_BATCH_REJECTED`` for a rejected import, and return its message."""
        issues = "; ".join(
            f"{getattr(i, 'code', '?')}: {getattr(i, 'message', '')}"
            f" [{getattr(i, 'entity_type', None) or '?'} at {getattr(i, 'path', None) or '?'}]"
            for i in result.errors[:5]
        )
        message = f"GRIFT import rejected the batch with {len(result.errors)} error(s); nothing landed: {issues}"
        self.report.core(
            "error",
            _SITE_GRIFT_REJECTED,
            "GRIFT_BATCH_REJECTED",
            message,
            message_data={"error_count": len(result.errors), "batches_imported": result.counts.batches_imported},
        )
        return message
