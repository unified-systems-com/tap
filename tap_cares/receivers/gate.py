"""The receiver gate: one core middleware on receiver paths (req-tap-cares-receiver-gate).

``ReceiverGateMiddleware`` sits after ``AuthenticationMiddleware`` and before
``CallerContextMiddleware``, and is the ``https`` handler's listener on the web service.

- On a path no registered receiver owns it does nothing.
- On a registered receiver's path it writes the *started* record (step 0), then takes the
  request's one serving snapshot (step 1). A receiver that is not serving gets its *finished*
  record with outcome ``inactive`` at once, and the request is passed on untouched, to the routing,
  login-wall and CSRF handling it would get with no receiver registered: nothing of it is read.
- A serving receiver's request is answered by the gate itself, in this order: methods (``405``),
  limits (the handler's ``read_body``: ``413``), authenticate (``401``), for a ``tap_auth.session``
  receiver the login check and Django's CSRF check (step 3a), bind the caller (the TAP user the
  authenticator yields, or the shared ``tap_cares.receiver`` actor, Q72a), handle, and the finished
  record, written once from the response's ``close()`` (step 6). Every response the gate answers
  carries the site's frame protection (Django's ``XFrameOptionsMiddleware``, run on it by the gate).
- A failure anywhere after the started record, the serving decision included, answers a sanitized
  ``500`` with its finished record.

The serving lockdown (admission, leases, rate windows, the request deadline, the disconnect signal)
is Backlog (owner ruling 2026-12-05, Q70); a slow client is bounded by the worker timeout.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any, Final, cast

from django.http import HttpRequest, HttpResponse, HttpResponseBase, HttpResponseNotAllowed

from tap_cares.receivers import context as rc
from tap_cares.receivers.serving import CURRENT_SNAPSHOT, ServingSnapshot, resolve_serving

logger = logging.getLogger(__name__)

#: The stable message code both of a request's records carry (req-tap-logging-message-object).
MESSAGE_CODE: Final = "tap_cares.reception"


@dataclass
class FinishedRecord:
    """The request's record proper: identities and sizes, never content (req-tap-cares-receiver-record)."""

    correlation_id: str
    receiver: str
    protocol: str
    method: str
    receiver_actor: str | None = None
    caller_actor: str | None = None
    delegator: str | None = None
    client: str | None = None
    principal_kind: str | None = None
    external_principal: str | None = None
    # An id for the credential, never the secret (req-tap-cares-receiver-authenticators-4); out of repr all the same.
    credential_handle: str | None = field(default=None, repr=False)
    # The scopes the authenticator reported; None when its credential carries none (not "no access").
    scopes: list[str] | None = None
    authn_verdict: str | None = None
    authn_reason: str | None = None
    operations: list[str] = field(default_factory=list)
    rejection: str | None = None
    limit: str | None = None
    in_bytes: int = 0
    out_bytes: int = 0
    status: int | None = None
    duration_ms: int = 0
    outcome: str = ""
    reason: str | None = None
    reception_job_id: str | None = None


def log_started(correlation_id: str, receiver: str) -> None:
    """Step 0: the short *started* record. Nothing about the caller is known yet."""
    data = {"record": "started", "correlation_id": correlation_id, "receiver": receiver, "time": datetime.now(UTC).isoformat()}
    logger.info(
        "[6a2e] reception started: receiver=%s correlation_id=%s",
        receiver,
        correlation_id,
        extra={"message_code": MESSAGE_CODE, "message_data": data},
    )


def log_finished(record: FinishedRecord) -> None:
    """Step 6: the *finished* record, once per request whose worker survives."""
    logger.info(
        "[b47d] reception finished: receiver=%s outcome=%s status=%s correlation_id=%s",
        record.receiver,
        record.outcome,
        record.status,
        record.correlation_id,
        extra={"message_code": MESSAGE_CODE, "message_data": {"record": "finished", **asdict(record)}},
    )


def _gate_answered_view(request: HttpRequest) -> HttpResponse:  # pragma: no cover - never reached
    """The view handed to Django's login and CSRF checks at step 3a; the gate answers, not this."""
    raise RuntimeError("a serving receiver's request is answered by the receiver gate, never by a view")


