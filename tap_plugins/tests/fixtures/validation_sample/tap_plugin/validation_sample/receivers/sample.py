"""SampleReceiver — the sample receiver: one small HTTP receiver with its own authenticator.

It is the reference an author copies (req-tap-cares-receiver-sample), and the second consumer of
the receiver layer, so the layer is not shaped around ``/mcp``. On each request core lets reach it:

1. its own :class:`HmacBodyAuthenticator` checks an HMAC-SHA256 of the raw body, keyed by the
   ``hmac_key`` in its configuration's envelope, against the ``X-Sample-Signature`` header, in
   constant time (``hmac.compare_digest``);
2. the handler validates a small JSON body, ``{"message": "<text>"}``, and refuses anything else
   with ``400``, writing nothing;
3. it writes one run-minted node (``validation_sample__sample_reception``) through
   ``ctx.submit_grift``, which opens the request's ``ReceptionJob`` and stamps the node with its id,
   and answers ``201`` naming that job.

It is not configurable: its plugin's seed ships its one configuration, with its limit and the
envelope it names (req-tap-cares-runconfig-not-configurable-1), and it installs inactive. An
operator provisions that envelope and activates it with ``manage.py activate_receiver``
(req-tap-cares-receiver-activation). Its ROLE holds ``grid.write``; that narrows nothing until
lockdown, and its writes run as the shared receiver actor (req-tap-cares-receiver-actor).

Only the test profile installs this plugin (req-tap-cares-receiver-sample-2). Every inbound string
is data, never an instruction (req-tap-cares-v0-receiver-3).

Spec: tap_cares/specs/spec-tap-cares-receiver.md
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import uuid
from typing import Any, ClassVar, Final

from tap_cares.receivers.base import (
    NO_REQUIRED_SETTINGS,
    NO_SELF_TEST,
    NO_SERVED_CODE,
    NOT_CONFIGURABLE,
    Authenticator,
    InboundRequest,
    ReceiverBase,
)

#: The header carrying the body's signature, ``sha256=<64 lowercase hex digits>``.
SIGNATURE_HEADER: Final = "x-sample-signature"
SIGNATURE_PATTERN: Final = re.compile(r"sha256=([0-9a-f]{64})")
#: The envelope kind the receiver accepts, and the field of its data that holds the HMAC key.
ENVELOPE_KIND: Final = "validation_sample_hmac_key"
KEY_FIELD: Final = "hmac_key"
RESULT_TYPE: Final = "validation_sample__sample_reception"
BATCH_SOURCE: Final = "plugins.validation_sample.receivers.sample"

#: The handler's labels: the one operation, and the two reasons it refuses a body.
OPERATION_RECORD: Final = "record"
REJECT_NOT_JSON: Final = "not_json"
REJECT_BAD_SHAPE: Final = "bad_shape"


class EnvelopeUnusable(RuntimeError):
    """The bound envelope holds no usable key: the request is the receiver's failure, answered 500, never accepted."""


def sign(key: str, body: bytes) -> str:
    """The ``X-Sample-Signature`` value for ``body`` under ``key``: what a sender computes."""
    return "sha256=" + hmac.new(key.encode(), body, hashlib.sha256).hexdigest()


class HmacBodyAuthenticator(Authenticator):
    """The sample's own authenticator: an HMAC-SHA256 over the raw body, compared in constant time.

    Reports through ``ctx`` exactly once: ``missing`` with no signature header, ``malformed`` when
    it is not ``sha256=<64 hex>``, ``bad_signature`` when it does not match, and otherwise
    ``authenticated`` as an external principal named by the envelope that holds the key. With no
    usable key it raises rather than judge: an empty key is one anyone can sign with.
    """

    WWW_AUTHENTICATE: ClassVar[str] = 'HMAC-SHA256 realm="validation_sample", header="X-Sample-Signature"'

    def authenticate(self, request: InboundRequest, ctx: Any) -> None:
        config = request.config
        key = config.secret_data.get(KEY_FIELD) if config is not None else None
        if not isinstance(key, str) or not key:
            raise EnvelopeUnusable(f"the bound envelope has no {KEY_FIELD}")
        given = request.headers.get(SIGNATURE_HEADER)
        if given is None:
            ctx.authn_failed("missing")
            return
        if SIGNATURE_PATTERN.fullmatch(given) is None:
            ctx.authn_failed("malformed")
            return
        if not hmac.compare_digest(sign(key, request.body).encode(), given.encode()):
            ctx.authn_failed("bad_signature")
            return
        ref = config.secret_ref if config is not None else ""
        ctx.authenticated("external", ref, credential_handle=ref)


