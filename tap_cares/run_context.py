"""The run context core hands a component: `run(self, ctx)` and `emit(self, ctx)` (req-tap-cares-run-report).

The context is core's object and lives in core's frame, not on the component's instance, so a run
that raises still leaves core holding everything it recorded (req-tap-cares-run-report-3). Every fact
core needs at the close lives here: the report the component builds (`ctx.report`), and for a
collector the batches it produced, its completeness surfaces and the account it confirmed. After
`run` / `emit` returns or raises, core reads the context and never the instance
(req-tap-cares-run-report-2).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from tap_cares.exceptions import GriftRejectedError
from tap_cares.run_report import RunReport

if TYPE_CHECKING:
    from tap_cares.collectors.config import CollectorConfig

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


class CollectionContext(RunContext):
    """A collector run's context: the report, GRIFT submission, completeness surfaces and account."""

    def __init__(
        self,
        config: CollectorConfig,
        *,
        collector_class: type,
        registry_key: str,
        on_declare: Callable[[list[dict[str, str]]], None] | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        super().__init__(
            owner_slug=registry_key.split(":", 1)[0] if registry_key else "",
            on_declare=on_declare,
            on_progress=on_progress,
        )
        self.config = config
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

    # -- write identity (req-grift-yield rule 1) -------------------------------

    def write_identity_scope(self) -> Any:
        """The scope in which a batch this run opens is recorded as this collector's.

        Entered around each GRIFT import and nowhere else: rule 1 names a collector write as a batch
        the run imports through `submit_grift`, and any other write the run makes is the acting
        user's. A context built with no registry key (a test's bare context) has no collector to
        name, and its import is the acting user's too.
        """
        import contextlib

        from tap_grid.write_identity import collector_write_scope

        if not self._registry_key:
            return contextlib.nullcontext()
        return collector_write_scope(self._registry_key)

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
        from tap_cares.run_record import batch_stamp, stamp_document
        from tap_grid.grift import collector_derivation_scope, grift_import

        stamp = batch_stamp(self.config, self._collector_class, self._registry_key)
        if self.account_identity is not None:
            stamp["run_configuration"]["account_identity"] = self.account_identity
        document = stamp_document(document, stamp)

        with collector_derivation_scope(), self.write_identity_scope():
            result = grift_import(  # TAP-AUTHZ-COV: grift_import self-authorizes grid.import_grift; runs as bound tap_cares.collector
                document,
                dangling_edge_mode=dangling_edge_mode,  # type: ignore[arg-type]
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

        if result.errors and on_rejection == "abort":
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
            raise GriftRejectedError(message)

        return result
