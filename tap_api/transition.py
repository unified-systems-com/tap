"""``/api/v1/``: the old surface, served in-process for one release (req-tap-api-v1-transition).

Mounted, not redirected (ruling n): a ``POST`` through a redirect is not trusted to keep its body. The
view maps the old path to its new one, sets ``request.path_info`` to it, and calls the new path's view
in-process, so the method, body, CSRF check and the destination's ``tap_auth`` ``Accepts`` all run as
they would on the new path. It adds no OpenAPI entry.

Session-only, enforced here before anything is rewritten: a request carrying any explicit credential is
refused 401 ``invalid_token`` with one failed-auth record, and the destination never runs (contract #2
M7). It is installed as two hidden operations of the API itself (:func:`install`), so it follows the
API's CSRF model: the session path's CSRF check runs in the destination's ``Accepts``, unchanged
(req-tap-api-v1-transition-6).

Removed in the release after the one that ships it (req-tap-api-route-shape-3).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, Final

from django.http import Http404, HttpRequest, HttpResponse
from django.urls import Resolver404, resolve

from tap_api.deprecation import Deprecation, add_headers

logger = logging.getLogger(__name__)

#: The day the routes moved (this change), as RFC 9745 wants it: the deprecation's effective date.
#: No ``Sunset``: removal is tied to the next release, not a date, and a guessed date would be false.
MOVED_AT: Final = datetime(2026, 12, 6, tzinfo=UTC)
NOTICE: Final = Deprecation(since=MOVED_AT, link="/api/docs", sunset=None)
TRANSITION_MOUNT: Final = "/api/v1/"

#: Core's old top-level resources, now tap_grid's.
_CORE_RESOURCES: Final = ("entity-types/", "searches/", "gryphon/")


def new_path(rest: str) -> tuple[str, str] | None:
    """The new path for ``/api/v1/<rest>`` and the mount it reaches, or ``None`` when nothing answers there.

    The mount is ``"/api/"`` or an installed label, so it is safe to log; ``rest`` itself never is.
    """
    from tap_api.api import mounted_labels

    if rest == "":
        return "/api/", "/api/"
    if rest.startswith(_CORE_RESOURCES):
        return "/api/tap_grid/" + rest, "tap_grid"
    if rest.startswith("plugins/"):
        asked, sep, tail = rest[len("plugins/") :].partition("/")
        # The installed label itself, not the request's copy of it.
        label = next((known for known in mounted_labels() if known == asked), None)
        if sep and label is not None:
            return f"/api/{label}/{tail}", label
    return None


def _not_found() -> HttpResponse:
    return add_headers(HttpResponse(b"", status=404, content_type="text/plain"), NOTICE)


def v1_dispatch(request: HttpRequest, rest: str) -> HttpResponse:
    """Serve ``/api/v1/<rest>`` with the view of its new path, session-only.

    TAP-IMPLEMENTS: req-tap-api-v1-transition@fb16375bc223/bd833ac9d071 (surface) — the in-process, session-only /api/v1/ dispatch
    """
    from tap_api.api import refusal_response
    from tap_auth.ninja_auth import has_explicit_credential, refuse_explicit_credential

    if has_explicit_credential(request):
        refused = refuse_explicit_credential(request, mount=TRANSITION_MOUNT)
        return add_headers(refusal_response(refused), NOTICE)
    mapped = new_path(rest)
    if mapped is None:
        return _not_found()
    target, mount = mapped
    try:
        match = resolve(target)
    except Resolver404:
        return _not_found()
    # The mount, never the request path: it comes from a fixed list or the installed labels (CWE-117).
    logger.info(
        "[a1f2] /api/v1 transition reached %s, by %s",
        mount,
        request.user.get_username() if getattr(request.user, "is_authenticated", False) else "anonymous",
    )
    request.path_info = target
    request.path = target
    try:
        response: HttpResponse = match.func(request, *match.args, **match.kwargs)
    except Http404:
        return _not_found()
    return add_headers(response, NOTICE)


#: The methods the old surface served; nothing else is dispatched.
METHODS: Final = ["GET", "POST", "PUT", "PATCH", "DELETE"]


def install(target_api: Any) -> None:
    """Add the transition to ``target_api`` as two hidden operations under the reserved ``v1`` segment.

    As API operations they follow the API's CSRF model: Django's CSRF middleware does not run on them,
    and the session path's CSRF check runs in the destination's ``Accepts`` (req-tap-api-v1-transition-6).
    ``auth=None`` because the view makes the credential decision itself, before anything is rewritten.
    They add no OpenAPI entry.
    """
    from tap_api.mounts import V1_SEGMENT

    def v1_root(request: HttpRequest) -> HttpResponse:
        return v1_dispatch(request, "")

    target_api.api_operation(METHODS, f"/{V1_SEGMENT}/", auth=None, include_in_schema=False)(v1_root)
    target_api.api_operation(METHODS, f"/{V1_SEGMENT}/{{path:rest}}", auth=None, include_in_schema=False)(v1_dispatch)
