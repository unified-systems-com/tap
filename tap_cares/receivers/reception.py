"""The opt-in reception job of an API route (req-tap-cares-receiver-record; ruling l1, tap#1766).

A route whose write mints run-keyed nodes (a type whose natural key is ``run_id``) needs a run to key
them by. It opens one with :func:`reception`::

    with reception(request, api_label="validation_sample") as r:
        r.submit_grift(document)

The first ``submit_grift`` opens the request's ``ReceptionJob``, as the shared receiver actor on a
lifecycle batch of its own, with a ``HAS_RECEPTION_JOB`` edge from the label's ``Receiver`` node. Each
import stamps ``tap_run_id`` on the ``RunMinted`` nodes, runs as ``request.user`` (the user ``tap_auth`` resolved
the request's credential to), and is authorized once at its top for ``grid.import_grift``. The job is
closed when the block exits: ``complete`` when every batch landed and the block returned, ``failed``
otherwise. A block that writes nothing opens no job.

An API write's batch is to carry its credential's provenance (``tap_auth.credential``), tap_auth's
follow-up to contract #2, not built yet; the job adds only its own id, under ``metadata.reception``.

Spec: tap_cares/specs/spec-tap-cares-receiver.md
"""

from __future__ import annotations

import contextlib
import logging
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any, Final, cast

from django.db import transaction

from tap_cares.receivers.nodes import RECORD_RECEPTIONS
from tap_cares.run_lifecycle import RunHandle, count_rows_written
from tap_cares.run_record import RECEPTION_KEY, RUN_CONFIGURATION_KEY

logger = logging.getLogger(__name__)

#: The source of every reception's lifecycle batch (the mop-up seals abandoned ones by it).
LIFECYCLE_BATCH_SOURCE: Final = "tap_cares.reception"
#: A job's failure reason when its block raised.
REASON_HANDLER_RAISED: Final = "handler_raised"
#: A job's failure reason when a batch it submitted was rejected.
REASON_BATCH_REJECTED: Final = "batch_rejected"
#: Methods that never write: Django's CSRF check exempts them, so a write on one is refused.
SAFE_METHODS: Final = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


class WriteOnSafeMethodError(RuntimeError):
    """A reception was asked to write on a safe method."""


class _ReceptionHandle(RunHandle):
    """The reception's run handle: its counts are reception bookkeeping, written as the receiver actor.

    ``count_landing`` runs inside each landed batch's own transaction (the batch is the caller's); the
    count it writes is the job's lifecycle, so it is attributed to ``tap_cares.receiver`` on the job's
    lifecycle batch.
    """

    def __init__(self, run_type: type[Any], run_id: uuid.UUID, *, actor: Any, lifecycle_batch_id: str) -> None:
        super().__init__(run_type, run_id)
        self.actor = actor
        self.lifecycle_batch_id = lifecycle_batch_id

    def count_landing(self, batch_entity_id: str, rows: int) -> None:
        from tap_auth.actors import acting_as
        from tap_grid.write_identity import outside_run_scope

        # Called from inside the reception's write scope (its batches are the reception's), but the
        # count is core's record of the run, written under the identity its lifecycle batch was
        # opened with: the receiver actor.
        with acting_as(self.actor, batch_id=self.lifecycle_batch_id), outside_run_scope():
            count_rows_written(self.run_type, self.run_id, rows)


