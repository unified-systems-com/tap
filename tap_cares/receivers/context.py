"""The reception context: core-owned, one per request (req-tap-cares-receiver-context).

Its calls are the vocabulary every receiver and authenticator uses, named the same for every
receiver so records read alike:

- ``authenticated`` / ``authn_failed``: the authenticator's verdict, exactly once;
- ``authorize``: authorizes the bound caller through ``tap_auth.policy``, once, at the top of
  whatever the handler is about to do;
- ``operation``: names what the request is doing;
- ``payload_rejected``: the handler refuses the request on what it carries, and answers a ``4xx`` of its
  choosing (``400`` or ``422`` for the payload, ``403`` for a header it refuses);
- ``answer``: the handler's reply (status, body, content type), sent by the protocol handler;
- ``respond``: what was answered, as sizes; called by the protocol handler, not by plugin code;
- ``submit_grift``: the only grid-write path; opens the request's ``ReceptionJob`` on first use;
- ``reception_job_id``: the open job's id, or ``None``.

Labels (an ``authn_failed`` reason, an ``operation`` label, a ``payload_rejected`` reason) are
recorded as given only when they are in the receiver's ``LABELS`` or core's conventions and match
the label pattern; anything else is recorded ``invalid_label``, so no request text reaches a record.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final, cast

from django.db import transaction

from tap_cares.receivers.protocols import LABEL_PATTERN
from tap_cares.run_lifecycle import RunHandle, count_rows_written
from tap_cares.run_record import RECEIVER_KEY, RECEPTION_KEY

if TYPE_CHECKING:
    from tap_cares.receivers.registry import ReceiverRegistration
    from tap_cares.receivers.serving import ServingSnapshot

logger = logging.getLogger(__name__)

PRINCIPAL_TAP_USER: Final = "tap_user"
PRINCIPAL_EXTERNAL: Final = "external"
PRINCIPAL_KINDS: Final = (PRINCIPAL_TAP_USER, PRINCIPAL_EXTERNAL)

#: What a label is recorded as when it is not in the vocabulary or not label-shaped.
INVALID_LABEL: Final = "invalid_label"
NO_VERDICT: Final = "no_verdict"

#: The authentication failure reasons core knows (an open list with conventions).
AUTHN_REASONS: Final = frozenset(
    {"missing", "malformed", "expired", "revoked", "wrong_audience", "bad_signature", "replay", "unknown_principal"}
    | {NO_VERDICT}
)

#: The request outcomes this version reports (req-tap-cares-receiver-record). ``rate_limited``,
#: ``busy``, ``deadline_exceeded`` and ``client_disconnected`` come with the Backlog serving lockdown.
OUTCOME_OK: Final = "ok"
OUTCOME_INACTIVE: Final = "inactive"
OUTCOME_METHOD_NOT_ALLOWED: Final = "method_not_allowed"
OUTCOME_TOO_LARGE: Final = "too_large"
OUTCOME_UNAUTHENTICATED: Final = "unauthenticated"
OUTCOME_DENIED: Final = "denied"
OUTCOME_REJECTED: Final = "rejected"
OUTCOME_ERROR: Final = "error"
OUTCOMES: Final = frozenset(
    {
        OUTCOME_OK,
        OUTCOME_INACTIVE,
        OUTCOME_METHOD_NOT_ALLOWED,
        OUTCOME_TOO_LARGE,
        OUTCOME_UNAUTHENTICATED,
        OUTCOME_DENIED,
        OUTCOME_REJECTED,
        OUTCOME_ERROR,
    }
)

#: The finished record's reason when the handler returned without answering: a handler error, on the
#: job as on the record (#1741 review).
REASON_NO_ANSWER: Final = "no_answer"

#: Core's own conventions: always allowed beside a receiver's ``LABELS``.
CORE_LABELS: Final = AUTHN_REASONS | OUTCOMES | frozenset(
    {"stale", "origin_not_allowed", "header_body_mismatch", "unknown_tool", REASON_NO_ANSWER}
)

#: The source of a reception's lifecycle batch.
LIFECYCLE_BATCH_SOURCE: Final = "tap_cares.reception"

#: The finished record's reason, and the job's conclusion reason, when a GRIFT import was rejected.
REASON_BATCH_REJECTED: Final = "batch_rejected"

#: The HTTP methods defined as safe (RFC 9110, section 9.2.1). Django's CSRF check exempts them, so a
#: request using one never writes: `ctx.submit_grift` refuses it, for every receiver (#1741 review).
SAFE_METHODS: Final = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


class WriteOnSafeMethodError(RuntimeError):
    """``ctx.submit_grift`` was called while handling a safe-method request (GET, HEAD, OPTIONS, TRACE)."""



class VerdictError(RuntimeError):
    """An authenticator reported nothing, or more than one verdict, or a malformed one."""


@dataclass
class Verdict:
    ok: bool
    reason: str = ""
    principal_kind: str = ""
    principal: Any = None
    delegator: str = ""
    client: str = ""
    scopes: tuple[str, ...] | None = None
    # An id for the credential, never the secret; kept out of repr all the same.
    credential_handle: str = field(default="", repr=False)


@dataclass(frozen=True)
class Answer:
    """The handler's reply, which the protocol handler sends."""

    status: int
    body: bytes = field(repr=False)
    content_type: str


