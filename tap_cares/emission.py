"""The emitter run: its task, its send context, arming at run start, and its close.

req-tap-cares-v0-emitter (spec-tap-cares-v0.md, Emitters), req-tap-cares-runconfig-emitter-arming
(spec-tap-cares-run-configuration.md), req-tap-cares-run-lifecycle (spec-tap-cares-run.md).

`run_emission` (in `tap_cares.services.emission`) admits the run and enqueues `run_emitter`; from
then on this module's task body is the job's sole writer, apart from the mop-up's abandon and the
late evidence `record_outcome` may add. The task, in order:

1. writes `task_started_at`, `deadline_at` (= task start + `DEADLINE`) and the code identity, before
   any plugin code runs;
2. pins the configuration revision (`take_snapshot`), resolves its envelope and validates it
   against `SECRET_SCHEMA`; a refusal closes the run `failed` / `misconfigured`;
3. checks the configuration's arming against the present (`arming_verdict`): unarmed or stale
   makes the run a dry run with that reason;
4. calls `emit(ctx)` and closes the run with the conditional write from `running`, sealing the
   report the emitter built on `ctx.report` (req-tap-cares-run-report).

A normal return closes `status = complete`, and the delivery result goes in the conclusion: the
destination scope must agree with the delivery `outcome` (req-tap-cares-run-conclusion,
"Emitters"). Only an exception, or a core refusal such as `confirm_account`'s `misconfigured`,
closes the lifecycle `failed`. `status = complete` therefore means only that the emitter's code
finished; whether data arrived is `outcome` and `conclusion`.

The close is sticky (req-tap-cares-run-lifecycle-3): a run the mop-up already abandoned stays
abandoned whatever its thread does later.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from django.db import transaction
from django.tasks import task

from tap_cares import run_progress
from tap_cares.models import EmissionJob, EmissionOutcome, EmissionRunMode, RunConfiguration
from tap_cares.queue_boundary import QueueBoundary, at_queue_boundary
from tap_cares.run_context import RunContext
from tap_cares.run_lifecycle import RunHandle
from tap_cares.run_provenance import carries_request_provenance
from tap_cares.run_report import (
    REASON_NOT_READY,
    Sealed,
    amend_destination,
    misconfigured_report,
    seal,
    self_test_report,
    validate_stored,
)
from tap_cares.runs import (
    FAILURE_ERROR,
    RunConclusion,
    RunStatus,
    attach_run,
)

logger = logging.getLogger(__name__)

LIFECYCLE_BATCH_SOURCE = "tap_cares.emitter"
FAILURE_MISCONFIGURED = "misconfigured"

# The configuration fields arming approves, besides the code identity and secret ref: any later
# history row that differs from the armed revision in one of these makes the run arm_stale
# (req-tap-cares-runconfig-emitter-arming-2, -4). The arming fields themselves are not among them,
# so the arm write's own history row does not make it stale.
ARMED_REVISION_FIELDS = (
    "name",
    "description",
    "configurability",
    "settings",
    "schema_id",
    "schema_version",
    "secret_ref",
    "seeded_by",
    "max_concurrent_runs",
    "import_workers",
)

_ANSWERS = (
    EmissionOutcome.DELIVERED.value,
    EmissionOutcome.REFUSED.value,
    EmissionOutcome.PARTIAL.value,
    EmissionOutcome.UNKNOWN.value,
)
_DEFINITE = (EmissionOutcome.DELIVERED.value, EmissionOutcome.REFUSED.value, EmissionOutcome.PARTIAL.value)
# Bidirectional controls (req-tap-cares-v0-emitter-13): a remote_reference holds none of them.
_BIDI_CONTROLS = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


# A cleared conclusion: no outcome. Written as nulls because a patch merges into the stored object.
CLEARED_CONCLUSION: dict[str, Any] = {"outcome": None, "accepted": None, "rejected": None}


class SendRefused(RuntimeError):
    """`record_send` refused: the run is no longer `running`, or is past its deadline."""

    failure_kind = "send_refused"


class EmissionFailed(RuntimeError):
    """An emitter's `emit` raised; carries only the redacted failure text."""


class EmissionAccountMismatch(RuntimeError):
    """`confirm_account` found the credential reached another account than the series' last run."""

    failure_kind = FAILURE_MISCONFIGURED


class EmissionMisconfigured(RuntimeError):
    """The run's configuration or envelope was refused at start; recorded on the job."""


@dataclass(frozen=True, slots=True)
class SendPermit:
    """What `record_send` returns: the attempt's position on the job, and whether to make the request."""

    job_id: str
    index: int
    proceed: bool


# ---------------------------------------------------------------------------
# Outcomes (req-tap-cares-v0-emitter-9, -25)
# ---------------------------------------------------------------------------


def derive_outcome(sends: list[dict[str, Any]], conclusion: dict[str, Any] | None) -> str:
    """The job's outcome: the emitter's conclusion when given, else derived from the attempts."""
    if conclusion and conclusion.get("outcome"):
        return str(conclusion["outcome"])
    proceeding = [s for s in sends if s.get("proceeded")]
    if not proceeding:
        return EmissionOutcome.NOT_SENT.value
    answers = [s.get("outcome") or EmissionOutcome.UNKNOWN.value for s in proceeding]
    if EmissionOutcome.UNKNOWN.value in answers:
        return EmissionOutcome.UNKNOWN.value
    if all(a == EmissionOutcome.DELIVERED.value for a in answers):
        return EmissionOutcome.DELIVERED.value
    if all(a == EmissionOutcome.REFUSED.value for a in answers):
        return EmissionOutcome.REFUSED.value
    return EmissionOutcome.PARTIAL.value