class ReceiverGateMiddleware:
    """The one core gate on receiver paths.

    TAP-IMPLEMENTS: req-tap-cares-receiver-gate@f5a6885acb4b/6f7723b4331e (enforcement) — every request to a registered
        receiver passes one gate, in one order, under one serving snapshot taken at its entry.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        from tap_cares.receivers.registry import receiver_for_path

        registration = receiver_for_path(request.path_info)
        if registration is None:
            return self.get_response(request)
        correlation_id = uuid.uuid4().hex
        started = time.monotonic()
        log_started(correlation_id, registration.key)  # step 0
        record = FinishedRecord(
            correlation_id=correlation_id,
            receiver=registration.key,
            protocol=registration.protocol,
            method=str(request.method or ""),
        )
        token = None
        ctx: rc.ReceptionContext | None = None
        try:
            # Everything after the started record runs under the sanitized-500 handler, the serving
            # decision and the context's construction included: a failure here still gets its
            # finished record, so a started record alone means only that the worker died
            # (req-tap-cares-receiver-record-1, -record-15, #1741 review).
            try:
                snapshot = resolve_serving(registration)  # step 1: one serving decision for the whole request
                request.tap_reception_snapshot = snapshot  # type: ignore[attr-defined]
                token = CURRENT_SNAPSHOT.set(snapshot)
                if snapshot.serving:
                    ctx = rc.ReceptionContext(
                        registration=registration,
                        snapshot=snapshot,
                        correlation_id=correlation_id,
                        handler_labels=_handler_labels(registration.protocol),
                        method=record.method,
                    )
                    response = self._serve(request, registration, snapshot, ctx, record)
            except Exception as exc:
                # An authenticator's, the resolver's or the gate's own failure. Its message and
                # arguments may carry request content (a header value, the body), so only its class
                # and where it was raised are logged, never `str(exc)` and never `logger.exception`
                # (req-tap-cares-receiver-authenticators-4, #1741 review).
                logger.error(
                    "[d6a1] reception %s: the gate failed for receiver %s: %s at %s",
                    correlation_id,
                    registration.key,
                    type(exc).__name__,
                    _raised_at(exc),
                )
                record.outcome = rc.OUTCOME_ERROR
                response = HttpResponse(status=500)
            else:
                if not snapshot.serving:
                    # Not serving: records written now, then normal handling exactly as if no receiver
                    # were registered (req-tap-cares-receiver-gate-1). Nothing of the request is read,
                    # and the site's own middleware (the frame protection included) answers it.
                    record.outcome, record.reason = rc.OUTCOME_INACTIVE, snapshot.reason
                    record.duration_ms = round((time.monotonic() - started) * 1000)
                    log_finished(record)
                    return self.get_response(request)
            return _finish_on_close(_site_frame_protection(request, response), ctx, record, started)
        finally:
            if token is not None:
                CURRENT_SNAPSHOT.reset(token)

    # -- the serving branch ------------------------------------------------------

    def _serve(
        self,
        request: HttpRequest,
        registration: Any,
        snapshot: ServingSnapshot,
        ctx: rc.ReceptionContext,
        record: FinishedRecord,
    ) -> HttpResponseBase:
        from django.contrib.auth.models import AnonymousUser

        from tap_auth.actors import RECEIVER, acting_as, get_builtin_actor
        from tap_auth.errors import AuthzError
        from tap_cares.receivers.authenticators import resolve_authenticator
        from tap_cares.receivers.base import InboundRequest
        from tap_cares.receivers.https import BodyTooLarge, read_body

        cls = registration.cls
        methods = list(cls.PROTOCOL_CONFIG["methods"])
        if request.method not in methods:  # req-tap-cares-receiver-protocol-3
            record.outcome = rc.OUTCOME_METHOD_NOT_ALLOWED
            # The Allow list is the receiver class's own declared methods, never request data.
            return HttpResponseNotAllowed(methods)  # nosemgrep: python.django.security.audit.xss.direct-use-of-httpresponse.direct-use-of-httpresponse

        # Step 2: limits, through the protocol handler's body reader. Nothing of a refused body is parsed.
        try:
            body = read_body(request.META, max_body_bytes=snapshot.limits["max_body_bytes"])
        except BodyTooLarge as exc:
            record.outcome, record.limit = exc.outcome, "max_body_bytes"
            return HttpResponse(status=exc.status)
        record.in_bytes = len(body)

        # Step 3: authenticate. Cookies are handed only to the session authenticator; for every other
        # one the session user is replaced, never evaluated, so the session store is not read. Whether
        # the receiver authenticates by session is the snapshot's, taken at step 1, as the route's and
        # the login wall's are (#1741 review, round 3).
        session = snapshot.session_authenticator
        headers = {k.lower(): str(v) for k, v in request.headers.items()}
        if not session:
            headers.pop("cookie", None)
            request.user = AnonymousUser()
        inbound = InboundRequest(
            method=str(request.method),
            path=request.path_info,
            headers=headers,
            body=body,
            config=snapshot.config,
            session_user=(lambda: request.user) if session else None,
        )
        authenticator = resolve_authenticator(cls.AUTHENTICATOR)()
        authenticator.authenticate(inbound, ctx)
        verdict = ctx.settle_verdict()
        record.authn_verdict = "authenticated" if verdict.ok else "failed"
        record.authn_reason = verdict.reason or None
        record.principal_kind = verdict.principal_kind or None
        if not verdict.ok:
            record.outcome = rc.OUTCOME_UNAUTHENTICATED
            if session:
                return _login_redirect(request)  # step 3a: the login wall's own answer
            response = HttpResponse(status=401)
            challenge = getattr(authenticator, "WWW_AUTHENTICATE", None)
            if isinstance(challenge, str) and challenge:
                response["WWW-Authenticate"] = challenge
            return response
        if session:
            # Step 3a: Django's CSRF check, before handle. The gate has already drained `wsgi.input`,
            # so the bytes it read are handed back as the request's body: a token in the form field
            # (`csrfmiddlewaretoken`) is read from them, as a header token is (#1741 review).
            request._body = body  # pylint: disable=protected-access  # Django's own cache of the read body
            refusal = _csrf_refusal(request)
            if refusal is not None:
                record.outcome = rc.OUTCOME_DENIED
                return refusal

        # Step 4: bind who the request runs as (Q72a), only now that authentication succeeded.
        if verdict.principal_kind == rc.PRINCIPAL_TAP_USER:
            bound = verdict.principal
        else:
            bound = get_builtin_actor(RECEIVER)
            record.external_principal = str(verdict.principal)
        ctx.bound_actor = bound
        record.receiver_actor = getattr(bound, "username", None)
        record.caller_actor = getattr(verdict.principal, "username", None) if verdict.principal_kind == rc.PRINCIPAL_TAP_USER else None
        record.delegator = verdict.delegator or None
        record.client = verdict.client or None
        record.credential_handle = verdict.credential_handle or None
        record.scopes = None if verdict.scopes is None else list(verdict.scopes)

        # Step 5: handle, inside that binding. The handler sees the body only now.
        raised: BaseException | None = None
        try:
            ctx.body = body
            with acting_as(bound):
                cls(snapshot.config).handle(ctx)
        except AuthzError as exc:
            raised = exc
            ctx.denied = True
        except Exception as exc:
            raised = exc
            logger.error("[0c5f] reception %s: the handler raised %s", ctx.correlation_id, type(exc).__name__)
        finally:
            # The answer outcome is decided before the job closes: a handler that returned without
            # answering is a handler error, on the job as on the finished record (#1741 review).
            no_answer = raised is None and not ctx.denied and ctx.answer_given is None
            # The job closes when the handler returns or raises, before any byte is sent. A denial the
            # handler caught and answered is still a denial: the job is never `complete` after one
            # (#1741 review, round 3).
            ctx.close_job(handler_raised=raised, no_answer=no_answer, denied=ctx.denied)

        if ctx.denied:
            record.outcome = rc.OUTCOME_DENIED
            return ctx_answer(ctx) if raised is None and ctx.answer_given else HttpResponse(status=403)
        if raised is not None:
            record.outcome = rc.OUTCOME_ERROR  # 500 with no exception text
            return HttpResponse(status=500)
        if no_answer:
            record.outcome, record.reason = rc.OUTCOME_ERROR, rc.REASON_NO_ANSWER
            return HttpResponse(status=500)
        if ctx.import_rejected:
            # A GRIFT import the handler submitted was rejected (it saw the rejection, with
            # `on_rejection="return"`, and answered): the reception did not do what it set out to.
            record.outcome, record.reason = rc.OUTCOME_ERROR, rc.REASON_BATCH_REJECTED
            return ctx_answer(ctx)
        record.outcome = rc.OUTCOME_REJECTED if ctx.rejection else rc.OUTCOME_OK
        return ctx_answer(ctx)


def ctx_answer(ctx: rc.ReceptionContext) -> HttpResponse:
    answer = ctx.answer_given
    if answer is None:
        raise RuntimeError("ctx_answer called before the handler answered")
    # The handler's own reply, with the content type it declared; the gate does not template it.
    return HttpResponse(  # nosemgrep: python.django.security.audit.xss.direct-use-of-httpresponse.direct-use-of-httpresponse
        answer.body, status=answer.status, content_type=answer.content_type
    )


def _raised_at(exc: BaseException) -> str:
    """Where ``exc`` was raised, as ``file:line in function`` frames: code locations, never values."""
    import traceback

    frames = traceback.extract_tb(exc.__traceback__)
    return " < ".join(f"{frame.filename}:{frame.lineno} in {frame.name}" for frame in reversed(frames)) or "<no frame>"


def _handler_labels(protocol: str) -> frozenset[str]:
    from tap_cares.receivers.protocols import get_protocol_handler

    return frozenset(get_protocol_handler(protocol).cls.LABELS)


def _login_redirect(request: HttpRequest) -> HttpResponseBase:
    """The login wall's own answer for an anonymous request, byte for byte (step 3a)."""
    from tap_auth.middleware import TapLoginRequiredMiddleware

    return TapLoginRequiredMiddleware(lambda r: HttpResponse()).handle_no_permission(request, _gate_answered_view)


