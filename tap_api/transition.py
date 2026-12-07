"""``/api/v1/``: the old surface, served in-process for one release (req-tap-api-v1-transition).

Mounted, not redirected (ruling n): a ``POST`` through a redirect is not trusted to keep its body. The
view maps the old path to its new one, sets ``request.path_info`` to it, and calls the new path's view
in-process, so the method, body, CSRF check and the destination's ``tap_auth`` ``Accepts`` all run as
they would on the new path. It adds no OpenAPI entry.

Session-only, enforced here before anything is rewritten: a request carrying any explicit credential is
refused 401 ``invalid_token`` with one failed-auth record, and the destination never runs (contract #2
M7). It is exempt from Django's CSRF middleware so that refusal is what such a caller sees; the session
path's CSRF check runs in the destination's ``Accepts``, unchanged (req-tap-api-v1-transition-6).

Removed in the release after the one that ships it (req-tap-api-route-shape-3).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Final

from django.http import Http404, HttpRequest, HttpResponse
from django.urls import Resolver404, resolve
from django.views.decorators.csrf import csrf_exempt

from tap_api.deprecation import Deprecation, add_headers

logger = logging.getLogger(__name__)

#: The day the routes moved (this change), as RFC 9745 wants it: the deprecation's effective date.
#: No ``Sunset``: removal is tied to the next release, not a date, and a guessed date would be false.
MOVED_AT: Final = datetime(2026, 12, 6, tzinfo=UTC)
NOTICE: Final = Deprecation(since=MOVED_AT, link="/api/docs", sunset=None)
TRANSITION_MOUNT: Final = "/api/v1/"

#: Core's old top-level resources, now tap_grid's.
_CORE_RESOURCES: Final = ("entity-types/", "searches/", "gryphon/")


def new_path(rest: str) -> str | None:
    """The new path for ``/api/v1/<rest>``, or ``None`` when nothing answers there."""
    from tap_api.api import mounted_labels

    if rest == "":
        return "/api/"
    if rest.startswith(_CORE_RESOURCES):
        return "/api/tap_grid/" + rest
    if rest.startswith("plugins/"):
        label, sep, tail = rest[len("plugins/") :].partition("/")
        if sep and label in mounted_labels():
            return f"/api/{label}/{tail}"
    return None


def _not_found() -> HttpResponse:
    return add_headers(HttpResponse(b"", status=404, content_type="text/plain"), NOTICE)


@csrf_exempt
def v1_dispatch(request: HttpRequest, rest: str = "") -> HttpResponse:
    """Serve ``/api/v1/<rest>`` with the view of its new path, session-only.

    TAP-IMPLEMENTS: req-tap-api-v1-transition@669c6b162296/5f13cfa0a354 (surface) — the in-process, session-only /api/v1/ dispatch
    """
    from tap_api.api import refusal_response
    from tap_auth.ninja_auth import has_explicit_credential, refuse_explicit_credential

    if has_explicit_credential(request):
        refused = refuse_explicit_credential(request, mount=TRANSITION_MOUNT)
        return add_headers(refusal_response(refused), NOTICE)
    target = new_path(rest)
    if target is None:
        return _not_found()
    try:
        match = resolve(target)
    except Resolver404:
        return _not_found()
    logger.info(
        "[a1f2] /api/v1 transition: %s -> %s by %s",
        request.path_info,
        target,
        request.user.get_username() if getattr(request.user, "is_authenticated", False) else "anonymous",
    )
    request.path_info = target
    request.path = target
    try:
        response: HttpResponse = match.func(request, *match.args, **match.kwargs)
    except Http404:
        return _not_found()
    return add_headers(response, NOTICE)