def _route_stamp(
    configuration_id: uuid.UUID | None,
) -> tuple[dict[str, Any] | None, dict[str, str], dict[str, str]]:
    """A route configuration's batch record and its dimension stamp, read together at the import.

    Returns ``(None, {}, {})`` for a route with no configuration. Otherwise the ``run_configuration``
    batch metadata (the configuration, the revision read here, and the applied stamp or ``"none"``),
    the stamp by dimension id, and the keys the previous revision stamped and this one does not. A reception pins no revision at a run start as a collector does,
    so the revision is the one current when this submission is imported.

    Raises:
        ValueError: The stored stamp no longer resolves; the submission is refused before anything
            is written, naming every member at fault.
    """
    if configuration_id is None:
        return None, {}, {}
    from tap_cares.models import RunConfiguration
    from tap_cares.run_record import STAMP_DIMENSIONS_KEY, STAMP_NONE
    from tap_cares.stamp_dimensions import dropped_since_previous_revision, resolved_stamp

    from django.db import transaction

    from tap_grid.models import Entity

    # The version, the revision and its stamp are read under the configuration's row lock, as a
    # run's snapshot reads them, so an edit that commits while this runs cannot pair one revision's
    # version with another's id or stamp.
    with transaction.atomic():
        locked = Entity.objects.select_for_update(no_key=True).filter(pk=configuration_id).first()
        if locked is None or not RunConfiguration.objects.filter(entity_id=configuration_id).exists():
            return None, {}, {}
        version = locked.version
        revision = (
            RunConfiguration.history.model.objects.filter(entity_id=configuration_id)
            .order_by("-history_id")
            .values_list("history_id", "stamp_dimensions")
            .first()
        )
    if revision is None:
        return None, {}, {}
    history_id, raw = revision
    stamp = resolved_stamp(raw)
    return (
        {
            "entity_id": str(configuration_id),
            "history_id": history_id,
            "version": version,
            STAMP_DIMENSIONS_KEY: dict(stamp) or STAMP_NONE,
        },
        stamp,
        dropped_since_previous_revision(configuration_id, history_id, stamp),
    )


