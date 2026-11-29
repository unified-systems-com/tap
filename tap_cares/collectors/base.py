"""CollectorBase — abstract base class for tap_cares collector implementations.

req-tap-cares-collector-module-class, req-tap-cares-collector-job-sole-writer,
req-tap-cares-collector-failure-mode (spec-tap-cares-collector.md).

Concrete collector classes register with `collector_registry` via
`tap_cares.registry.register_collector`. The runtime resolves the registered
class, builds a CollectorConfig, instantiates with that config, and calls
run().

#### The accumulator pattern

Collector instances carry three accumulator attributes — `self.results`,
`self._produced_batches`, `self.summary` — that the collector mutates
during `run()` via helper methods (`record_info` / `record_warn` /
`record_error` / `submit_grift`). The accumulators live entirely in memory
during the run. After `run()` returns or raises, the `run_collector` task
body persists `summary` + `results` + `self_test` to `CollectionJob` in a
single terminal patch and creates one `CollectionJob --PRODUCED_BATCH-->
Batch` edge per produced batch (`req-tap-cares-collector-grift-import-6`).

This is the structural fix for the v0-pre-refactor multi-writer / staleness
pattern. The task body is the sole writer to CollectionJob; collector code
never sees a CollectionJob handle and cannot write to the database except
through `self.submit_grift(...)` (which writes Batch + node + edge rows
through `grift_import`, never the CollectionJob row).

#### The summary field

`self.summary` is the at-a-glance one-line description of what happened on
this run — success or failure. Collectors set it when they have something
to say (e.g. "Imported 46 indicators (rev_pin v0.1.4)" on success;
"Upstream returned malformed JSON" on failure). The task body writes
`self.summary` verbatim to `CollectionJob.summary` at terminal state.

When a collector fails without setting `self.summary`, the task body
derives a count-based fallback from `self.results["error"]`
("Failed with N error(s)"), and ultimately falls back to the exception's
class and message. See `req-tap-cares-collector-failure-mode`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, ClassVar

from tap.jsonfiles import jsonschema_validate, load_schema
from tap_cares.collectors.config import CollectorConfig
from tap_cares.collectors.readiness import (
    LIVE_CHECK_TIMEOUT_SECONDS,
    SELF_TEST_DEADLINE_SECONDS,
    CollectorSelfTestResult,
    check_pass,
)
from tap_cares.exceptions import GriftRejectedError

# record_* call-site token (minted via scripts/log-site-id; unique within
# this file, enforced by the repo-wide site-uniqueness test).
_SITE_GRIFT_REJECTED = "4613"
_SITE_GRIFT_EDGES_SKIPPED = "7381"
_SITE_EDGE_AUTHORITY = "a19a"
#: How many skipped edges a run record lists by event id; the count is always exact.
_SKIPS_RECORDED = 100
#: How many authority claims a run record lists; the counts are always exact.
_CLAIMS_RECORDED = 100

_SCHEMA_PATH = Path(__file__).resolve().parent.parent / "schemas" / "collection_job_results.schema.json"
_SCHEMA: dict[str, Any] = load_schema(_SCHEMA_PATH)
_ENTRY_SCHEMA: dict[str, Any] = _SCHEMA["$defs"]["entry"]

_LEVELS = ("info", "warn", "error")


def _validate_entry(entry: dict[str, Any]) -> None:
    """Validate one structured-result entry against the pinned per-entry schema.

    Raises jsonschema.ValidationError on any structural violation. Callers
    should let it propagate — bad entries are programming errors, not runtime
    conditions to swallow.
    """
    jsonschema_validate(entry, _ENTRY_SCHEMA)


class CollectorBase(ABC):
    """Abstract base for tap_cares collector implementations.

    Subclasses implement `run()`. They use `self.record_info` / `record_warn` /
    `record_error` to accumulate structured events and `self.submit_grift` to
    push collected data through the GRIFT import surface. The task runtime
    reads `self.results`, `self._produced_batches`, and `self.summary` after
    `run()` returns or raises, writes results/summary/self_test to
    `CollectionJob` in a single terminal patch, and links each produced batch
    to the job with a `PRODUCED_BATCH` edge.
    """

    # Per-collector self-test latency budget (req-tap-cares-collector-self-test-12).
    # Defaults are the bounded-latency baseline; a collector that depends on an
    # external tool with unavoidable cold-start MAY raise these, but MUST
    # document the justification at the override site. Slower is acceptable
    # when it is controlled and non-hacky; never unbounded, never false-green.
    SELF_TEST_LIVE_CHECK_TIMEOUT_SECONDS: ClassVar[int] = LIVE_CHECK_TIMEOUT_SECONDS
    SELF_TEST_AGGREGATE_DEADLINE_SECONDS: ClassVar[int] = SELF_TEST_DEADLINE_SECONDS
    #: The falsifier budget a run of this collector gets when its Collector node sets none
    #: (req-grid-reconcile-verb-3). The sensible number depends on the source's economics, so a
    #: concrete collector overrides it; the base default is deliberately small.
    RECONCILE_BUDGET_DEFAULT: ClassVar[int] = 100

    #: The `scope:key` the task body loaded this class under; it stamps the batches this run writes
    #: (req-tap-cares-collector-version-6). Empty for a collector built outside a run.
    _loaded_registry_key: str = ""
    #: The account this run's credential reached, once `confirm_account` accepted it.
    _account_identity: str | None = None

    def __init__(self, config: CollectorConfig) -> None:
        self.config = config
        # In-memory accumulators. Populated by record_*/submit_grift during run().
        # The run_collector task body persists them to CollectionJob at terminal state.
        self.results: dict[str, list[dict[str, Any]]] = {"info": [], "warn": [], "error": []}
        # Produced-batch accumulator (req-tap-cares-collector-grift-import-5):
        # one (batch_entity_id, disposition) pair per batch this run produced,
        # disposition ∈ {"imported", "skipped"}. The task body reads this at
        # terminal state and creates one CollectionJob --PRODUCED_BATCH--> Batch
        # edge per pair (req-tap-cares-collector-grift-import-6). No mid-run
        # CollectionJob writes; there is no CollectionJob.grift_batches field.
        self._produced_batches: list[tuple[str, str]] = []
        # At-a-glance one-line description of what happened on this run.
        # Collectors set this freely on either success or failure. On failure
        # without a collector-set summary, the task body derives a count-based
        # fallback ("Failed with N error(s)").
        self.summary: str = ""
        # Completeness accumulator (req-grid-reconcile-evidence): one authored
        # surface statement per listing surface this run read, appended by
        # `record_surface`. The task body records them on the run's lifecycle
        # batch at terminal state through `tap_grid.completeness.record_completeness`,
        # which validates them and derives `applied` / `reconcilable`; a collector
        # never writes the statement itself.
        self._surfaces: list[dict[str, Any]] = []
        # Whether the run SAID anything about surfaces. `record_surface` and
        # `declare_no_surfaces` both flip it; the task body records a statement only
        # when it is set, so "recorded zero surfaces" and "recorded nothing" stay
        # distinct on the batch (Codex on PR# 577 - tap).
        self._surfaces_declared: bool = False

    @abstractmethod
    def run(self) -> None:
        """Execute one collection.

        v0 receives no direct arguments — per-run data flows through self.config.
        Implementations may submit results through `self.submit_grift` (the
        approved GRIFT import surface) but must not mutate grid state through
        other paths.
        """
        ...

    @classmethod
    def self_test(cls, config: CollectorConfig) -> CollectorSelfTestResult:
        """Return collector readiness diagnostics for the configuration the run will use.

        Receives the same `CollectorConfig` the run gets: its settings and secret_ref
        (req-tap-cares-runconfig-self-test-1); core has already checked the configuration itself.
        Subclasses override this when they can validate configuration, credentials, local tools,
        or read-only upstream reachability. The base implementation only proves that a registered
        runner class exists.
        """
        return CollectorSelfTestResult.from_checks(
            [
                check_pass(
                    "RUNNER_REGISTERED",
                    "Collector runner is registered; no collector-specific self-test is defined.",
                )
            ],
            summary="Collector runner is registered.",
        )

    # ------------------------------------------------------------------
    # Result accumulators — mutate self.results in memory; the task body
    # persists everything at terminal state.
    # ------------------------------------------------------------------
    def on_abort(self, run: Any) -> None:  # noqa: B027 - optional hook, default no-op
        """Optional clean-up after one of this collector's run nodes was closed from outside.

        Called at most once per run node the mop-up abandons, and only when it recorded an effect
        (req-tap-cares-run-abort-cleanup). Must be idempotent and safe when the run was alive.
        """

    def record_surface(self, **surface: Any) -> None:
        """Accumulate what this run can say about one listing surface it read.

        The keyword arguments are the authored fields of one surface statement —
        ``relation``, ``subject``, ``interval`` (``{"first", "last"}``), ``scope_authorized``,
        ``enumeration_complete``, ``source_consistent`` (``True`` / ``False`` / ``"unknown"``),
        ``admitted``, ``applied_batches`` (the batch ids ``submit_grift`` produced for it),
        and where relevant ``filter`` + ``filter_control``, ``source_promise``,
        ``count_observed`` / ``count_reported`` and ``reasons`` — as described in
        ``tap_grid/schemas/completeness.schema.json``. ``applied`` and ``reconcilable`` are
        derived at terminal state and refused if supplied. Nothing is validated here: a bad
        surface is refused when the task body records the statement, and that refusal is
        logged against the run rather than silently dropped (req-grid-reconcile-evidence).
        """
        self._surfaces_declared = True
        self._surfaces.append(dict(surface))

    def declare_no_surfaces(self) -> None:
        """Say, on the record, that this run read no listing surface at all.

        A statement with zero surfaces is then recorded on the lifecycle batch — a
        different fact from no statement, which is what a run that never thought about
        completeness leaves behind (req-grid-reconcile-evidence; three states, not two).
        """
        self._surfaces_declared = True

    def record_info(
        self,
        site: str,
        message_code: str,
        message: str,
        *,
        message_data: dict[str, Any] | None = None,
    ) -> None:
        """Record an info-level event into `self.results["info"]`.

        Args:
            site: 4-hex call-site token, minted via `scripts/log-site-id`.
                Required positional — forgetting it raises TypeError. Need only
                be unique within this file; grep the hex to locate the callsite.
                See req-tap-logging-site-ids.
            message_code: Machine-readable category in UPPER_SNAKE; the
                discriminator for `message_data`'s shape.
            message: Human-readable prose specific to this occurrence.
            message_data: Free-form structured payload. Defaults to {}.
        """
        self._record("info", site, message_code, message, message_data)

    def record_warn(
        self,
        site: str,
        message_code: str,
        message: str,
        *,
        message_data: dict[str, Any] | None = None,
    ) -> None:
        """Record a warn-level event. Same shape as `record_info`; goes to the warn bucket."""
        self._record("warn", site, message_code, message, message_data)

    def record_error(
        self,
        site: str,
        message_code: str,
        message: str,
        *,
        message_data: dict[str, Any] | None = None,
    ) -> None:
        """Record an error-level event. Same shape as `record_info`; goes to the error bucket.

        Pure accumulator — does NOT raise on its own. To abort a run, the
        collector raises an exception after calling `record_error` (per
        `req-tap-cares-collector-failure-mode-4`).
        """
        self._record("error", site, message_code, message, message_data)

    def _record(
        self,
        level: str,
        site: str,
        message_code: str,
        message: str,
        message_data: dict[str, Any] | None,
    ) -> None:
        if level not in _LEVELS:
            raise ValueError(f"Invalid level {level!r}; expected one of {_LEVELS}.")

        entry: dict[str, Any] = {
            "site": site,
            "message_code": message_code,
            "message": message,
            "message_data": message_data if message_data is not None else {},
        }
        _validate_entry(entry)

        # Defensive init in case a subclass touched self.results manually.
        if not isinstance(self.results, dict):
            self.results = {"info": [], "warn": [], "error": []}
        for lvl in _LEVELS:
            self.results.setdefault(lvl, [])

        self.results[level].append(entry)

    # ------------------------------------------------------------------
    # GRIFT submission — imports through the standard importer and
    # accumulates (batch_entity_id, disposition) on self._produced_batches.
    # ------------------------------------------------------------------

    def confirm_account(self, identity: str) -> None:
        """Say which account this run's credential reached; refuse a run that reached another.

        For a component that can learn from its vendor which account a credential authenticates as
        (req-tap-cares-runconfig-credential-5, -6). Call it before submitting any GRIFT. It raises
        `AccountMismatchError` (the run ends misconfigured, before any batch) when the identity
        differs from the one this configuration's previous run recorded; otherwise every batch this
        run writes records it under `metadata.run_configuration.account_identity`. Replacing the
        credential at the same secret_ref keeps the series, so the account must stay the same; another
        account is another secret_ref, which starts a new series.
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
        self._account_identity = identity

    def _registry_key(self) -> str:
        """This class's `scope:key` in the collector registry; "" for a class registered nowhere.

        Read from the in-process registry, not the grid: no read is needed to know what this code is.
        """
        from tap_cares.registry import collector_registry

        if self._loaded_registry_key:  # set by the task body, which knows what it loaded
            return self._loaded_registry_key
        matches = [key for key in collector_registry.keys() if collector_registry.get(key) is type(self)]
        return matches[0] if len(matches) == 1 else ""

    def submit_grift(
        self,
        document: dict[str, Any] | str | bytes,
        *,
        dangling_edge_mode: str = "strict",
        on_rejection: str = "abort",
    ) -> Any:
        """Import a GRIFT document as a collector result and accumulate batch IDs.

        Wraps `tap_grid.grift.grift_import` with all its validation,
        idempotency, and service-layer write semantics. Appends a
        `(batch_entity_id, disposition)` pair per imported/skipped batch to
        `self._produced_batches` so the task body can create one
        `PRODUCED_BATCH` edge per batch at terminal state.

        Rejection contract (`req-tap-cares-collector-grift-import-9..12`):
        GRIFT validates/applies each batch atomically — one hard error
        (e.g. a duplicate `entity_id`) rejects the *whole* batch, which then
        lands in **neither** ``imported_batches`` **nor** ``skipped_batches``,
        only ``result.errors``. Because the accumulators above mirror only
        imported/skipped, a rejected batch is otherwise invisible (0 produced,
        0 errors, false-green run — silent total data loss). GRIFT upload is
        the defining collector operation, so the safe behavior is the
        **default**, owned here once for every collector rather than copied
        per collector:

        - ``on_rejection="abort"`` (default): a non-empty ``result.errors``
          records a structured ``GRIFT_BATCH_REJECTED`` error and raises
          :class:`GriftRejectedError`. The run-task body turns the raise into
          the standard ``FAILED`` terminal patch
          (``req-tap-cares-collector-failure-mode``); no per-collector code.
        - ``on_rejection="return"``: returns the ``GriftImportResult``
          unraised; the caller owns ``result.errors``. For multi-batch
          collectors wanting partial-success (GRIFT rejects per *batch*).
          The unsafe path is opt-in, never the default.

        The run executes as the named ``tap_cares.collector`` program actor, bound
        once at the `run_collector` task boundary via `acting_as`
        (req-tap-auth-actor-model). `submit_grift` deliberately takes no ``actor``
        argument: a collector cannot name its own writer and so cannot escalate
        past the least-privilege collector bundle. `grift_import` resolves the
        ambient bound actor from the `CallerContext` and self-authorizes
        ``grid.import_grift`` in its own scope.

        Args:
            document: GRIFT document (parsed dict, JSON string, or bytes).
            dangling_edge_mode: Passed through to `grift_import`.
            on_rejection: ``"abort"`` (default) | ``"return"`` — see above.

        Returns:
            The raw GriftImportResult; callers may inspect counts / errors /
            warnings directly without going through `self._produced_batches`.

        Raises:
            GriftRejectedError: when ``result.errors`` is non-empty and
                ``on_rejection == "abort"`` (the default).
        """
        # Local import keeps tap_grid out of the import-time graph for tap_cares
        # tests that don't need it.
        # The in-process collector runner is the one writer trusted to stamp src: derived
        # (req-grid-dimension-reference-6; aws-build Q54 D3).
        # Every batch this run imports says which configuration revision and which collector code
        # wrote it; a document that sets either key itself is refused (req-tap-cares-collector-version-6/-7,
        # req-tap-cares-runconfig-traceability-2).
        from tap_cares.run_record import batch_stamp, stamp_document
        from tap_grid.grift import collector_derivation_scope, grift_import

        stamp = batch_stamp(self.config, type(self), self._registry_key())
        if self._account_identity is not None:
            stamp["run_configuration"]["account_identity"] = self._account_identity
        document = stamp_document(document, stamp)

        with collector_derivation_scope():
            result = grift_import(  # TAP-AUTHZ-COV: grift_import self-authorizes grid.import_grift; runs as bound tap_cares.collector
                document,
                dangling_edge_mode=dangling_edge_mode,  # type: ignore[arg-type]
            )

        self._produced_batches.extend((str(b.batch_entity_id), "imported") for b in result.imported_batches)
        self._produced_batches.extend((str(b.batch_entity_id), "skipped") for b in result.skipped_batches)

        # Edges a permissive import declined to write for an unresolved endpoint: each has a
        # `skip` BatchEvent of its batch, and the run record names them by event id, so a reader
        # of the run finds them without the logs (req-grid-import-grift-edge-endpoints-8).
        skips = [skip for b in result.imported_batches for skip in b.skips]
        if skips:
            self.record_warn(
                _SITE_GRIFT_EDGES_SKIPPED,
                "GRIFT_EDGES_SKIPPED",
                f"{len(skips)} edge(s) were not written because an endpoint did not resolve; each is recorded as "
                "a skip event of its batch.",
                message_data={
                    "count": len(skips),
                    # Capped so a run that skips many edges keeps a readable record; every skip is
                    # still a BatchEvent of its batch, queryable in full.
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

        # Authority claims are a dry-run: the run record counts what they would remove and names each
        # claim's batch event, so the proposals can be checked by hand before anything applies them
        # (req-grid-reconcile-edge-authority-7).
        claims = [claim for b in result.imported_batches for claim in b.authority]
        if claims:
            proposed = sum(c["proposed"] for c in claims)
            stale = sum(c["rejected_stale"] for c in claims)
            not_claimed = sum(1 for c in claims if c["outcome"] == "not_claimed")
            self.record_info(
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
            # Name the offender: the importer's issues carry entity_type + path —
            # a condensed message without them ("'tags' was unexpected", but on
            # WHICH node?) turns a one-line fix into an archaeology session.
            issues = "; ".join(
                f"{getattr(i, 'code', '?')}: {getattr(i, 'message', '')}"
                f" [{getattr(i, 'entity_type', None) or '?'} at {getattr(i, 'path', None) or '?'}]"
                for i in result.errors[:5]
            )
            message = (
                f"GRIFT import rejected the batch with {len(result.errors)} " f"error(s); nothing landed: {issues}"
            )
            self.record_error(
                _SITE_GRIFT_REJECTED,
                "GRIFT_BATCH_REJECTED",
                message,
                message_data={
                    "error_count": len(result.errors),
                    "batches_imported": result.counts.batches_imported,
                },
            )
            raise GriftRejectedError(message)

        return result