class SampleReceiver(ReceiverBase):
    """Accept a signed ``{"message": ...}`` and mint one node holding it.

    TAP-IMPLEMENTS: req-tap-cares-receiver-sample@ac42de94327f/f56cacca49d8 (derivation) — the sample
        receiver itself: POST on its own path, its own HMAC authenticator keyed from its envelope, a
        role holding grid.write, a validated JSON body, one run-minted node per accepted request.
    """

    # Every choice is declared; registration refuses a class missing one (req-tap-cares-receiver-class).
    RECEIVER_VERSION: ClassVar[int] = 1
    PROTOCOL: ClassVar[str] = "https"
    PROTOCOL_CONFIG: ClassVar[dict[str, Any]] = {"path": "/sample-receiver", "methods": ["POST"], "resource": False}
    AUTHENTICATOR: ClassVar[type[Authenticator]] = HmacBodyAuthenticator
    # Holds grid.write; narrows nothing until lockdown (req-tap-cares-receiver-lockdown).
    ROLE: ClassVar[str] = "tap_cares.receiver"
    # Nothing to configure: its seed ships its one configuration, the limit and the envelope ref included.
    RUN_CONFIGURATION: ClassVar[Any] = NOT_CONFIGURABLE
    SECRET_KINDS: ClassVar[dict[str, str]] = {
        ENVELOPE_KIND: "tap_plugin.validation_sample:schemas/sample_hmac_key.schema.json"
    }
    SELF_TEST: ClassVar[Any] = NO_SELF_TEST
    REQUIRED_SETTINGS: ClassVar[Any] = NO_REQUIRED_SETTINGS
    SERVED_CODE: ClassVar[Any] = NO_SERVED_CODE
    LABELS: ClassVar[frozenset[str]] = frozenset({OPERATION_RECORD, REJECT_NOT_JSON, REJECT_BAD_SHAPE})

    def handle(self, ctx: Any) -> None:
        message = _message(ctx.body)
        if not isinstance(message, str):
            ctx.payload_rejected(message.reason)
            ctx.answer(400, json.dumps({"error": message.reason}).encode(), content_type="application/json")
            return
        ctx.operation(OPERATION_RECORD)
        # `run_id` is left out: ctx.submit_grift stamps it with the ReceptionJob's id.
        node_id = str(uuid.uuid7())
        ctx.submit_grift(_document(node_id, message))
        answer = {"reception_job": str(ctx.reception_job_id), "node": node_id}
        ctx.answer(201, json.dumps(answer).encode(), content_type="application/json")


class _Refused:
    """Why a body was refused: one of the handler's labels."""

    def __init__(self, reason: str) -> None:
        self.reason = reason


def _message(body: bytes | None) -> str | _Refused:
    """The body's message, or why the body is refused: exactly ``{"message": <non-empty string>}``."""
    try:
        payload = json.loads(body or b"")
    except ValueError, RecursionError:
        return _Refused(REJECT_NOT_JSON)
    if not isinstance(payload, dict) or set(payload) != {"message"}:
        return _Refused(REJECT_BAD_SHAPE)
    message = payload["message"]
    if not isinstance(message, str) or not message:
        return _Refused(REJECT_BAD_SHAPE)
    return message


def _document(node_id: str, message: str) -> dict[str, Any]:
    """One GRIFT document of one batch holding the reception's one node."""
    from tap_plugin.validation_sample.models.sample_reception import display_name

    from tap_grid.grift.upgrade import build_header

    name = "validation_sample sample receiver: one reception"
    document: dict[str, Any] = {
        "metadata": {},
        "_reserved": {},
        "batches": [
            {
                "batch_entity": {
                    "entity_id": str(uuid.uuid7()),
                    "entity_type": "batch",
                    "name": name,
                    "dimensions": {},
                },
                "batch_node": {
                    "source": BATCH_SOURCE,
                    "name": name,
                    "description": "Written by one accepted request to the sample receiver: the message it carried.",
                },
                "nodes": [
                    {
                        "entity": {
                            "entity_id": node_id,
                            "entity_type": RESULT_TYPE,
                            "name": display_name(message),
                            "dimensions": {},
                        },
                        "node": {"message": message},
                    }
                ],
                "edges": [],
            }
        ],
    }
    document["metadata"] = build_header(document)
    return document
