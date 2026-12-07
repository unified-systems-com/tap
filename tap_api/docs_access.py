"""Who may read ``/api/docs`` and ``/api/openapi.json`` (req-tap-api-route-shape-4; owner ruling Q9).

The description is not public. A logged-in session reads it, and so does a valid access token for this
instance (audience ``<origin>/api/``, AUD1). These two paths belong to no registered mount, so
``tap_auth``'s credential middleware does nothing on them; this decorator calls ``tap_auth``'s bearer
validator itself (deferred item 3 of #1783).

An explicit credential is judged and never falls back to the session cookie (contract #2 AM2): a
bearer token that fails answers 401 (400 if malformed) with one failed-auth record, and any other
explicit credential (a signed-request header, an ``access_token`` outside the header) is refused 401.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any, Final

from django.http import HttpRequest, HttpResponse

#: The pseudo-mount the description's audit records name.
DOCS_MOUNT: Final = "/api/"
#: An anonymous caller's challenge: no error code (RFC 6750 §3.1).
ANONYMOUS_CHALLENGE: Final = "Bearer"


def _refused(status: int, challenge: str | None) -> HttpResponse:
    response = HttpResponse(b"", status=status, content_type="text/plain")
    if challenge:
        response["WWW-Authenticate"] = challenge
    return response


def _bearer_user(request: HttpRequest) -> tuple[Any, HttpResponse | None]:
    """Resolve the request's bearer token against the instance audience: (user, None) or (None, refusal)."""
    from tap_auth.agent_tokens import instance_audience, validate_access_token
    from tap_auth.audit import record_auth_failure
    from tap_auth.ninja_auth import INVALID_TOKEN_CHALLENGE
    from tap_auth.origin import canonical_origin
    from tap_auth.route_credentials import token_outside_header

    verdict = validate_access_token(
        request.META.get("HTTP_AUTHORIZATION"),
        resource=instance_audience(),
        metadata_resource=canonical_origin() + DOCS_MOUNT,
        query_has_token=token_outside_header(request, None),
    )
    if verdict.ok:
        return verdict.user, None
    status = 400 if verdict.reason == "malformed" else 401
    record_auth_failure(
        request,
        kind="oauth_bearer",
        reason=verdict.reason,
        credential_handle=verdict.credential_handle,
        mount=DOCS_MOUNT,
        status=status,
    )
    # No RFC 9728 document describes /api/ itself, so the challenge names no metadata.
    return None, _refused(status, INVALID_TOKEN_CHALLENGE if status == 401 else None)


def docs_access(view: Callable[..., Any]) -> Callable[..., Any]:
    """Ninja's ``docs_decorator``: serve the docs and the OpenAPI document to a session or an instance token.

    TAP-IMPLEMENTS: req-tap-api-route-shape@d21bd5200457/5ad68ac96f39 (enforcement) — the description needs a session or an instance token (Q9)
    """

    @functools.wraps(view)
    def wrapper(request: HttpRequest, *args: Any, **kwargs: Any) -> Any:
        from tap_auth.ninja_auth import has_explicit_credential, refuse_explicit_credential
        from tap_auth.route_credentials import header_kind

        if has_explicit_credential(request):
            if header_kind(request, None) != "oauth_bearer" or "HTTP_AUTHORIZATION" not in request.META:
                refused = refuse_explicit_credential(request, mount=DOCS_MOUNT)
                return _refused(refused.status, refused.challenge)
            user, refusal = _bearer_user(request)
            if refusal is not None:
                return refusal
            request.user = user
            return view(request, *args, **kwargs)
        if getattr(request.user, "is_authenticated", False):
            return view(request, *args, **kwargs)
        return _refused(401, ANONYMOUS_CHALLENGE)

    return wrapper