def _csrf_refusal(request: HttpRequest) -> HttpResponseBase | None:
    """Django's CSRF check for a cookie-authenticated view (step 3a): None when it passes."""
    from django.middleware.csrf import CsrfViewMiddleware

    return CsrfViewMiddleware(lambda r: HttpResponse()).process_view(request, _gate_answered_view, (), {})


def _site_frame_protection(request: HttpRequest, response: HttpResponseBase) -> HttpResponseBase:
    """The site's frame protection on a response the gate answers itself (req-tap-cares-receiver-gate-14).

    The gate answers a serving receiver's request before the inner middleware runs, so Django's
    ``XFrameOptionsMiddleware`` (last in ``MIDDLEWARE``) never sees the response. The gate runs that
    same middleware's response step on it, so the header and its value (``settings.X_FRAME_OPTIONS``)
    are the site's, not the gate's. The other security headers come from ``SecurityMiddleware``,
    which sits outside the gate and already wraps its responses.
    """
    from django.middleware.clickjacking import XFrameOptionsMiddleware

    # The stub types the response as HttpResponse; the middleware only sets a header, which every
    # HttpResponseBase (a streaming one included) carries, as it does for any view's response.
    framed = cast("HttpResponse", response)
    return XFrameOptionsMiddleware(lambda r: framed).process_response(request, framed)


