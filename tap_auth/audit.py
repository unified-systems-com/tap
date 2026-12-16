"""The failed-authentication audit: one log record per refused presented credential (tap_auth; ruling k).

George ruled TA-Q2 on 2026-12-06: the audit is a log record with message code ``tap_auth.auth_failed``,
with no table. Contract #2 (tap#1766 comment 7462514241) section 5 defines what it carries.

It never carries the token, the signature or the body. It goes through the logging formatter's secrets
masker like every other record. An anonymous request to a session route is not audited: nothing was
presented.
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, Final

from tap_auth.agent_tokens import BEARER_REASONS
from tap_auth.idp_jwt import IDP_JWT_REASONS
from tap_auth.signed_request import SIGNED_REQUEST_REASONS

if TYPE_CHECKING:
    from django.http import HttpRequest

logger = logging.getLogger(__name__)

#: The message code every record carries (req-tap-logging-message-object).
MESSAGE_CODE: Final = "tap_auth.auth_failed"

#: Every reason a record may carry.
AUDIT_REASONS: Final[frozenset[str]] = (
    frozenset(BEARER_REASONS)
    | frozenset(SIGNED_REQUEST_REASONS)
    | frozenset(IDP_JWT_REASONS)
    | {"kind_not_accepted", "resolver_error"}
)

#: Every kind a record may carry.
AUDIT_KINDS: Final[frozenset[str]] = frozenset({"oauth_bearer", "signed_request", "idp_jwt"})


def request_id(request: HttpRequest) -> str:
    """This request's audit id, minted once and kept on the request. Never read from the client."""
    rid = getattr(request, "tap_auth_request_id", None)
    if rid is None:
        rid = uuid.uuid4().hex
        request.tap_auth_request_id = rid  # type: ignore[attr-defined]
    return str(rid)


def record_auth_failure(
    request: HttpRequest, *, kind: str, reason: str, credential_handle: str, mount: str, status: int
) -> None:
    """Write the one audit record for a refused presented credential."""
    # A programming error, not a request outcome: raised, never stripped like an assert under -O.
    if kind not in AUDIT_KINDS:
        raise ValueError(f"unknown audit kind {kind!r}")
    if reason not in AUDIT_REASONS:
        raise ValueError(f"unknown audit reason {reason!r}")
    data = {
        "request_id": request_id(request),
        "method": request.method,
        "path": request.path,
        "mount": mount,
        "kind": kind,
        "reason": reason,
        "credential_handle": credential_handle,
        "status": status,
    }
    # The path is the URL the client sent (contract #2, v1 dispatch). It is %r-formatted, so a control
    # character in it cannot forge a log line (CWE-117).
    logger.warning(
        "[e41c] authentication refused: kind=%s reason=%s status=%s mount=%s path=%r",
        kind,
        reason,
        status,
        mount,
        request.path,
        extra={"message_code": MESSAGE_CODE, "message_data": data},
    )
