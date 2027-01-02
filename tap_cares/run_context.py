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
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from tap_cares.exceptions import GriftRejectedError, ParallelImportRefused
from tap_cares.run_report import RunReport

if TYPE_CHECKING:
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
        # The plugin whose run this is: the scratch directory lives under it (req-tap-plugin-datadir-scratch).
        self._scratch_slug = owner_slug

    # -- per-run scratch (req-tap-plugin-datadir-scratch; owner ruling PS1, 2026-12-07) ---------

    def _scratch_run_id(self) -> Any:
        """The id of the run this context belongs to, or ``None`` for a context with no run behind it."""
        return None

    def _scratch_run_model(self) -> Any:
        """The run type of :meth:`_scratch_run_id`, whose row says whether the run is still running."""
        return None

    def scratch_dir(self) -> Any:
        """This run's private scratch directory, created on first call; core removes it when the run ends.

        TAP-IMPLEMENTS: req-tap-plugin-datadir-scratch@2921fe9dd444/241497ed9373 (surface) — every kind of
            component gets the one call, with no declaration in its manifest.

        Raises ``ScratchUnavailable`` for a context with no run behind it (there is no fallback to the
        system temporary directory) or when an enabled plugin data volume fails its test.
        """
        from tap_plugins.datadir import ScratchUnavailable, run_scratch_dir

        run_id = self._scratch_run_id()
        model = self._scratch_run_model()
        if run_id is None or model is None or not self._scratch_slug:
            raise ScratchUnavailable(
                f"a {type(self).__name__} with no run behind it has no scratch directory; scratch belongs to a run"
            )
        # A run that is over has no scratch: a context kept past its run's close (an emitter that caught
        # the exception its close raised, say) must not recreate what the close removed (PR #1857 review,
        # Codex 3). Read from the run's own row, as RunHandle's count helpers read it.
        from tap_cares.runs import RunStatus
        from tap_plugins.datadir import remove_run_scratch

        status = self._scratch_run_status(model, run_id)
        if status != RunStatus.RUNNING.value:
            raise ScratchUnavailable(f"run {run_id} is {status or 'missing'}, not running; its scratch is gone")
        path = run_scratch_dir(self._scratch_slug, run_id)
        # Checked again once the directory exists: a close or an abandon that committed between the first
        # read and the mkdir has already removed the run's scratch, so what was just made is removed here
        # rather than left for the sweep (tap#1859, from the #1857 review).
        status = self._scratch_run_status(model, run_id)
        if status != RunStatus.RUNNING.value:
            remove_run_scratch(run_id)
            raise ScratchUnavailable(f"run {run_id} ended while its scratch was being made; it is removed again")
        return path

    @staticmethod
    def _scratch_run_status(model: Any, run_id: Any) -> Any:
        """The run's status as its own row records it now, or ``None`` when there is no such row."""
        return model.objects.filter(entity_id=run_id).values_list("status", flat=True).first()

    def scratch_env(self) -> dict[str, str]:
        """The environment for a child process or library: HOME, TMPDIR and the XDG homes inside this run's scratch.

        TAP-IMPLEMENTS: req-tap-plugin-datadir-scratch-env@9bbd8e249ff8/843ccaacfcf4 (surface) — a tool's home and
            caches die with the run instead of piling up in the container's writable layer.
        """
        from tap_plugins.datadir import scratch_env

        return scratch_env(self.scratch_dir())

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
        reconcile: Mapping[str, Any] | None = None,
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
        # The run's reconcile configuration as core read it from the run's lifecycle batch (the
        # stamp the reconcile verb reads). Held privately and shown through two read-only
        # properties: a collector learns the run's authority and budget and can set neither.
        self._reconcile_authority = bool(reconcile.get("authority") is True) if reconcile is not None else False
        self._reconcile_budget = int(reconcile.get("budget") or 0) if reconcile is not None else 0
        self._collector_class = collector_class
        self._registry_key = registry_key
        self._stamp_arguments: dict[str, dict[str, str]] | None = None
        # One (batch_entity_id, disposition) pair per batch this run produced (req-tap-cares-collector-grift-import-5).
        self.produced_batches: list[tuple[str, str]] = []
        # The completeness surfaces this run stated, and whether it said anything about surfaces
        # (req-grid-reconcile-evidence: "recorded zero surfaces" and "recorded nothing" differ).
        self.surfaces: list[dict[str, Any]] = []
        self.surfaces_declared: bool = False
        # The account the run's credential reached, once `confirm_account` accepted it.
        self.account_identity: str | None = None
        # The instance this run reached, once `confirm_instance` accepted it: (kind, instance_name, vendor id).
        self.instance: tuple[str, str, str] | None = None
        # Set when confirm_instance refused the run: every later GRIFT import is refused too, so a collector
        # that catches the exception still writes nothing (owner ruling IR5).
        self._instance_refusal: str | None = None

    def _scratch_run_id(self) -> Any:
        return self._run.run_id if self._run is not None else None

    def _scratch_run_model(self) -> Any:
        return self._run.run_type if self._run is not None else None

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

    @property
    def instance_refusal(self) -> str | None:
        """The summary confirm_instance refused this run with, or None: core ends such a run misconfigured
        even when the collector caught the exception (owner rulings IR5, ID6)."""
        return self._instance_refusal

    def confirm_instance(self, vendor_id: str) -> None:
        """Say which install of the vendor this run reached, by the id the vendor reports for it (IR5).

        Call it before submitting any GRIFT. The instance is the run envelope's ``instance_name`` (its kind's
        ``x-tap-instance`` name field). Owner ruling ID6 (a): any id other than the one the instance's records
        hold (its acknowledgement, and the latest run of every configuration naming it) raises
        `InstanceIdMismatchError`; the run ends misconfigured before any batch, and every later GRIFT import
        of this run is refused too. Another instance name recording the same id is a warning on the report.
        """
        from tap_cares.instance_identity import (
            DUPLICATE_ID_CODE,
            MISCONFIGURED,
            InstanceIdMismatchError,
            check_instance_id,
            mismatch_message,
            outcome,
            run_envelope_instance,
        )

        vendor_id = str(vendor_id)
        if not vendor_id:
            raise ValueError("confirm_instance needs the id the vendor reported for its install")
        if self.produced_batches:
            raise ValueError("confirm_instance must be called before any GRIFT is submitted (owner ruling IR5)")
        kind, name = run_envelope_instance(self.config.secret_ref)
        check = check_instance_id(kind, name, vendor_id, self.config.run_configuration_entity_id)
        if outcome(check) == MISCONFIGURED:
            self._instance_refusal = mismatch_message(kind, name, vendor_id, check)
            raise InstanceIdMismatchError(self._instance_refusal)
        if check.shared_with:
            self.report.core(
                "warn",
                "c4e2",
                DUPLICATE_ID_CODE,
                f"{kind} instance {name!r} reports id {vendor_id!r}, which runs of {', '.join(map(repr, check.shared_with))} "
                "also recorded: two names may be one install (owner ruling IR5)",
            )
        self.instance = (kind, name, vendor_id)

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

    @property
    def reconcile_authority(self) -> bool:
        """Whether this run may retire: the collector's switch and its configuration's are both on.

        TAP-IMPLEMENTS: req-tap-cares-runconfig-reconcile@eff48e867547/db705247d8c2 (surface) — the collector context shows
            the run's effective authority and its budget, read-only, from the stamp the verb reads.

        The same value the reconcile verb reads for this run, from the run's lifecycle batch. A
        collector that withdraws or probes on its own evidence gates that work on this and never
        reads either switch from a node. Read-only: assigning to it raises, and nothing a
        collector does changes what the verb reads. False for a context with no run behind it.
        """
        return self._reconcile_authority

    @property
    def reconcile_budget(self) -> int:
        """This run's reconcile budget: its configuration's ``reconcile_budget``.

        The budget bounds each spender separately: the verb hands at most this many candidates
        to falsifiers, and a collector that probes on its own spends at most this many probes.
        Core keeps no shared count between the two. 0 probes nothing. Read-only, as
        ``reconcile_authority`` is; 0 for a context with no run behind it.
        """
        return self._reconcile_budget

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

    def _count_landing(self, batch_entity_id: str, rows: int) -> None:
        """The import's `on_landing`: raise the job's `results_written`, as core and not as the collector.

        The count is core's record of the run, in the lifecycle batch core opened as the collector
        actor; the import that triggers it runs inside the run's write scope, so the count steps out
        of it (a run's record is written under its lifecycle batch's identity).
        """
        from tap_grid.write_identity import outside_run_scope

        run = self._run
        if run is None:
            raise RuntimeError("a context with no job counts no landing; it passes no on_landing at all")
        with outside_run_scope():
            run.count_landing(batch_entity_id, rows)

    def _scope_stamp(self) -> dict[str, dict[str, str]]:
        """The run's stamp arguments for its write scope, read once per context."""
        if self._stamp_arguments is None:
            from tap_cares.stamp_dimensions import scope_stamp

            self._stamp_arguments = scope_stamp(self.config)
        return self._stamp_arguments

    def import_grift(self, document: Any, *, dangling_edge_mode: str) -> Any:
        """Import one document as this run's result and account its batches; never raises on rejection.

        The one import `submit_grift` and `submit_grift_batches` both go through, so a phase
        submitted one document at a time and a phase submitted in one call leave the same report,
        batches and stamps (req-tap-cares-collector-parallel rule 10).
        """
        from tap_cares.run_record import batch_stamp, stamp_document
        from tap_grid.grift import collector_derivation_scope, grift_import
        from tap_grid.write_identity import RUN_COLLECTOR, run_write_scope

        if self._instance_refusal is not None:
            from tap_cares.instance_identity import InstanceIdMismatchError

            raise InstanceIdMismatchError(self._instance_refusal)

        stamp = batch_stamp(self.config, self._collector_class, self._registry_key)
        if self.account_identity is not None:
            stamp["run_configuration"]["account_identity"] = self.account_identity
        if self.instance is not None:
            kind, name, vendor_id = self.instance
            stamp["run_configuration"]["instance"] = {"kind": kind, "name": name, "id": vendor_id}
        document = stamp_document(document, stamp)

        # The batch this import opens is recorded as this collector's (req-grift-yield rule 1). The
        # runner already holds the scope around the whole run; entering it here too covers a context
        # used outside the runner. The context offers no method for it. A context built with no
        # registry key (a test's bare context) names no collector, and its import is the acting user's.
        identity_scope = (
            run_write_scope(
                RUN_COLLECTOR,
                self._registry_key,
                self.config.run_configuration_entity_id,
                # The runner's scope already holds the pinned stamp, and a different one is refused
                # there. Stating it here covers a context used outside the runner, a parallel
                # import's worker included, which rebuilds the config from its dict.
                **self._scope_stamp(),
            )
            if self._registry_key
            else contextlib.nullcontext()
        )
        with collector_derivation_scope(), identity_scope:
            result = grift_import(  # TAP-AUTHZ-COV: grift_import self-authorizes grid.import_grift; runs as bound tap_cares.collector
                document,
                dangling_edge_mode=dangling_edge_mode,  # type: ignore[arg-type]
                # Each landed batch raises the job's `results_written` by its rows in the batch's own
                # transaction, so the count commits with it (Q78a); a test's bare context has no job.
                on_landing=self._count_landing if self._run is not None else None,
                # A `RunMinted` node is stamped with the job's id, and one naming any other is refused
                # with its whole document (req-tap-cares-run-id-11); a test's bare context has no job.
                after_upgrade=self._run.stamp if self._run is not None else None,
            )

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

        # What the configuration's dimension stamp replaced, and which dropped keys stayed
        # (req-tap-cares-runconfig-stamp-dimensions-11, -12).
        from tap_cares.stamp_dimensions import report_stamp_issues

        report_stamp_issues(self.report, result)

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
        raise GriftRejectedError(message, outcomes=outcomes)