def printable_problem(value: str) -> str:
    """Why `value` may not be stored as a `remote_reference`, or "" (req-tap-cares-v0-emitter-13)."""
    for ch in value:
        code = ord(ch)
        if code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F:
            return f"it holds control character U+{code:04X}"
        if ch in _BIDI_CONTROLS:
            return f"it holds bidirectional control U+{code:04X}"
    return ""


def previous_emission_account(job: EmissionJob) -> str | None:
    """The account the series' previous complete run recorded, or None (req-tap-cares-runconfig-series).

    The series is the run configuration and, within it, the `secret_ref` this run pinned; a
    previous run that confirmed no account leaves nothing to compare against, as for a collector.
    """
    if job.run_configuration_id is None or not job.secret_ref:
        return None
    previous = (
        EmissionJob.objects.filter(  # type: ignore[misc]  # django-stubs sees the BaseModel manager
            run_configuration_id=job.run_configuration_id,
            secret_ref=job.secret_ref,
            status=RunStatus.COMPLETE.value,
            # A good run: a normal return that refused delivery is not one (req-tap-cares-run-conclusion-9).
            conclusion=RunConclusion.COMPLETE.value,
        )
        .exclude(entity_id=job.entity_id)
        .order_by("-finished_at", "-entity_id")
        .values_list("account_identity", flat=True)
        .first()
    )
    return str(previous) if previous is not None else None


def checked_count_mapping(counts: Mapping[str, int]) -> dict[str, int]:
    """`counts` as stored on an attempt, or ValueError naming the first problem.

    The labels are the emitter's own; core imposes none. A label is a non-empty printable string,
    for the same reason a `remote_reference` is; a value is a non-negative integer, since a count is
    all this field may carry from a response (req-tap-cares-v0-emitter-13).
    """
    if not isinstance(counts, Mapping):
        raise ValueError(f"counts must be a mapping of label to count; got {type(counts).__name__}")
    checked: dict[str, int] = {}
    for label, value in counts.items():
        if not isinstance(label, str) or not label:
            raise ValueError(f"a counts label must be a non-empty string; got {label!r}")
        problem = printable_problem(label)
        if problem:
            raise ValueError(f"counts label {label!r} is not printable: {problem}")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"counts[{label!r}] must be a non-negative integer; got {value!r}")
        checked[label] = value
    return checked


# ---------------------------------------------------------------------------
# Arming at run start (req-tap-cares-runconfig-emitter-arming)
# ---------------------------------------------------------------------------


def arming_verdict(config: RunConfiguration, *, emitter_version: int | None, source_hash: str) -> str:
    """ "" when `config` is armed for this code and this revision; else `unarmed` or `arm_stale`."""
    if not config.send_authority:
        return "unarmed"
    if (
        not source_hash
        or not config.armed_source_hash
        or config.armed_source_hash != source_hash
        or config.armed_emitter_version != str(emitter_version)
        or config.armed_secret_ref != (config.secret_ref or "")
        or config.armed_history_id is None
        or revision_changed_since(config.entity_id, config.armed_history_id)
    ):
        return "arm_stale"
    return ""


def revision_changed_since(config_id: uuid.UUID, armed_history_id: int) -> bool:
    """Whether any history row after `armed_history_id` differs from it outside the arming fields."""
    history = RunConfiguration.history.model.objects.filter(entity_id=config_id)
    armed = history.filter(history_id=armed_history_id).values(*ARMED_REVISION_FIELDS).first()
    if armed is None:
        return True  # the armed revision cannot be found: nothing can show it still stands
    later = history.filter(history_id__gt=armed_history_id).values(*ARMED_REVISION_FIELDS)
    return any(row != armed for row in later)


# ---------------------------------------------------------------------------
# Writing the job
# ---------------------------------------------------------------------------


def _patch(job_id: str, fields: dict[str, Any]) -> None:
    """Patch the job through the trusted-internal path, under the bound emitter actor and batch."""
    from tap_auth.actors import EMITTER, acting_as, get_builtin_actor
    from tap_grid.caller_context import get_caller_context
    from tap_grid.services import _patch_node_internal

    ambient = get_caller_context()
    if ambient is not None and ambient.batch_id and is_emission_lifecycle_batch(str(ambient.batch_id), job_id):
        result = _patch_node_internal(  # TAP-AUTHZ-COV: the emitter task body, bound to the tap_cares.emitter program actor; run_emission authorized cares.run_emitters; grid.write re-checked at the write backstop
            job_id, fields, caller_context=ambient
        )
    else:
        # Outside the run's lifecycle batch: late evidence after the close, or a run whose payload
        # did not verify. The write is the emitter actor's, on a batch that says what it is.
        with acting_as(
            get_builtin_actor(EMITTER),
            batch_name=f"Emission record: job {job_id}",
            batch_description=(
                f"A send record or late evidence for emission job {job_id}, written outside its lifecycle batch."
            ),
        ):
            result = _patch_node_internal(  # TAP-AUTHZ-COV: the emitter program actor bound just above; grid.write re-checked at the write backstop
                job_id, fields, caller_context=get_caller_context()
            )
    if not result.success:
        raise RuntimeError(f"EmissionJob {job_id} patch failed: {[(e.code, e.message) for e in result.errors]}")