def _finish_on_close(
    response: HttpResponseBase, ctx: rc.ReceptionContext | None, record: FinishedRecord, started: float
) -> HttpResponseBase:
    """Attach the finished record to the response's ``close()``: written once, when the server is done.

    ``out_bytes`` is what the gate handed to the server: the content of an ordinary response, or what
    a streaming response's iterator yielded through the gate's wrapper. ``ctx`` is None when the gate
    failed before the request's context was built (the resolver raised, say).
    """
    counted = {"bytes": 0}
    if response.streaming:
        original: Iterable[bytes] = response.streaming_content  # type: ignore[attr-defined]

        def counting() -> Iterator[bytes]:
            for chunk in original:
                counted["bytes"] += len(chunk)
                yield chunk

        response.streaming_content = counting()  # type: ignore[attr-defined]
    else:
        counted["bytes"] = len(response.content)  # type: ignore[attr-defined]
    original_close = response.close
    done = {"written": False}

    def close() -> None:
        try:
            original_close()
        finally:
            if not done["written"]:
                done["written"] = True
                if ctx is None:
                    record.status, record.out_bytes = response.status_code, counted["bytes"]
                else:
                    ctx.respond(response.status_code, record.in_bytes, counted["bytes"])
                    record.status, record.out_bytes = ctx.status, ctx.out_bytes
                    record.operations = list(ctx.operations)
                    record.rejection = ctx.rejection or None
                    job = ctx.reception_job_id
                    record.reception_job_id = str(job) if job is not None else None
                record.duration_ms = round((time.monotonic() - started) * 1000)
                log_finished(record)

    response.close = close  # type: ignore[method-assign]
    return response