class Reception:
    """One request's reception: the route's only grid-write path while it is open.

    TAP-IMPLEMENTS: req-tap-cares-receiver-record@e02c82ebdb0f/47849b308452 (enforcement) — a reception that writes gets one
        ReceptionJob, opened by its first submission and locked through each batch's commit.
    """

    def __init__(self, request: Any, *, api_label: str) -> None:
        from tap_auth.audit import request_id

        self.request = request
        self.api_label = api_label
        self.method = str(getattr(request, "method", "") or "").upper()
        self.correlation_id = request_id(request)
        self.batches_committed: list[str] = []
        self.batches_rejected: list[dict[str, str]] = []
        self.unidentified_batches = 0
        self._job: _ReceptionHandle | None = None
        # Set when the block exits: a retained reception never opens a job no block will close (#1807 review).
        self._closed = False
        # A submission that raised, kept so a route that catches it still closes its job failed (#1807 review).
        self._submit_error: BaseException | None = None
        # What the route configuration's dimension stamp replaced, for the job's report at close
        # (req-tap-cares-runconfig-stamp-dimensions-11, -12).
        self._stamp_diagnostics: list[tuple[str, str, str, str, dict[str, Any]]] = []

    @property
    def job_id(self) -> uuid.UUID | None:
        """The open job's id, or ``None`` while nothing has been submitted."""
        return self._job.run_id if self._job is not None else None

    def submit_grift(
        self,
        document: dict[str, Any] | str | bytes,
        *,
        dangling_edge_mode: str = "strict",
        on_rejection: str = "abort",
    ) -> Any:
        """Import one GRIFT document as this request's write, opening the job on the first call.

        Authorized once at its top for ``grid.import_grift`` as ``request.user`` (Q69). Refused on a safe
        method before anything opens. With ``on_rejection="abort"`` a rejection raises
        ``GriftRejectedError`` after what landed is committed and counted; with ``"return"`` the route gets
        the result, and the job is still recorded as rejected.
        """
        from tap_auth.capabilities import IMPORT_GRIFT_CAPABILITY
        from tap_auth.enforcement import authorized
        from tap_cares.exceptions import GriftRejectedError
        from tap_cares.receivers.nodes import route_configuration_id
        from tap_cares.run_record import stamp_document
        from tap_grid.caller_context import CallerContext, get_caller_context
        from tap_grid.write_identity import RUN_RECEIVER, run_write_scope

        if on_rejection not in ("abort", "return"):
            # Recorded like any other refused submission, so a route that catches its own bad argument after
            # an earlier write still closes its job failed (tap#1762 item 12).
            self._submit_error = ValueError(f"on_rejection is 'abort' or 'return', not {on_rejection!r}")
            raise self._submit_error
        if self._closed:
            raise RuntimeError("this reception's block has exited; a write after it would open a job nothing closes")
        if self.method in SAFE_METHODS:
            raise WriteOnSafeMethodError(
                f"a {self.method} request never writes (a safe method is CSRF-exempt); the reception refused it"
            )
        # The request's own caller context, as tap_auth's CallerContextMiddleware bound it (with the
        # credential's batch provenance); never replaced here, so the import is the caller's. With none
        # bound, one is built the middleware's way, carrying a bearer token's scope ceiling so it never
        # widens the token (req-tap-auth-oauth-scopes, SC1-SC6).
        from tap_auth.middleware import _scope_ceiling

        caller = get_caller_context() or CallerContext(
            user=self.request.user, scope_ceiling=_scope_ceiling(self.request)
        )
        # Everything from the authorization check on is recorded if it raises, before it propagates, so the
        # job closes failed even when the route catches it: a later submission denied at the check after an
        # earlier one landed included (#1807 review, rounds 1 and 2). The job still opens only after the check.
        try:
            with authorized(caller, IMPORT_GRIFT_CAPABILITY, operation="tap_cares.reception.import"):
                handle = self._open_job()
                configuration_id = route_configuration_id(self.api_label)
                # The route's configuration may stamp dimensions on what the reception writes. Its
                # revision and the applied stamp are recorded on each batch, as a collector's and an
                # action's are (req-tap-cares-runconfig-stamp-dimensions-6); a route with no
                # configuration records neither and stamps nothing.
                run_configuration, dimension_stamp, dropped = _route_stamp(configuration_id)
                batch_keys: dict[str, Any] = {
                    RECEPTION_KEY: {"job_id": str(handle.run_id), "api_label": self.api_label}
                }
                if run_configuration is not None:
                    batch_keys[RUN_CONFIGURATION_KEY] = run_configuration
                stamped = stamp_document(document, batch_keys)
                # The batches this import opens are the reception's: its route, the route's configuration
                # and its caller (req-grift-yield rule 1, owner ruling Q372, "caller plus config").
                with run_write_scope(
                    RUN_RECEIVER,
                    f"{self.api_label}:{self.api_label}",
                    configuration_id,
                    caller=getattr(self.request.user, "pk", None),
                    stamp=dimension_stamp,
                    stamp_dropped=dropped,
                ):
                    result = handle.submit_grift(stamped, dangling_edge_mode=dangling_edge_mode, on_rejection="return")
        except BaseException as exc:
            self._submit_error = exc
            raise
        from tap_cares.stamp_dimensions import stamp_diagnostics

        self._stamp_diagnostics.extend(stamp_diagnostics(result))
        landed = [str(b.batch_entity_id) for b in result.imported_batches if b.landed]
        skipped = {str(b.batch_entity_id) for b in result.skipped_batches}
        self.batches_committed.extend(landed)
        if result.errors:
            reason = str(getattr(result.errors[0], "code", "") or "rejected")
            named = False
            batch_ids, unidentified = _document_batch_ids(stamped)
            for batch_id in batch_ids:
                if batch_id not in landed and batch_id not in skipped:
                    self.batches_rejected.append({"batch": batch_id, "reason": reason})
                    named = True
            self.unidentified_batches += unidentified
            if unidentified or not named:
                self.batches_rejected.append({"batch": "", "reason": reason})
            if on_rejection == "abort":
                raise GriftRejectedError(
                    f"the reception's GRIFT import was rejected ({len(result.errors)} issue(s)); "
                    f"{len(landed)} batch(es) landed and were counted"
                )
        return result

    # -- core's own ---------------------------------------------------------

    def _caller_fields(self) -> dict[str, Any]:
        user = self.request.user
        credential = getattr(self.request, "tap_credential", None)
        return {
            "credential_kind": getattr(credential, "kind", "") or "session",
            "caller": getattr(user, "username", "") or "",
            "caller_id": getattr(user, "pk", None),
            "client": getattr(credential, "client_id", "") or "",
        }

    def _open_job(self) -> _ReceptionHandle:
        """Open the request's ``ReceptionJob`` once, as the receiver actor, on its own lifecycle batch."""
        if self._job is not None:
            return self._job
        from tap_auth.actors import RECEIVER, acting_as, get_builtin_actor
        from tap_auth.capabilities import WRITE_CAPABILITY
        from tap_auth.enforcement import authorized
        from tap_cares.models import Receiver, ReceptionJob
        from tap_cares.runs import SELF, open_run
        from tap_grid.batch import create_batch
        from tap_grid.caller_context import CallerContext
        from tap_grid.services import _create_edge_internal

        actor = get_builtin_actor(RECEIVER)
        label = self.api_label
        now = datetime.now(UTC).isoformat()
        caller = CallerContext(user=actor)
        with (
            acting_as(actor),
            authorized(
                caller,
                RECORD_RECEPTIONS,
                operation="tap_cares.reception.open",
                resource_type="tap_cares.reception",
                resource=self.correlation_id,
            ),
            transaction.atomic(),
        ):
            receiver = cast("Receiver | None", Receiver.objects.filter(api_label=label).first())
            if receiver is None:
                raise LookupError(f"route {label} has no Receiver node; reconcile_receiver_nodes runs at boot")
            with authorized(caller, WRITE_CAPABILITY, operation="tap_cares.reception.open_lifecycle_batch"):
                batch = create_batch(
                    name=f"Reception lifecycle: {label} @ {now}",
                    description=(
                        f"One reception's own bookkeeping for the route /api/{label}/: the ReceptionJob, its "
                        "HAS_RECEPTION_JOB edge, its counts and its close."
                    ),
                    source=LIFECYCLE_BATCH_SOURCE,
                    actor=actor,
                )
            batch_id = str(batch.entity_id)
            fields: dict[str, Any] = {
                "name": f"{receiver.name} {now}",
                "description": f"Reception {self.correlation_id} by the route /api/{label}/.",
                "api_label": label,
                "correlation_id": self.correlation_id,
                **self._caller_fields(),
            }
            with acting_as(actor, batch_id=batch_id):
                run_id = open_run(ReceptionJob, owner_job_id=SELF, **fields).run_id
                job = ReceptionJob.objects.get(entity_id=run_id)
                _create_edge_internal(  # TAP-AUTHZ-COV: authorized above for cares.record_receptions as the receiver actor; grid.write re-checked at the write backstop
                    from_entity=receiver.entity,
                    to_entity=job.entity,
                    edge_type="HAS_RECEPTION_JOB",
                    caller_context=_with_batch(caller, batch_id),
                )
        self._job = _ReceptionHandle(ReceptionJob, run_id, actor=actor, lifecycle_batch_id=batch_id)
        return self._job

    def close(self, raised: BaseException | None) -> None:
        """Close the job, if one opened. Never raises: a failed close is logged by its exception's class only.

        A submission that raised counts as the block raising, even when the route caught it.
        """
        self._closed = True
        if self._job is None:
            return
        try:
            self._close(raised if raised is not None else self._submit_error)
        except Exception as exc:
            logger.error(
                "[6d30] reception %s: closing ReceptionJob %s failed: %s",
                self.correlation_id,
                self._job.run_id,
                type(exc).__name__,
            )

    def _close(self, raised: BaseException | None) -> None:
        from tap_auth.actors import acting_as
        from tap_auth.capabilities import WRITE_CAPABILITY
        from tap_auth.enforcement import authorized
        from tap_cares.models import HandlerOutcome
        from tap_cares.run_report import core_report
        from tap_cares.runs import FAILURE_ERROR, RunStatus
        from tap_grid.batch import close_batch, fail_batch
        from tap_grid.caller_context import CallerContext
        from tap_grid.models import Batch

        handle = cast("_ReceptionHandle", self._job)
        outcome = HandlerOutcome.ERROR.value if raised is not None else HandlerOutcome.OK.value
        committed, rejected = list(self.batches_committed), list(self.batches_rejected)
        if raised is None and not rejected:
            status, conclusion, reason, failure_kind, failure = RunStatus.COMPLETE.value, "complete", "", "", ""
        else:
            status, conclusion = RunStatus.FAILED.value, "failed"
            if committed:
                reason = "partial_effect"
            elif raised is not None:
                reason = REASON_HANDLER_RAISED
            else:
                reason = REASON_BATCH_REJECTED
            if raised is not None:
                failure_kind = FAILURE_ERROR
                # The exception's class only: its message may carry request text, and the job is durable.
                failure = f"the route raised {type(raised).__name__}"
            else:
                failure_kind = REASON_BATCH_REJECTED
                failure = f"{len(rejected)} import rejection(s)"
            if self.unidentified_batches:
                failure += f"; {self.unidentified_batches} rejected batch(es) named no valid batch id"
        scope: dict[str, Any] = {"kind": "receiver", "key": self.api_label, "status": conclusion}
        if reason:
            scope["reason"] = reason
        report = core_report(
            summary=(
                f"Route /api/{self.api_label}/: {outcome}; {len(committed)} batch(es) committed, "
                f"{len(rejected)} rejected, {self.unidentified_batches} rejected batch(es) with no valid batch id."
            ),
            scopes=[scope],
            diagnostics=list(self._stamp_diagnostics),
            pointers={"batches_committed": committed, "batches_rejected": rejected},
        )
        actor = handle.actor
        # The job's close and its lifecycle batch's seal commit together: if the seal fails, the job stays
        # open too, so the mop-up later abandons it and seals the batch (seal_abandoned_reception_batches),
        # instead of a closed job beside a batch left open for good (#1807 review, Codex round 3).
        with (
            acting_as(actor, batch_id=handle.lifecycle_batch_id),
            authorized(
                CallerContext(user=actor),
                RECORD_RECEPTIONS,
                operation="tap_cares.reception.close",
                resource_type="tap_cares.reception",
                resource=self.correlation_id,
            ),
            transaction.atomic(),
        ):
            handle.close(
                status,
                conclusion=conclusion,
                conclusion_reason=reason,
                failure_kind=failure_kind,
                failure=failure,
                report=report,
                fields={"handler_outcome": outcome, "batches_committed": committed, "batches_rejected": rejected},
            )
            batch = cast("Batch | None", Batch.objects.filter(entity_id=handle.lifecycle_batch_id).first())
            if batch is not None:
                # The lifecycle batch closes on a complete conclusion and fails otherwise, as an action's does.
                with authorized(CallerContext(user=actor), WRITE_CAPABILITY, operation="tap_cares.reception.seal"):
                    if conclusion == "complete":
                        close_batch(batch)
                    else:
                        fail_batch(batch, f"Reception {status} / {reason}")