def _persist_declaration(job_id: str) -> Callable[[list[dict[str, str]]], None]:
    """The hook that writes an emitter's scope declaration onto its job when it is made.

    Owner ruling 2026-12-01 (Q112a): only the declaration is persisted at declare time; the report
    is still written once, at the close. It lets the mop-up's report for an abandoned job carry the
    destination scope, which late delivery evidence then amends (req-tap-cares-run-report-12).
    Written only while the job is `running`, under its row lock.
    """

    def write(scopes: list[dict[str, str]]) -> None:
        from django.db import transaction

        with transaction.atomic():
            job = cast("EmissionJob | None", EmissionJob.objects.select_for_update().filter(entity_id=job_id).first())
            if job is None or job.status != RunStatus.RUNNING.value:
                logger.warning("[09fc] emission job %s is not running; its scope declaration is not recorded", job_id)
                return
            _patch(job_id, {"declared_scopes": scopes})

    return write


def _locked(job_id: str) -> EmissionJob:
    return cast("EmissionJob", EmissionJob.objects.select_for_update().get(entity_id=job_id))


def _outcome_at_close(job: Any) -> dict[str, Any]:
    """What every close of an emission adds, read from the locked row: its delivery outcome."""
    return {"outcome": derive_outcome(job.sends or [], job.delivery_conclusion or {})}


def emission_run(job_id: str) -> RunHandle:
    """The handle of an open emission, for the code that closes it (req-tap-cares-run-helper)."""
    run = attach_run(EmissionJob, job_id)
    run.close_fields = _outcome_at_close
    return run


def close_run(
    job_id: str,
    status: str,
    *,
    conclusion: str,
    conclusion_reason: str,
    report: dict[str, Any],
    failure_kind: str = "",
    failure: str = "",
    run: RunHandle | None = None,
) -> bool:
    """The conditional close (req-tap-cares-run-lifecycle-3) through the run's handle; whether it wrote.

    `status`, `conclusion`, `conclusion_reason`, the sealed `report` and the delivery `outcome` go
    in the same row update (req-tap-cares-run-report-1). A row already terminal is left as it is,
    and the attempt is logged.
    """
    return (run or emission_run(job_id)).close(
        status,
        conclusion=conclusion,
        conclusion_reason=conclusion_reason,
        report=report,
        failure_kind=failure_kind,
        failure=failure,
    )


def close_core(
    job_id: str, status: str, *, reason: str, report: dict[str, Any], failure: str = "", run: RunHandle | None = None
) -> bool:
    """Close with a report core wrote alone (req-tap-cares-run-report, "Endings core writes alone")."""
    complete = status == RunStatus.COMPLETE.value and not reason
    return close_run(
        job_id,
        status,
        conclusion=RunConclusion.COMPLETE.value if complete else RunConclusion.FAILED.value,
        conclusion_reason="" if complete else reason,
        report=report,
        failure_kind="" if complete else reason,
        failure=failure,
        run=run,
    )


def close_sealed(job_id: str, sealed: Sealed, *, run: RunHandle | None = None) -> bool:
    """Write a sealed report in the conditional close."""
    return (run or emission_run(job_id)).close_sealed(sealed)


def _late_amendment(job: EmissionJob, outcome: str) -> dict[str, Any]:
    """The report amendment late delivery evidence makes on a closed job, or {} (req-tap-cares-run-report-12).

    Called under the job-row lock the caller already holds. It reads the PERSISTED report, never a
    surviving worker's context, and changes only the destination scope's status, reason and message,
    re-derived from the new outcome, stamping its `amended_at`. Everything else stays as sealed. An
    amendment that would not validate is not written; the evidence still lands on `sends`.
    """
    if job.status == RunStatus.RUNNING.value or not job.report:
        return {}
    amended = amend_destination(job.report, outcome, dry_run=job.dry_run, at=datetime.now(UTC).isoformat())
    if amended is None:
        return {}
    problem = validate_stored(amended)
    if problem:
        logger.error("[6e31] emission %s: late-evidence report amendment invalid at %s; not written", job.entity_id, problem)
        return {}
    return {"report": amended}


# ---------------------------------------------------------------------------
# The send context (req-tap-cares-v0-emitter-17, -25, -26)
# ---------------------------------------------------------------------------


