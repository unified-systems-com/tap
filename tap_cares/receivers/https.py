"""The core ``https`` protocol handler (req-tap-cares-receiver-protocol, ``https``, the first handler).

It listens by mounting on TAP's existing web service: gunicorn with sync workers serving
``tap.wsgi.application`` (``req-tap-serving-server``). It adds no transport and no dependency.

Its one limit is ``max_body_bytes``, required and with no default (``req-tap-cares-receiver-limits``).
:func:`read_body` refuses a body over it: a declared ``Content-Length`` over the limit before
anything is read, and otherwise after taking at most ``max_body_bytes + 1`` bytes from
``wsgi.input``. That bounds the bytes returned to the application, not what the server buffers
below it (#1699 review, round 2). The handler
sets no time bound of its own: a slow or stalled client is bounded by the serving layer's existing
worker timeout (``req-tap-serving-budgets``, budget 2). A read deadline, a disconnect signal,
admission and leases are Backlog, owner ruling 2026-12-05, Q70: "working first, lock down later".
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from tap_cares.receivers.protocols import LISTEN_WEB_SERVICE, ListenDeclaration, ProtocolHandler

#: The registered protocol name.
PROTOCOL_NAME: Final = "https"

#: The outcome recorded for a body over ``max_body_bytes``; the handler's one label (``LABELS``).
OUTCOME_TOO_LARGE: Final = "too_large"

#: The status a body over ``max_body_bytes`` is answered with.
STATUS_TOO_LARGE: Final = 413

#: HTTP methods a receiver may declare. A closed list: these are the request methods of RFC 9110
#: plus PATCH (RFC 5789); anything else is not an HTTP method a receiver can serve.
HTTP_METHODS: Final = ("GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS", "PATCH")

#: The required limits, by name (``req-tap-cares-receiver-limits``).
LIMIT_NAMES: Final = ("max_body_bytes",)


class BodyTooLarge(Exception):
    """The body is, or declares itself, longer than ``max_body_bytes``: answer ``413``."""

    outcome: Final = OUTCOME_TOO_LARGE
    status: Final = STATUS_TOO_LARGE


class HttpsHandler(ProtocolHandler):
    """The ``https`` handler: mounted on the existing web service, one handler for every HTTP receiver."""

    PROTOCOL_CONFIG_SCHEMA = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "https receiver protocol configuration",
        "type": "object",
        "additionalProperties": False,
        "required": ["path", "methods", "resource"],
        "properties": {
            "path": {
                "description": "The receiver's own top-level path, one lowercase segment, such as /mcp.",
                "type": "string",
                # \Z, not $: Python's $ also matches before a trailing newline.
                "pattern": r"^/[a-z][a-z0-9_-]*\Z",
            },
            "methods": {
                "description": "The HTTP methods it accepts; any other gets 405.",
                "type": "array",
                "minItems": 1,
                "uniqueItems": True,
                "items": {"enum": list(HTTP_METHODS)},
            },
            "resource": {
                "description": "True when the path is an OAuth protected resource the authenticator checks audience against.",
                "type": "boolean",
            },
        },
    }

    # A positive integer with no default, no minimum beyond 1 and no maximum: the value is measured
    # on the receiver's traffic and set by the operator (req-tap-cares-receiver-limits).
    LIMITS_SCHEMA = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "https receiver limits",
        "type": "object",
        "additionalProperties": False,
        "required": list(LIMIT_NAMES),
        "properties": {name: {"type": "integer", "minimum": 1} for name in LIMIT_NAMES},
    }

    LISTEN = ListenDeclaration(mechanism=LISTEN_WEB_SERVICE)

    LABELS = frozenset({OUTCOME_TOO_LARGE})


def _declared_length(environ: Mapping[str, Any]) -> int | None:
    raw = str(environ.get("CONTENT_LENGTH", "") or "").strip()
    if not raw:
        return None
    # gunicorn refuses a malformed Content-Length before the app runs; a value that still does not
    # parse is treated as no length, and the max_body_bytes + 1 read bounds it.
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value >= 0 else None


def read_body(environ: Mapping[str, Any], *, max_body_bytes: int) -> bytes:
    """Read the request body, refusing one longer than ``max_body_bytes``.

    A declared ``Content-Length`` over the limit is refused before anything is read. Otherwise at
    most ``max_body_bytes + 1`` bytes are requested from ``wsgi.input``, and a body that fills them
    is refused; a stream that returns more than it was asked for has the excess dropped at once,
    so no more than ``max_body_bytes + 1`` bytes are ever held. The bound is on the bytes the
    application asks the stream for; what the server
    reads or buffers below ``wsgi.input`` is the server's (gunicorn 27.0.1's length reader may
    read ahead up to the declared ``Content-Length``, which is within the limit by then). Short
    reads are read through to that bound or EOF. The unread rest of a refused body is left on the
    connection; the pinned gunicorn's sync worker calls ``force_close()`` on every response
    (``gunicorn/workers/sync.py``, ``handle_request``, in 27.0.1), so it is not read as a next
    request there. That is the pinned server's behaviour, not a guarantee this function makes
    (#1699 review, round 2).

    TAP-IMPLEMENTS: req-tap-cares-receiver-limits@b0bd1ed73f05/88e7394bb068 (enforcement) — the https
        handler's body-size limit: 413 over max_body_bytes, never taking more than it plus one byte from wsgi.input.

    Raises:
        BodyTooLarge: the body is, or declares itself, longer than ``max_body_bytes`` (answer 413).
        ValueError: ``max_body_bytes`` is not a positive ``int``.
    """
    if type(max_body_bytes) is not int or max_body_bytes < 1:
        raise ValueError(f"max_body_bytes must be a positive int, not {max_body_bytes!r}")
    declared = _declared_length(environ)
    if declared is not None and declared > max_body_bytes:
        raise BodyTooLarge(f"declared Content-Length {declared} exceeds max_body_bytes {max_body_bytes}")
    # WSGI lets read(n) return fewer than n bytes before EOF (PEP 3333), so read until the limit
    # plus one byte is in hand or the stream ends.
    stream = environ["wsgi.input"]
    wanted = max_body_bytes + 1
    chunks: list[bytes] = []
    received = 0
    while received < wanted:
        chunk: bytes = stream.read(wanted - received)
        if not chunk:
            break
        # A stream may return more than it was asked for; nothing past the bound is kept
        # (tap#1718, point 7).
        chunk = chunk[: wanted - received]
        chunks.append(chunk)
        received += len(chunk)
    data = b"".join(chunks)
    if len(data) > max_body_bytes:
        raise BodyTooLarge(f"body exceeds max_body_bytes {max_body_bytes}")
    return data