@contextlib.contextmanager
def reception(request: Any, *, api_label: str) -> Iterator[Reception]:
    """Open a reception for ``request`` on the route ``/api/<api_label>/``; close its job when the block exits.

    The exception a block raises is re-raised after the job is closed ``failed``.
    """
    current = Reception(request, api_label=api_label)
    try:
        yield current
    except BaseException as exc:
        current.close(exc)
        raise
    current.close(None)


def seal_abandoned_reception_batches() -> list[str]:
    """Fail each open reception lifecycle batch whose one ``ReceptionJob`` the mop-up closed; the ids sealed.

    A reception's lifecycle batch is sealed by its close. A job its dead web worker left running is
    closed ``abandoned`` by the mop-up, and nothing else is left to seal its batch, so the mop-up does it
    here, after its sweep of ``ReceptionJob``. Only a batch in which exactly one ``ReceptionJob`` was
    created, and that job closed by the mop-up, is sealed. Written as the shared receiver actor,
    authorized at its top for ``cares.record_receptions``.
    """
    from tap_auth.actors import RECEIVER, acting_as, get_builtin_actor
    from tap_auth.capabilities import READ_CAPABILITY, WRITE_CAPABILITY
    from tap_auth.enforcement import authorized
    from tap_cares.models import ReceptionJob
    from tap_cares.runs import ClosedBy, RunStatus
    from tap_grid.batch import fail_batch
    from tap_grid.caller_context import CallerContext
    from tap_grid.models import Batch, BatchStatus

    actor = get_builtin_actor(RECEIVER)
    caller = CallerContext(user=actor)
    sealed: list[str] = []
    with acting_as(actor), authorized(caller, READ_CAPABILITY, operation="tap_cares.reception.seal"):
        open_ids = [
            str(entity_id)
            for entity_id in Batch.objects.filter(source=LIFECYCLE_BATCH_SOURCE, status=BatchStatus.OPEN).values_list(
                "entity_id", flat=True
            )
        ]
        abandoned: list[tuple[str, Any]] = []
        for batch_id in open_ids:
            created = ReceptionJob.history.model.objects.filter(batch_id=batch_id, history_type="+")
            job_ids = sorted({str(entity_id) for entity_id in created.values_list("entity_id", flat=True)})
            if len(job_ids) != 1:
                continue
            closed = ReceptionJob.objects.filter(entity_id=job_ids[0], closed_by=ClosedBy.MOP_UP.value)
            job = cast(
                "Any",
                closed.exclude(status=RunStatus.RUNNING.value).first(),  # type: ignore[misc]  # django-stubs: BaseModel manager
            )
            if job is not None:
                abandoned.append((batch_id, job))
    for batch_id, job in abandoned:
        with (
            acting_as(actor),
            authorized(caller, RECORD_RECEPTIONS, operation="tap_cares.reception.seal"),
            authorized(caller, WRITE_CAPABILITY, operation="tap_cares.reception.seal"),
            transaction.atomic(),
        ):
            batch = cast("Batch | None", Batch.objects.select_for_update().filter(entity_id=batch_id).first())
            if batch is None or batch.status != BatchStatus.OPEN:
                continue
            fail_batch(batch, f"Reception {job.status} / {job.failure_kind or 'abandoned'}, closed by the mop-up")
            sealed.append(batch_id)
    return sealed


def _with_batch(caller: Any, batch_id: str) -> Any:
    from dataclasses import replace

    return replace(caller, batch_id=batch_id)


def _document_batch_ids(document: Any) -> tuple[list[str], int]:
    """The document's batch ids that are UUIDs, in canonical form, and how many batches name none.

    Only a value that parses as a UUID is kept, in its canonical form; any other value (or none) is never
    recorded, only counted, since the ids go into the durable job.
    """
    if not isinstance(document, dict):
        return [], 0
    batches = document.get("batches")
    if not isinstance(batches, list):
        return [], 0
    out: list[str] = []
    unidentified = 0
    for batch in batches:
        entity = batch.get("batch_entity") if isinstance(batch, dict) else None
        value = entity.get("entity_id") if isinstance(entity, dict) else None
        try:
            out.append(str(uuid.UUID(value)) if isinstance(value, str) else "")
        except ValueError:
            out.append("")
        if not out[-1]:
            out.pop()
            unidentified += 1
    return out, unidentified