class EmissionContext(RunContext):
    """What `emit(ctx)` is given: the report it builds, dry run, the deadline, and the record calls.

    A `RunContext` with its emitter calls (req-tap-cares-run-report). The emitter's scopes are its
    destinations; v0 sends to one, declared as ``Scope("destination", <key>)``, and its terminal
    status must agree with the delivery outcome (req-tap-cares-run-conclusion, "Emitters").
    """

    def __init__(
        self,
        job_id: str,
        *,
        dry_run: bool,
        deadline_at: datetime,
        owner_slug: str = "",
        secret_data: Mapping[str, Any] | None = None,
        on_declare: Callable[[list[dict[str, str]]], None] | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        super().__init__(
            owner_slug=owner_slug,
            on_declare=on_declare,
            on_progress=on_progress,
            # Progress is masked with the envelope data the seal masks (req-tap-cares-run-progress-1).
            redact_values=[dict(secret_data or {})],
        )
        self.job_id = job_id
        # True when the vendor's id for the instance changed since this configuration's last run (IR4).
        self.instance_drift: bool = False
        self.dry_run = dry_run
        self.deadline_at = deadline_at
        # The envelope data, masked wherever it appears in the sealed report; never stored.
        self._secret_data: dict[str, Any] = dict(secret_data or {})

    def _scratch_run_id(self) -> Any:
        return self.job_id or None

    def _scratch_run_model(self) -> Any:
        from tap_cares.models import EmissionJob

        return EmissionJob

    def delivery_outcome(self) -> str:
        """The job's delivery outcome as its attempts and conclusion stand now (req-tap-cares-v0-emitter-9).

        An emitter reads it to give its destination scope the status the outcome allows
        (req-tap-cares-run-conclusion, "Emitters"); `run_report.outcome_scope` maps one to the other.
        """
        job = EmissionJob.objects.get(entity_id=self.job_id)
        return derive_outcome(job.sends or [], job.delivery_conclusion or {})

    def confirm_account(self, identity: str) -> None:
        """Say which account this run's credential reached; end the run if it reached another.

        For an emitter whose destination reports which account a credential authenticates as
        (req-tap-cares-runconfig-credential-5, -6), the counterpart of `CollectorBase.confirm_account`.
        Call it before the first send; after a proceeding send it is refused, because the check
        must come before any effect. The identity is recorded on the job as `account_identity`.
        When the identity differs from the one the series' previous complete run recorded, it closes
        the run `failed` / `misconfigured` and raises `EmissionAccountMismatch`; the run is closed
        either way, so an emitter that catches the exception still cannot send. Replacing the credential at the
        same secret_ref keeps the series; another account is another secret_ref.
        """
        identity = str(identity)
        if not identity:
            raise ValueError("confirm_account needs the account identity the destination reported")
        problem = printable_problem(identity)
        if problem:
            raise ValueError(f"the account identity is not printable: {problem}")
        with transaction.atomic():
            job = _locked(self.job_id)
            if job.status != RunStatus.RUNNING.value:
                raise SendRefused(f"emission {self.job_id} is {job.status}; its account is no longer confirmed")
            if job.recorded_effects():
                raise ValueError(
                    "confirm_account must be called before the first send (req-tap-cares-runconfig-credential-6)"
                )
            previous = previous_emission_account(job)
            _patch(self.job_id, {"account_identity": identity})
        if previous is not None and previous != identity:
            failure = (
                f"misconfigured: this run's credential reached account {identity!r}, and the configuration's "
                f"previous run observed {previous!r}; a different account is a different secret_ref "
                "(req-tap-cares-runconfig-credential-5)"
            )
            # Closed here, not left to the exception: an emitter that catches it still cannot send. A
            # core refusal: the report the emitter built so far is sealed as a raise (precedence 3).
            close_sealed(
                self.job_id,
                seal(
                    self.report,
                    raised=True,
                    raised_kind=FAILURE_MISCONFIGURED,
                    failure=failure,
                    extra_values=[self._secret_data],
                ),
            )
            raise EmissionAccountMismatch(failure)

    def confirm_instance(self, vendor_id: str) -> None:
        """Say which install of the vendor this run reached, by the id the vendor reports (owner ruling IR5).

        The counterpart of `CollectionContext.confirm_instance`, before the first send. Another configuration
        having recorded another id for the instance's name closes the run `failed` / `misconfigured` and raises
        `InstanceIdMismatchError`; only this configuration's own id changing is identity drift (IR4), a
        warning with `instance_drift` True; another name recording the same id is a warning. The confirmed
        instance is recorded on the job.
        """
        from tap_cares.instance_identity import (
            DRIFT,
            DUPLICATE_ID_CODE,
            ID_CHANGED_CODE,
            ID_MISMATCH_REASON,
            MISCONFIGURED,
            InstanceIdMismatchError,
            check_instance_id,
            outcome,
            run_envelope_instance,
        )

        vendor_id = str(vendor_id)
        if not vendor_id:
            raise ValueError("confirm_instance needs the id the vendor reported for its install")
        problem = printable_problem(vendor_id)
        if problem:
            raise ValueError(f"the instance id is not printable: {problem}")
        with transaction.atomic():
            job = _locked(self.job_id)
            if job.status != RunStatus.RUNNING.value:
                raise SendRefused(f"emission {self.job_id} is {job.status}; its instance is no longer confirmed")
            if job.recorded_effects():
                raise ValueError("confirm_instance must be called before the first send (owner ruling IR5)")
            kind, name = run_envelope_instance(job.secret_ref or "")
            check = check_instance_id(kind, name, vendor_id, job.run_configuration_id)
            _patch(self.job_id, {"instance_kind": kind, "instance_name": name, "instance_id": vendor_id})
        verdict = outcome(check)
        if verdict == MISCONFIGURED:
            others = ", ".join(f"configuration {cid} recorded {vid!r}" for cid, vid in check.reused_by)
            failure = (
                f"misconfigured: {ID_MISMATCH_REASON}: {kind} instance {name!r} reports id {vendor_id!r}, but {others}; "
                "one instance_name names one install (owner ruling IR5, req-tap-cares-secrets-instance)"
            )
            close_sealed(
                self.job_id,
                seal(
                    self.report,
                    raised=True,
                    raised_kind=FAILURE_MISCONFIGURED,
                    failure=failure,
                    extra_values=[self._secret_data],
                ),
            )
            raise InstanceIdMismatchError(failure)
        if verdict == DRIFT:
            self.instance_drift = True
            self.report.core(
                "warn",
                "c4e3",
                ID_CHANGED_CODE,
                f"{kind} instance {name!r} now reports id {vendor_id!r}; this configuration's last run recorded "
                f"{check.own_previous!r}. Identity drift (IR4): nothing is resolved by absence this run.",
            )
        if check.shared_with:
            self.report.core(
                "warn",
                "c4e4",
                DUPLICATE_ID_CODE,
                f"{kind} instance {name!r} reports id {vendor_id!r}, which runs of {', '.join(map(repr, check.shared_with))} "
                "also recorded: two names may be one install (owner ruling IR5)",
            )

    def record_send(self, operation: str, idempotency_key: str | None = None) -> SendPermit:
        """Commit an attempt record before the attempt's first byte, and return its permit.

        Refused when the run is no longer `running` (checked under the job's row lock, in the
        transaction that writes the record) or past `deadline_at`. In a dry run the record says
        `not_sent` and the permit does not proceed.
        """
        if not isinstance(operation, str) or not operation:
            raise ValueError("record_send needs an operation label")
        now = datetime.now(UTC)
        with transaction.atomic():
            job = _locked(self.job_id)
            if job.status != RunStatus.RUNNING.value:
                raise SendRefused(f"emission {self.job_id} is {job.status}; no further request may be recorded")
            if job.deadline_at is not None and now > job.deadline_at:
                raise SendRefused(f"emission {self.job_id} passed its deadline {job.deadline_at.isoformat()}")
            proceed = not job.dry_run
            sends = list(job.sends or [])
            record: dict[str, Any] = {
                "operation": operation,
                "recorded_at": now.isoformat(),
                "proceeded": proceed,
                "outcome": None if proceed else EmissionOutcome.NOT_SENT.value,
            }
            if idempotency_key is not None:
                record["idempotency_key"] = str(idempotency_key)
            sends.append(record)
            fields: dict[str, Any] = {"sends": sends}
            conclusion = job.delivery_conclusion or {}
            if proceed and conclusion.get("outcome"):
                # A patch merges into a JSON object, so the conclusion is cleared by nulling its keys.
                conclusion = dict(CLEARED_CONCLUSION)
                fields["delivery_conclusion"] = conclusion
            fields["outcome"] = derive_outcome(sends, conclusion)
            _patch(self.job_id, fields)
        logger.info(
            "[5c0d] emission %s: send %s recorded (%s)", self.job_id, operation, "proceed" if proceed else "dry"
        )
        return SendPermit(self.job_id, len(sends) - 1, proceed)

    def record_outcome(
        self,
        permit: SendPermit,
        outcome: str,
        *,
        response_status: int | None = None,
        remote_reference: str | None = None,
        accepted: int | None = None,
        rejected: int | None = None,
        counts: Mapping[str, int] | None = None,
    ) -> None:
        """Report what the destination said about one attempt; allowed after the close (late evidence).

        An `unknown` may be refined by a later answer; a definite answer is never overwritten.
        ``counts`` holds any further tallies the destination reported, under labels the emitter
        chooses (``{"created": 4, "gap_fill_only": 2}``). Core stores them on the attempt and never
        reads them: they decide nothing, and whoever consumes the record interprets them.
        """
        if outcome not in _ANSWERS:
            raise ValueError(f"outcome must be one of {_ANSWERS}; got {outcome!r}")
        checked_counts = checked_count_mapping(counts) if counts is not None else None
        if remote_reference is not None:
            problem = printable_problem(remote_reference)
            if problem:
                raise ValueError(f"remote_reference is not printable: {problem}")
        with transaction.atomic():
            job = _locked(permit.job_id)
            sends = list(job.sends or [])
            if not 0 <= permit.index < len(sends):
                raise ValueError(f"emission {permit.job_id} has no attempt {permit.index}")
            attempt = dict(sends[permit.index])
            if not attempt.get("proceeded"):
                raise ValueError("an attempt whose permit did not proceed made no request; it has no outcome")
            if attempt.get("outcome") in _DEFINITE:
                logger.warning(
                    "[71a4] emission %s attempt %s already answered %s; %s is not recorded over it",
                    permit.job_id,
                    permit.index,
                    attempt["outcome"],
                    outcome,
                )
                return
            attempt["outcome"] = outcome
            for key, value in (
                ("response_status", response_status),
                ("remote_reference", remote_reference),
                ("accepted", accepted),
                ("rejected", rejected),
                ("counts", checked_counts),
            ):
                if value is not None:
                    attempt[key] = value
            sends[permit.index] = attempt
            outcome_now = derive_outcome(sends, job.delivery_conclusion or {})
            fields: dict[str, Any] = {"sends": sends, "outcome": outcome_now}
            fields.update(_late_amendment(job, outcome_now))
            _patch(permit.job_id, fields)
        logger.info(
            "[2f9e] emission %s: %s -> %s (HTTP %s)", permit.job_id, attempt["operation"], outcome, response_status
        )

    def conclude_delivery(self, outcome: str, *, accepted: int | None = None, rejected: int | None = None) -> None:
        """The emitter's own conclusion about the job's delivery (req-tap-cares-v0-emitter-25)."""
        if outcome not in (*_ANSWERS, EmissionOutcome.NOT_SENT.value):
            raise ValueError(f"outcome must be an emission outcome; got {outcome!r}")
        conclusion: dict[str, Any] = {"outcome": outcome, "accepted": accepted, "rejected": rejected}
        with transaction.atomic():
            job = _locked(self.job_id)
            fields: dict[str, Any] = {"delivery_conclusion": conclusion, "outcome": outcome}
            fields.update(_late_amendment(job, outcome))
            _patch(self.job_id, fields)

    def record_versions(self, *, payload_format: str | None = None, destination_api: str | None = None) -> None:
        fields: dict[str, Any] = {}
        if payload_format is not None:
            fields["payload_format_version"] = str(payload_format)
        if destination_api is not None:
            fields["destination_api_version"] = str(destination_api)
        if fields:
            _patch(self.job_id, fields)

    def link_payload_source(self, entity_id: uuid.UUID | str) -> None:
        """Write `EmissionJob --EMITTED_PAYLOAD--> <node>`: what was sent was made from that node."""
        from tap_grid.caller_context import get_caller_context
        from tap_grid.models import Entity
        from tap_grid.services import _create_edge_internal

        source = Entity.objects.get(pk=entity_id)
        job = EmissionJob.objects.get(entity_id=self.job_id)
        _create_edge_internal(  # TAP-AUTHZ-COV: called from emit() inside the emitter task body, bound to the tap_cares.emitter program actor
            from_entity=job.entity,
            to_entity=source,
            edge_type="EMITTED_PAYLOAD",
            caller_context=get_caller_context(),
        )


# ---------------------------------------------------------------------------
# The task
# ---------------------------------------------------------------------------


def is_emission_lifecycle_batch(batch_entity_id: str, job_entity_id: str) -> bool:
    """True only if `batch_entity_id` is the emitter runtime's batch and the job's writes rode it."""
    from tap_grid.models import Batch

    if not batch_entity_id:
        return False
    batch = cast("Batch | None", Batch.objects.filter(entity_id=batch_entity_id).first())
    job = cast(
        "EmissionJob | None", EmissionJob.objects.select_related("entity").filter(entity_id=job_entity_id).first()
    )
    if batch is None or job is None:
        return False
    return bool(batch.source == LIFECYCLE_BATCH_SOURCE and str(job.entity.last_changed_batch_id) == batch_entity_id)


def seal_emission_batch(batch_entity_id: str, job_entity_id: str) -> None:
    """Close the run's lifecycle batch once the job concluded `complete`, fail it once it ended any
    other way, and leave it open while the job is running."""
    from tap_auth.actors import EMITTER, acting_as, get_builtin_actor
    from tap_auth.capabilities import WRITE_CAPABILITY
    from tap_auth.enforcement import authorized
    from tap_grid.batch import close_batch, fail_batch
    from tap_grid.caller_context import CallerContext
    from tap_grid.models import Batch, BatchStatus

    if not batch_entity_id:
        return
    try:
        batch = cast("Batch | None", Batch.objects.filter(entity_id=batch_entity_id).first())
        job = cast("EmissionJob | None", EmissionJob.objects.filter(entity_id=job_entity_id).first())
        if batch is None or job is None or batch.status != BatchStatus.OPEN or batch.source != LIFECYCLE_BATCH_SOURCE:
            return
        if job.status == RunStatus.RUNNING.value:
            return
        actor = get_builtin_actor(EMITTER)
        with (
            acting_as(actor),
            authorized(CallerContext(user=actor), WRITE_CAPABILITY, operation="tap_cares.emitter.seal"),
        ):
            # Keyed on the conclusion, not the status: a refused delivery that returned normally
            # still fails its batch (req-tap-cares-run-conclusion-9).
            if job.status == RunStatus.COMPLETE.value and job.conclusion == RunConclusion.COMPLETE.value:
                close_batch(batch)
            else:
                fail_batch(
                    batch, f"Emission {job.status} / {job.conclusion}: {job.conclusion_reason or job.failure_kind or job.outcome}"
                )
    except Exception:
        logger.exception("[b8d2] emitter: could not seal lifecycle batch %s; it stays open", batch_entity_id)


@contextmanager
def _emitter_scope(job_entity_id: str, batch_id: str | None) -> Iterator[None]:
    from tap_auth.actors import EMITTER, acting_as, get_builtin_actor

    with acting_as(
        get_builtin_actor(EMITTER),
        batch_id=batch_id,
        batch_name=f"Emission run (unscoped): job {job_entity_id}",
        batch_description=f"Bookkeeping for emission job {job_entity_id}, run without a verified lifecycle batch.",
    ):
        yield


@task()
@carries_request_provenance(EmissionJob, "emission_job_entity_id")
def run_emitter(emitter_entity_id: str, emission_job_entity_id: str, lifecycle_batch_entity_id: str = "") -> None:
    """Execute one emitter run as the `tap_cares.emitter` program actor (req-tap-cares-v0-emitter-11).

    Whatever escapes reaches the queue scrubbed with the run's redact values, as its own class
    (`tap_cares.queue_boundary`).
    """
    at_queue_boundary(
        lambda boundary: _run_emitter(boundary, emitter_entity_id, emission_job_entity_id, lifecycle_batch_entity_id)
    )


def _run_emitter(
    boundary: QueueBoundary, emitter_entity_id: str, emission_job_entity_id: str, lifecycle_batch_entity_id: str
) -> None:
    scoped = (
        lifecycle_batch_entity_id
        if is_emission_lifecycle_batch(lifecycle_batch_entity_id, emission_job_entity_id)
        else None
    )
    if lifecycle_batch_entity_id and scoped is None:
        logger.error(
            "[0d6e] emitter: batch %s is not job %s's lifecycle batch; running unscoped",
            lifecycle_batch_entity_id,
            emission_job_entity_id,
        )
    with _emitter_scope(emission_job_entity_id, scoped):
        try:
            claimed = _claim_start(emission_job_entity_id)
            if claimed is not None:
                # The run kickoff opened (`open_run`, req-tap-cares-run-helper), closed here.
                with emission_run(emission_job_entity_id) as run:
                    boundary.watch(run)
                    _run_emission_job(emitter_entity_id, emission_job_entity_id, run, *claimed)
        finally:
            seal_emission_batch(scoped or "", emission_job_entity_id)


def _self_test_passes(cls: Any, emitter: Any, run: RunHandle, config: Any, secret_data: Mapping[str, Any]) -> bool:
    """Run phase 1 and record it; False when the run was closed because the check is not runnable.

    An emitter that declares NO_SELF_TEST has no phase 1, and its run goes on. An exception from
    the hook is a failed check, stored as scrubbed text (req-tap-cares-secrets-masker-5).
    """
    from tap.secret_masker import mask, safe_exception_text
    from tap_cares.collectors.readiness import CollectorReadinessStatus, CollectorSelfTestResult, check_fail
    from tap_cares.registry import has_self_test

    if not has_self_test(cls):
        return True
    job_id = str(run.run_id)
    registry = emitter.emitter_registry
    problem: str | None = None
    try:
        result = cls.self_test(config)
    except Exception as exc:
        problem = f"Emitter self-test failed with {safe_exception_text(exc, [secret_data])}"
    else:
        if not isinstance(result, CollectorSelfTestResult):
            problem = f"self_test returned {type(result).__name__}, not a CollectorSelfTestResult"
    if problem is not None:
        result = CollectorSelfTestResult.from_checks(
            [
                check_fail(
                    "SELF_TEST_EXCEPTION",
                    problem,
                    readiness_status=CollectorReadinessStatus.ERROR,
                    context={"emitter_registry": registry},
                )
            ],
        )
    result = result.with_collector_registry(registry).with_checked_at(datetime.now(UTC))
    # The result's text is the emitter's; scrub it as stored, like any text a run keeps.
    _patch(job_id, {"self_test": json.loads(mask(json.dumps(result.to_dict(), default=str)))})
    if result.runnable:
        return True
    # A non-runnable self-test: a core-only ending, `not_ready` (req-tap-cares-run-report-10).
    failure = mask(f"self-test {result.status.value}: {result.summary}")
    close_core(
        job_id,
        RunStatus.FAILED.value,
        reason=REASON_NOT_READY,
        report=self_test_report(passed=False, summary=failure),
        failure=failure,
        run=run,
    )
    return False


def _claim_start(job_id: str) -> tuple[EmissionJob, datetime] | None:
    """Claim the task's start under the job's row lock; None when there is nothing to run.

    The queue can hand one task to a second worker (a graceful shutdown releases its claims back to
    the queue); that execution must not run the emitter again, since every send it made would be a
    second request. The first claim wins; the mop-up closes the run once the first execution's task
    has finished.
    """
    started = datetime.now(UTC)
    with transaction.atomic():
        job = _locked(job_id)
        if job.status != RunStatus.RUNNING.value:
            logger.warning("[a7c0] emission %s is %s before its task started; nothing to run", job_id, job.status)
            return None
        if job.task_started_at is not None:
            logger.warning(
                "[c3e1] emission %s already started at %s in another execution; not run again",
                job_id,
                job.task_started_at.isoformat(),
            )
            return None
        _patch(job_id, {"task_started_at": started.isoformat()})
    return job, started


def _run_emission_job(emitter_entity_id: str, job_id: str, run: RunHandle, job: EmissionJob, started: datetime) -> None:
    """The claimed run, inside its handle's block: every ending goes through `run`'s conditional
    close, and anything that escapes, a shutdown included, is closed on the way out
    (req-tap-cares-run-helper, step 5)."""
    from tap.secret_masker import safe_exception_text
    from tap_cares.emitters.base import EmitterConfig
    from tap_cares.models import Emitter
    from tap_cares.registry import get_emitter
    from tap_cares.run_record import RunConfigurationRefusedAtStart, code_identity, take_snapshot
    from tap_cares.secrets.models import SecretRef
    from tap_cares.secrets.registry import resolve_secret

    emitter = Emitter.objects.get(entity_id=emitter_entity_id)

    # 1. Before any plugin code: the start, the deadline, the code identity.
    try:
        cls = get_emitter(emitter.emitter_registry)
    except Exception as exc:
        unloaded = safe_exception_text(exc)
    else:
        unloaded = ""
    if unloaded:
        close_core(
            job_id,
            RunStatus.FAILED.value,
            reason=FAILURE_MISCONFIGURED,
            report=misconfigured_report(
                summary=unloaded,
                code="RUNNER_UNAVAILABLE",
                message="The emitter's class is not loaded in this worker.",
                site="91be",
            ),
            failure=unloaded,
            run=run,
        )
        return
    identity = code_identity(cls, emitter.emitter_registry, version_attr="EMITTER_VERSION")
    deadline_at = started + cls.DEADLINE
    _patch(job_id, {"deadline_at": deadline_at.isoformat(), **identity})

    # 2. The configuration revision and its envelope.
    secret_data: dict[str, Any] = {}
    try:
        snapshot = take_snapshot(cast("uuid.UUID", job.run_configuration_id), emitter)
        if not snapshot.secret_ref:
            raise RunConfigurationRefusedAtStart(
                f"run configuration {snapshot.entity_id} names no secret_ref; {emitter.emitter_registry} needs an "
                f"envelope of kind {cls.SECRET_KIND!r} (req-tap-cares-v0-emitter-7)"
            )
        scope, _, key = snapshot.secret_ref.partition(":")
        secret_data = dict(resolve_secret(SecretRef(scope=scope, key=key)).data)
    except Exception as exc:
        refused = safe_exception_text(exc, [secret_data])
        close_core(
            job_id,
            RunStatus.FAILED.value,
            reason=FAILURE_MISCONFIGURED,
            report=misconfigured_report(
                summary=refused,
                code="RUN_CONFIGURATION_INVALID",
                message="The run's configuration or envelope was refused before the emitter was constructed.",
                site="0be7",
            ),
            failure=refused,
            run=run,
        )
        return

    _patch(
        job_id,
        {
            "run_configuration_history_id": snapshot.history_id,
            "run_configuration_version": snapshot.version,
            "secret_ref": snapshot.secret_ref,
        },
    )
    emitter_config = EmitterConfig(
        emitter_entity_id=emitter.entity_id,
        emission_job_entity_id=uuid.UUID(job_id),
        run_configuration_entity_id=snapshot.entity_id,
        run_configuration_history_id=snapshot.history_id,
        run_configuration_version=snapshot.version,
        settings=snapshot.settings,
        secret_ref=snapshot.secret_ref,
        secret_data=secret_data,
    )

    # 3. Phase 1, the self-test (req-tap-cares-v0-emitter-27): the credential is checked before
    # arming is read or anything is sent; a self_test_only run stops here.
    if not _self_test_passes(cls, emitter, run, emitter_config, secret_data):
        return
    if job.run_mode == EmissionRunMode.SELF_TEST_ONLY.value:
        close_core(
            job_id,
            RunStatus.COMPLETE.value,
            reason="",
            report=self_test_report(passed=True, summary="Self-test passed; no delivery performed."),
            run=run,
        )
        return

    # 4. Arming against the present.
    config = cast("RunConfiguration", RunConfiguration.objects.get(entity_id=snapshot.entity_id))
    verdict = arming_verdict(config, emitter_version=identity["emitter_version"], source_hash=identity["source_hash"])
    dry_run = job.dry_run or bool(verdict)
    reason = job.dry_run_reason if job.dry_run else verdict
    _patch(job_id, {"dry_run": dry_run, "dry_run_reason": reason})

    # 5. The plugin's work, and the close. The emitter reports through its context; core seals the
    # report and reads nothing off the instance (req-tap-cares-run-report-2).
    ctx = EmissionContext(
        job_id,
        on_declare=_persist_declaration(job_id),
        on_progress=run_progress.publisher(job_id),
        dry_run=dry_run,
        deadline_at=deadline_at,
        owner_slug=emitter.emitter_registry.split(":", 1)[0],
        secret_data=secret_data,
    )
    # The handle seals this report if anything escapes the block: a shutdown or cancellation (a
    # BaseException) closes the run failed / cancelled, masked with the envelope data the context
    # carries, and propagates as itself, so the worker stops as it was told to.
    run.report = ctx.report
    failure: str | None = None
    failure_kind = FAILURE_ERROR
    try:
        cls(emitter_config).emit(ctx)
    except Exception as exc:
        failure = safe_exception_text(exc, [secret_data])
        failure_kind = str(getattr(exc, "failure_kind", "") or FAILURE_ERROR)
    if failure is not None:
        # Closed outside the handler, so an error in the close cannot chain the emitter's exception in.
        close_sealed(
            job_id,
            seal(ctx.report, raised=True, raised_kind=failure_kind, failure=failure, extra_values=[secret_data]),
            run=run,
        )
        # Raised so the queue records the task failed, but scrubbed and without the original as its
        # cause: the queue logs a traceback and stores the text, and the emitter's own message may
        # echo its credential (req-tap-cares-v0-emitter-13, req-tap-cares-secrets-masker-5).
        raise EmissionFailed(failure) from None
    # A normal return closes `complete`; the delivery result is the conclusion, and the destination
    # scope must agree with the outcome (req-tap-cares-run-conclusion-7, -8).
    fresh = EmissionJob.objects.get(entity_id=job_id)
    outcome = derive_outcome(fresh.sends or [], fresh.delivery_conclusion or {})
    sealed = seal(ctx.report, outcome=outcome, dry_run=dry_run, extra_values=[secret_data])
    close_sealed(job_id, sealed, run=run)