def _text(value: Any) -> str:
    return "" if value is None else str(value)


class _ReceptionHandle(RunHandle):
    """The reception's run handle: its counts are reception bookkeeping, written as the receiver actor.

    ``count_landing`` runs inside each landed batch's own transaction (the batch is the bound
    caller's); the count it writes is the job's lifecycle, so it is attributed to
    ``tap_cares.receiver`` on the job's lifecycle batch (req-tap-cares-receiver-record-5).
    """

    def __init__(self, run_type: type[Any], run_id: uuid.UUID, *, actor: Any, lifecycle_batch_id: str) -> None:
        super().__init__(run_type, run_id)
        self._actor = actor
        self._lifecycle_batch_id = lifecycle_batch_id

    def count_landing(self, batch_entity_id: str, rows: int) -> None:
        from tap_auth.actors import acting_as

        with acting_as(self._actor, batch_id=self._lifecycle_batch_id):
            count_rows_written(self.run_type, self.run_id, rows)


class ReceptionContext:
    """One request's context. Built by the gate; handed to the authenticator and then the handler.

    TAP-IMPLEMENTS: req-tap-cares-receiver-context@f62c2e2d48ae/1c76ef9639d5 (enforcement) — the fixed vocabulary of a
        reception, every label held to the declared vocabulary and the label pattern.
    """

    def __init__(
        self,
        *,
        registration: ReceiverRegistration,
        snapshot: ServingSnapshot,
        correlation_id: str,
        handler_labels: frozenset[str],
        method: str,
    ) -> None:
        self.registration = registration
        self.snapshot = snapshot
        self.correlation_id = correlation_id
        # The request's HTTP method: a safe one never writes (`submit_grift`).
        self.method = method.upper()
        self._vocabulary = frozenset(registration.cls.LABELS) | handler_labels | CORE_LABELS
        self._verdicts: list[Verdict] = []
        self._phase = "authenticate"
        self.operations: list[str] = []
        self.rejection: str = ""
        self.denied = False
        self.answer_given: Answer | None = None
        self.status: int | None = None
        self.in_bytes = 0
        self.out_bytes = 0
        self.bound_actor: Any = None
        # The raw body, set by the gate after authentication succeeded (step 5), never before.
        self.body: bytes | None = None
        # The reception's run, opened on the first submission.
        self._job: _ReceptionHandle | None = None
        self.batches_committed: list[str] = []
        self.batches_rejected: list[dict[str, str]] = []
        # True once any submitted import came back with errors, whether or not a batch id names it:
        # a document-level rejection has none (#1741 review).
        self.import_rejected = False
        # Batches of a rejected document that named no valid (UUID) id: counted, never recorded by
        # the text they gave (#1741 review).
        self.unidentified_batches = 0

    # -- labels -------------------------------------------------------------

    def label(self, value: Any) -> str:
        """``value`` as recorded: as given when declared and label-shaped, else ``invalid_label``."""
        if isinstance(value, str) and value in self._vocabulary and LABEL_PATTERN.fullmatch(value):
            return value
        return INVALID_LABEL

    # -- the authenticator's verdict -----------------------------------------

    def authenticated(
        self,
        principal_kind: str,
        principal: Any,
        *,
        delegator: Any = None,
        client: Any = None,
        scopes: Any = None,
        credential_handle: Any = None,
    ) -> None:
        """The success verdict. ``principal_kind`` is ``tap_user`` (``principal`` a User) or ``external``."""
        self._require_phase("authenticate", "authenticated")
        self._verdicts.append(
            Verdict(
                ok=True,
                principal_kind=principal_kind,
                principal=principal,
                delegator=_text(delegator),
                client=_text(client),
                scopes=None if scopes is None else tuple(str(s) for s in scopes),
                credential_handle=_text(credential_handle),
            )
        )

    def authn_failed(self, reason: Any) -> None:
        """The failure verdict, with a reason from the open list (or the receiver's ``LABELS``)."""
        self._require_phase("authenticate", "authn_failed")
        self._verdicts.append(Verdict(ok=False, reason=self.label(reason)))

    def settle_verdict(self) -> Verdict:
        """The one verdict, for the gate. Neither, both, or a malformed success is ``no_verdict``."""
        from django.contrib.auth.models import AbstractBaseUser

        self._phase = "handle"
        if len(self._verdicts) != 1:
            return Verdict(ok=False, reason=NO_VERDICT)
        verdict = self._verdicts[0]
        if not verdict.ok:
            return verdict
        if verdict.principal_kind == PRINCIPAL_TAP_USER and isinstance(verdict.principal, AbstractBaseUser):
            return verdict
        if verdict.principal_kind == PRINCIPAL_EXTERNAL and isinstance(verdict.principal, str) and verdict.principal:
            return verdict
        return Verdict(ok=False, reason=NO_VERDICT)

    # -- what the handler calls ----------------------------------------------

    def operation(self, label: Any) -> None:
        """Name what the request is doing; recorded in order."""
        self._require_phase("handle", "operation")
        self.operations.append(self.label(label))

    def payload_rejected(self, reason: Any) -> None:
        """The handler refuses the request on what it carries; it then answers a ``4xx`` and writes nothing."""
        self._require_phase("handle", "payload_rejected")
        self.rejection = self.label(reason)

    def answer(self, status: int, body: bytes = b"", *, content_type: str) -> None:
        """The handler's reply, sent by the protocol handler once ``handle`` returns. Given once."""
        self._require_phase("handle", "answer")
        if self.answer_given is not None:
            raise RuntimeError("the handler already answered this request")
        if type(status) is not int or not 100 <= status <= 599:
            raise ValueError(f"status must be an HTTP status integer, not {status!r}")
        if not isinstance(body, bytes):
            raise TypeError("body must be bytes")
        if not isinstance(content_type, str) or not content_type:
            raise ValueError("content_type must be stated")
        self.answer_given = Answer(status=status, body=body, content_type=content_type)

    def authorize(self, operation: Any, capability: str) -> None:
        """Authorize the bound caller for ``capability``, once, at the top of ``operation``.

        Raises the policy's denial; its denial log line carries this request's correlation id as its
        resource (req-tap-cares-receiver-context-2).
        """
        from tap_auth import policy
        from tap_auth.errors import AuthzError
        from tap_grid.caller_context import get_caller_context

        self._require_phase("handle", "authorize")
        label = self.label(operation)
        try:
            policy.authorize(
                get_caller_context(),
                capability,
                operation=f"tap_cares.reception.{label}",
                resource_type="tap_cares.reception",
                resource=self.correlation_id,
            )
        except AuthzError:
            self.denied = True
            raise

    def respond(self, status: int, in_bytes: int, out_bytes: int) -> None:
        """What was answered, as sizes. Called by the protocol handler, not by plugin code."""
        self.status = status
        self.in_bytes = in_bytes
        self.out_bytes = out_bytes

    @property
    def reception_job_id(self) -> uuid.UUID | None:
        return self._job.run_id if self._job is not None else None

    def submit_grift(
        self,
        document: dict[str, Any] | str | bytes,
        *,
        dangling_edge_mode: str = "strict",
        on_rejection: str = "abort",
    ) -> Any:
        """Import one GRIFT document as this request's write; the only grid-write path.

        The first call opens the request's ``ReceptionJob`` (as the receiver actor, on its own
        lifecycle batch). Each batch carries ``metadata.receiver`` and ``metadata.reception``. The
        import runs as the bound caller and is authorized once at its top (``grid.import_grift``).
        The job's row lock is held from before the import through its commit, so nothing can close
        the job mid-commit, and the rows each landed batch wrote are counted inside that batch's own
        transaction (owner ruling 2026-12-05, Q78a). With ``on_rejection="abort"`` a rejection raises
        ``GriftRejectedError`` after what landed is committed, counted and recorded; with ``"return"``
        the handler gets the result and its errors, and the reception is recorded as rejected all the
        same (its job ``failed``, its finished record ``error`` / ``batch_rejected``).

        Refused on a safe method (GET, HEAD, OPTIONS, TRACE), before anything opens, for every
        receiver: Django's CSRF check exempts safe methods, so a write on one would be a cross-site
        write for a session receiver (#1741 review).

        TAP-IMPLEMENTS: req-tap-cares-receiver-record@dd2f5563f15d/4ff6bd620103 (enforcement) — a request that writes gets one
            ReceptionJob, opened by its first submission and locked through each batch's commit.
        """
        from tap_cares.exceptions import GriftRejectedError
        from tap_cares.run_record import stamp_document

        self._require_phase("handle", "submit_grift")
        if on_rejection not in ("abort", "return"):
            raise ValueError(f"on_rejection is 'abort' or 'return', not {on_rejection!r}")
        if self.method in SAFE_METHODS:
            raise WriteOnSafeMethodError(
                f"ctx.submit_grift refused: a {self.method} request never writes (a safe method is CSRF-exempt)"
            )
        handle = self._open_job()
        stamped = stamp_document(document, self._batch_stamp(handle.run_id))
        result = handle.submit_grift(stamped, dangling_edge_mode=dangling_edge_mode, on_rejection="return")
        landed = [str(b.batch_entity_id) for b in result.imported_batches if b.landed]
        skipped = {str(b.batch_entity_id) for b in result.skipped_batches}
        self.batches_committed.extend(landed)
        if result.errors:
            self.import_rejected = True
            reason = str(getattr(result.errors[0], "code", "") or "rejected")
            named = False
            batch_ids, unidentified = _document_batch_ids(stamped)
            for batch_id in batch_ids:
                if batch_id not in landed and batch_id not in skipped:
                    self.batches_rejected.append({"batch": batch_id, "reason": reason})
                    named = True
            self.unidentified_batches += unidentified
            if unidentified or not named:
                # Rejected with no valid batch id to name it by (a document-level error, or batches
                # whose id is not a UUID): listed with an empty id, and the batches counted.
                self.batches_rejected.append({"batch": "", "reason": reason})
            if on_rejection == "abort":
                raise GriftRejectedError(
                    f"the reception's GRIFT import was rejected ({len(result.errors)} issue(s)); "
                    f"{len(landed)} batch(es) landed and were counted"
                )
        return result

    # -- core's own ---------------------------------------------------------

    def _require_phase(self, phase: str, call: str) -> None:
        if self._phase != phase:
            raise RuntimeError(f"ctx.{call} is called by the {'authenticator' if phase == 'authenticate' else 'handler'}")

    def _actor(self) -> Any:
        from tap_auth.actors import RECEIVER, get_builtin_actor

        return get_builtin_actor(RECEIVER)

    def _caller_fields(self) -> dict[str, Any]:
        verdict = self._verdicts[0] if len(self._verdicts) == 1 else Verdict(ok=False)
        user = verdict.principal if verdict.principal_kind == PRINCIPAL_TAP_USER else None
        return {
            "principal_kind": verdict.principal_kind,
            "caller": getattr(user, "username", "") if user is not None else "",
            "caller_id": getattr(user, "pk", None) if user is not None else None,
            "delegator": verdict.delegator,
            "client": verdict.client,
            "scopes": None if verdict.scopes is None else list(verdict.scopes),
            "external_principal": verdict.principal if verdict.principal_kind == PRINCIPAL_EXTERNAL else "",
        }

    def _code_identity(self) -> dict[str, Any]:
        from tap_cares.run_record import code_identity

        return code_identity(self.registration.cls, self.registration.key, version_attr="RECEIVER_VERSION")

    def _batch_stamp(self, job_id: uuid.UUID) -> dict[str, Any]:
        identity = self._code_identity()
        caller = self._caller_fields()
        return {
            RECEIVER_KEY: {
                "registry_key": self.registration.key,
                "receiver_version": identity.get("receiver_version"),
                "plugin_slug": identity.get("plugin_slug", ""),
                "plugin_release": identity.get("plugin_release", ""),
            },
            RECEPTION_KEY: {
                "job_id": str(job_id),
                "correlation_id": self.correlation_id,
                # The actor the handler ran as: the authenticated TAP user, or `tap_cares.receiver`.
                "receiver_actor": getattr(self.bound_actor, "username", "") or "",
                "principal_kind": caller["principal_kind"],
                "caller": caller["caller"],
                "delegator": caller["delegator"],
                "client": caller["client"],
                "scopes": caller["scopes"],
                "external_principal": caller["external_principal"],
            },
        }

    def _open_job(self) -> _ReceptionHandle:
        """Open the request's ``ReceptionJob`` once, as the receiver actor, on its own lifecycle batch."""
        if self._job is not None:
            return self._job
        from tap_auth.actors import acting_as
        from tap_auth.capabilities import WRITE_CAPABILITY
        from tap_auth.enforcement import authorized
        from tap_cares.models import ReceptionJob, Receiver
        from tap_cares.receivers.registry import RECORD_RECEPTIONS
        from tap_cares.runs import SELF, open_run
        from tap_grid.batch import create_batch
        from tap_grid.caller_context import CallerContext
        from tap_grid.services import _create_edge_internal

        actor = self._actor()
        key = self.registration.key
        identity = self._code_identity()
        config = self.snapshot.config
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
            receiver = Receiver.objects.filter(receiver_registry=key).first()
            if receiver is None:
                raise LookupError(f"receiver {key} has no Receiver node; reconcile_receiver_nodes runs at boot")
            with authorized(caller, WRITE_CAPABILITY, operation="tap_cares.reception.open_lifecycle_batch"):
                batch = create_batch(
                    name=f"Reception lifecycle: {key} @ {now}",
                    description=(
                        f"One reception's own bookkeeping for receiver {key}: the ReceptionJob, its "
                        "HAS_RECEPTION_JOB edge, its counts and its close."
                    ),
                    source=LIFECYCLE_BATCH_SOURCE,
                    actor=actor,
                )
            batch_id = str(batch.entity_id)
            fields: dict[str, Any] = {
                "name": f"{self.registration.name} {now}",
                "description": f"Reception {self.correlation_id} by receiver {key}.",
                "receiver_registry": key,
                "receiver_version": identity.get("receiver_version"),
                "source_hash": identity.get("source_hash", ""),
                "plugin_slug": identity.get("plugin_slug", ""),
                "plugin_release": identity.get("plugin_release", ""),
                "plugin_commit": identity.get("plugin_commit", ""),
                "correlation_id": self.correlation_id,
                # The scopes go on the record and the batches, not the job (req-tap-cares-receiver-record).
                **{k: v for k, v in self._caller_fields().items() if k != "scopes"},
            }
            if config is not None and config.run_configuration_entity_id is not None:
                fields["run_configuration_id"] = str(config.run_configuration_entity_id)
                fields["run_configuration_history_id"] = config.run_configuration_history_id
                fields["run_configuration_version"] = config.run_configuration_version
            with acting_as(actor, batch_id=batch_id):
                run_id = open_run(ReceptionJob, owner_job_id=SELF, **fields).run_id
                job = ReceptionJob.objects.get(entity_id=run_id)
                _create_edge_internal(  # TAP-AUTHZ-COV: authorized above for cares.record_receptions as the receiver actor; grid.write re-checked at the write backstop
                    from_entity=receiver.entity,
                    to_entity=job.entity,
                    edge_type="HAS_RECEPTION_JOB",
                    caller_context=replace_batch(caller, batch_id),
                )
        self._job = _ReceptionHandle(ReceptionJob, run_id, actor=actor, lifecycle_batch_id=batch_id)
        return self._job

    def close_job(self, *, handler_raised: BaseException | None, no_answer: bool, denied: bool = False) -> None:
        """Close the request's ``ReceptionJob``, if one opened, when the handler returns or raises.

        The conclusions (req-tap-cares-receiver-record): every batch committed and the handler
        returned ``ok``: ``complete``. A batch committed and then the handler raised, returned
        without answering (``no_answer``), was denied by ``ctx.authorize`` (``denied``, whether or not
        the handler caught the denial and answered), or a later batch was rejected: ``failed`` /
        ``partial_effect``. Nothing committed and the handler failed or a batch was rejected:
        ``failed`` with the handler's outcome (``error``) or ``batch_rejected``. The gate decides
        ``no_answer`` and ``denied`` before calling this, so the job and the finished record agree.
        Written as the receiver actor on the lifecycle batch, which is closed on ``complete`` and
        failed otherwise. Never raises: a close that fails is logged by its exception's class only,
        since a write's error can carry the values being written (#1741 review, round 3).
        """
        if self._job is None:
            return
        try:
            self._close_job(handler_raised, no_answer=no_answer, denied=denied)
        except Exception as exc:
            logger.error(
                "[3e71] reception %s: closing ReceptionJob %s failed: %s",
                self.correlation_id,
                self._job.run_id,
                type(exc).__name__,
            )

    def _failure_kind(self, handler_raised: BaseException) -> str:
        """The failure code a handler's exception may set, kept only when it is a declared label.

        An exception's ``failure_kind`` is plugin data: recorded as given only when it is in the
        receiver's ``LABELS`` or core's conventions and label-shaped, as every reason a receiver
        reports is (req-tap-cares-receiver-context); anything else is recorded ``error``. The
        exception's message and any other text are never kept (#1741 review, round 3).
        """
        from tap_cares.runs import FAILURE_ERROR

        given = getattr(handler_raised, "failure_kind", None)
        if not given:
            return FAILURE_ERROR
        recorded = self.label(given)
        return FAILURE_ERROR if recorded == INVALID_LABEL else recorded

    def _close_job(self, handler_raised: BaseException | None, *, no_answer: bool, denied: bool = False) -> None:
        from tap_auth.actors import acting_as
        from tap_auth.capabilities import WRITE_CAPABILITY
        from tap_auth.enforcement import authorized
        from tap_cares.models import HandlerOutcome
        from tap_cares.receivers.registry import RECORD_RECEPTIONS
        from tap_cares.run_report import core_report
        from tap_cares.runs import FAILURE_ERROR, RunStatus
        from tap_grid.batch import close_batch, fail_batch
        from tap_grid.caller_context import CallerContext
        from tap_grid.models import Batch

        if self._job is None:
            raise RuntimeError("the reception has no open ReceptionJob to close")
        handle = self._job
        # A denial the handler caught is still a failed step: what it was denied did not happen
        # (#1741 review, round 3), so the job is never `complete` after one.
        handler_failed = handler_raised is not None or no_answer or denied
        outcome = HandlerOutcome.ERROR.value if handler_failed else HandlerOutcome.OK.value
        committed, rejected = list(self.batches_committed), list(self.batches_rejected)
        if not handler_failed and not rejected and not self.import_rejected:
            status, conclusion, reason, failure_kind, failure = RunStatus.COMPLETE.value, "complete", "", "", ""
        else:
            status, conclusion = RunStatus.FAILED.value, "failed"
            if committed:
                reason = "partial_effect"
            elif handler_failed:
                reason = outcome
            else:
                reason = REASON_BATCH_REJECTED
            if denied:
                failure_kind = OUTCOME_DENIED
                failure = "the handler was denied by ctx.authorize"
            elif handler_raised is not None:
                failure_kind = self._failure_kind(handler_raised)
                # The handler's exception class only: its message may carry payload text, and the job
                # is durable (#1741 review). The traceback stays out of the record too.
                failure = f"the handler raised {type(handler_raised).__name__}"
            elif no_answer:
                failure_kind = FAILURE_ERROR
                failure = f"the handler returned without answering ({REASON_NO_ANSWER})"
            else:
                failure_kind = REASON_BATCH_REJECTED
                failure = f"{len(rejected)} import rejection(s)"
            if self.unidentified_batches:
                failure += f"; {self.unidentified_batches} rejected batch(es) named no valid batch id"
        scope = {"kind": "receiver", "key": self.registration.key, "status": conclusion}
        if reason:
            scope["reason"] = reason
        report = core_report(
            summary=(
                f"Receiver {self.registration.key}: handler {outcome}; {len(committed)} batch(es) committed, "
                f"{len(rejected)} rejected, {self.unidentified_batches} rejected batch(es) with no valid batch id."
            ),
            scopes=[scope],
            pointers={"batches_committed": committed, "batches_rejected": rejected},
        )
        actor = handle._actor
        with (
            acting_as(actor, batch_id=handle._lifecycle_batch_id),
            authorized(
                CallerContext(user=actor),
                RECORD_RECEPTIONS,
                operation="tap_cares.reception.close",
                resource_type="tap_cares.reception",
                resource=self.correlation_id,
            ),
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
            batch = cast("Batch | None", Batch.objects.filter(entity_id=handle._lifecycle_batch_id).first())
            if batch is not None:
                # The lifecycle batch closes on a complete conclusion and fails otherwise, as an
                # action's does (req-tap-cares-run-conclusion-9).
                with authorized(CallerContext(user=actor), WRITE_CAPABILITY, operation="tap_cares.reception.seal"):
                    if conclusion == "complete":
                        close_batch(batch)
                    else:
                        fail_batch(batch, f"Reception {status} / {reason}")


def seal_abandoned_reception_batches() -> list[str]:
    """Fail each open reception lifecycle batch whose one ``ReceptionJob`` the mop-up closed; the ids sealed.

    A reception's lifecycle batch is sealed by ``close_job`` when its handler returns. A job its dead
    web worker left running is closed ``abandoned`` by the mop-up (req-tap-cares-receiver-record-10),
    and nothing else is left to seal its batch, so the mop-up does it here, after its sweep of
    ``ReceptionJob`` (#1741 review, round 3; copied from the action's
    ``seal_closed_action_batches``). Only a batch in which exactly one ``ReceptionJob`` was created,
    and that job closed by the mop-up, is sealed: a job its own handler closed is its own close's to
    seal. Written as the shared receiver actor, authorized at its top for ``cares.record_receptions``.
    """
    from tap_auth.actors import RECEIVER, acting_as, get_builtin_actor
    from tap_auth.capabilities import READ_CAPABILITY, WRITE_CAPABILITY
    from tap_auth.enforcement import authorized
    from tap_cares.models import ReceptionJob
    from tap_cares.receivers.registry import RECORD_RECEPTIONS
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
            for entity_id in Batch.objects.filter(
                source=LIFECYCLE_BATCH_SOURCE, status=BatchStatus.OPEN
            ).values_list("entity_id", flat=True)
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


def replace_batch(caller: Any, batch_id: str) -> Any:
    from dataclasses import replace

    return replace(caller, batch_id=batch_id)


def _document_batch_ids(document: Any) -> tuple[list[str], int]:
    """The document's batch ids that are UUIDs, in canonical form, and how many batches name none.

    The ids come from the submitted document, which may have been refused for exactly the field
    read here, and they go into the durable ``ReceptionJob`` and its report. So only a value that
    parses as a UUID is kept, written in its canonical form; any other value (or none) is never
    recorded, only counted (#1741 review).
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
        canonical = _canonical_uuid(entity.get("entity_id") if isinstance(entity, dict) else None)
        if canonical is None:
            unidentified += 1
        else:
            out.append(canonical)
    return out, unidentified


def _canonical_uuid(value: Any) -> str | None:
    """``value`` as a canonical UUID string, or None when it is not a string that parses as one."""
    if not isinstance(value, str):
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None
