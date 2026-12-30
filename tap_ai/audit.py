"""One structured log record per tool call (req-tap-ai-audit).

Reads are frequent, so they are logged rather than stored as grid nodes. The record carries sizes
and identities, never content: no query literal, no returned value, and no hash of the input —
Gryphon parameters can hold low-entropy values an unkeyed hash would let anyone holding the log
confirm by guessing (req-tap-ai-audit-2).

TAP-IMPLEMENTS: req-tap-ai-audit@e31f67ef38c1/8b87ab2dfea2 (enforcement) —
    the one writer of tool-call records: registry.call logs every call it sees, and
    log_refused_before_call logs a call an adapter refused before it, so each call writes exactly one.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import asdict, dataclass, field

logger = logging.getLogger(__name__)

# The stable message code every tool-call record carries (req-tap-logging-message-object), so usage
# can be counted by tool, actor and outcome without parsing the text.
MESSAGE_CODE = "tap_ai.tool_call"

# The ``tool`` a record carries when the caller named no registered tool. An unregistered name is
# caller text, so it is never recorded (``registry.logged_name``).
UNKNOWN_TOOL = "<unknown>"


@dataclass
class CallRecord:
    """The fields of one tool-call record. Sizes and identities only."""

    correlation_id: str
    adapter: str
    tool: str
    app: str | None
    """The app that registered the tool (req-tap-ai-plugin-tools-6); ``None`` when no registered tool was named."""
    actor: str | None
    actor_id: int | None
    delegator: str | None
    client: str | None
    input_bytes: int
    rows: int | None
    output_bytes: int | None
    duration_ms: int
    outcome: str
    error_code: str | None
    batches: list[str] = field(default_factory=list)
    """The ids of the batches a write tool landed in this call, in order; empty for a read, and for a write
    that landed nothing (req-tap-ai-write-tools rule 6). Ids only: the record never carries the input document."""


def log_call(record: CallRecord) -> None:
    """Write the record: one line for a person, the object for a machine."""
    logger.info(
        "[a1c7] agent tool call: tool=%s app=%s adapter=%s actor=%s outcome=%s duration_ms=%s",
        record.tool,
        record.app,
        record.adapter,
        record.actor,
        record.outcome,
        record.duration_ms,
        extra={"message_code": MESSAGE_CODE, "message_data": asdict(record)},
    )


def log_refused_before_call(
    *,
    adapter: str,
    tool: str,
    app: str | None,
    error_code: str,
    started: float,
    actor: str | None = None,
    actor_id: int | None = None,
    input_bytes: int = 0,
) -> None:
    """Write the one record for a call an adapter refused before it reached the registry.

    An adapter can refuse a call before ``registry.call`` runs: no actor named, an unknown one, an
    ambiguous email, or input that is not JSON. That call was still made, so it still writes exactly
    one record (req-tap-ai-audit-1), shaped like the registry's own refusals.

    ``started`` is the adapter's ``time.monotonic()`` at the start of the call. ``tool`` is the
    registered name or :data:`UNKNOWN_TOOL`, never the caller's raw text (``registry.logged_name``),
    and ``app`` the app that registered it (``registry.logged_app``).
    """
    log_call(
        CallRecord(
            correlation_id=uuid.uuid4().hex,
            adapter=adapter,
            tool=tool,
            app=app,
            actor=actor,
            actor_id=actor_id,
            delegator=None,
            client=None,
            input_bytes=input_bytes,
            rows=None,
            output_bytes=None,
            duration_ms=round((time.monotonic() - started) * 1000),
            outcome="error",
            error_code=error_code,
        )
    )
