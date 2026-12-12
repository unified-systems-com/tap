"""The one NinjaAPI under ``/api/`` (spec-tap-api-v0).

Governed by ``tap_api/specs/spec-tap-api-v0.md``; the spec wins over this code. Each installed app that
hands over a router (``AppConfig.get_api_router()``) is mounted at ``/api/<app_label>/``
(req-tap-api-route-shape, req-tap-api-router-hook). :func:`build_api` runs once, when the URLconf is
built (``tap_api.urls``), never at import and never in ``ready()``.

The default auth is ``tap_auth.ninja_auth.SESSION``, set on the API itself, so it applies only where an
operation and its routers declare nothing: a router's own ``Accepts`` is never overridden by the mount.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Final

from django.http import HttpRequest, HttpResponse
from ninja import NinjaAPI

from tap_api.deprecation import apply_deprecations
from tap_api.docs_access import docs_access
from tap_api.mounts import DOCS_SEGMENT, OPENAPI_SEGMENT
from tap_api.parsing import NulForbiddingParser
from tap_auth.errors import AuthzError, ScopeDenied
from tap_auth.middleware import insufficient_scope_challenge
from tap_auth.ninja_auth import SESSION, CredentialRefused

logger = logging.getLogger(__name__)


def refusal_response(exc: CredentialRefused) -> HttpResponse:
    """The answer to a refused credential: its status and challenge, no detail, no cookie (contract #2 M6)."""
    response = HttpResponse(b"", status=exc.status, content_type="text/plain")
    response["WWW-Authenticate"] = exc.challenge
    return response


def new_api(urls_namespace: str) -> NinjaAPI:
    """A NinjaAPI configured as tap_api's: ``SESSION`` default, the description behind :func:`docs_access`,
    the NUL-refusing parser, the refusal and denial handlers, and the public ``GET /`` root.

    Production has one (:data:`api`); tests build another to mount fixture apps the same way.
    TAP-IMPLEMENTS: req-tap-api-route-shape@afebbebbb3bb/0ddd64ddbb11 (surface) — the one API under /api/: root, docs, openapi.json and the per-label mounts
    """
    target = NinjaAPI(
        title="TAP API",
        version="1",
        urls_namespace=urls_namespace,
        auth=SESSION,
        # The paths come from the reserved-label constant, so the boot check and the URLconf read one list
        # (req-tap-api-reserved-labels-2).
        docs_url=f"/{DOCS_SEGMENT}",
        openapi_url=f"/{OPENAPI_SEGMENT}",
        # Q9: the description is not public. A session or a valid instance token reads it.
        docs_decorator=docs_access,
        # Every JSON body / query param / form field passes through the parser —
        # NUL rejection lives there so no route (core or plugin) can carry U+0000
        # into a PostgreSQL write or filter (psycopg DataError = 500 otherwise).
        parser=NulForbiddingParser(),
    )

    @target.exception_handler(CredentialRefused)
    def _credential_refused(request: HttpRequest, exc: CredentialRefused) -> HttpResponse:
        return refusal_response(exc)

    @target.exception_handler(AuthzError)
    def _authz_denied(request: HttpRequest, exc: AuthzError) -> Any:
        """Translate a tap_auth authorization denial to a 403 (req-tap-auth-policy:
        edge layers translate denials to 403). Covers missing/inactive actor,
        unknown capability, capability denied, and actor-kind errors. The
        `unguarded_operation` defect is NOT an AuthzError and remains a 500 — it is
        an internal wiring flaw, not a denial.

        A ``ScopeDenied`` (the human holds the capability, the token's scopes do not grant it) also
        carries ``WWW-Authenticate: Bearer error="insufficient_scope", scope="<capability>"``, so a
        client can ask for a token that grants it (RFC 6750 §3.1; contract #2 SC on tap#1766; owner
        ruling Q7a).

        TAP-IMPLEMENTS: req-tap-api-bearer-audience@b3a4c039115f/a62c11174f5f (enforcement) — the 403 for a token whose scopes do not grant the operation's capability names that capability
        """
        response = target.create_response(request, {"detail": str(exc), "reason": exc.reason}, status=403)
        if isinstance(exc, ScopeDenied):
            response["WWW-Authenticate"] = insufficient_scope_challenge(exc.capability)
        return response

    @target.get("/", auth=None, tags=["Meta"])
    def api_root(request: HttpRequest) -> dict[str, Any]:
        """Version info for this API. tap_api's one public operation (req-tap-api-credentials-4)."""
        return {"version": "1", "latest": True}

    return target


def mount_routers(target: NinjaAPI, mounts: list[Any]) -> None:
    """Mount each router at ``/<label>/`` under ``target``, and apply its deprecations."""
    for mount in mounts:
        logger.info("[acf9] Mounting API router: %s -> %s", mount.prefix, mount.tag)
        target.add_router(f"/{mount.label}/", mount.router, tags=[mount.tag])
    apply_deprecations(target)


def register_mounts(mounts: list[Any]) -> None:
    """Register each switched mount with tap_auth.

    For a mount whose operations accept a kind besides the session, calls
    ``tap_auth.route_credentials.register_mount_credentials`` with the union of kinds, the mount's live
    switch reader, and the app's signed-request scheme when it declares ``signed_request``
    (req-tap-api-credentials-3; contract #2 M4). A session-only mount registers nothing.
    """
    from tap_api.mounts import SIGNED_SCHEME_HOOK
    from tap_api.switch import serving_reader
    from tap_auth.route_credentials import register_mount_credentials

    for mount in mounts:
        if not mount.switched:
            continue
        scheme = getattr(mount.app_config, SIGNED_SCHEME_HOOK)() if "signed_request" in mount.kinds else None
        register_mount_credentials(
            mount.prefix,
            kinds=mount.kinds,
            is_serving=serving_reader(mount.label),
            signed_request=scheme,
        )


#: Every standard HTTP method. The retired ``/api/v1/`` answers 404 to each (req-tap-api-route-shape-3).
RETIRED_METHODS: Final = ["GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE", "TRACE"]


def _gone() -> HttpResponse:
    return HttpResponse(b"", status=404, content_type="text/plain")


def retire_global_version(target: NinjaAPI) -> None:
    """Answer 404 on ``/v1``, ``/v1/`` and ``/v1/<anything>`` under ``target``, for every standard method.

    The one-release transition is gone (req-tap-api-v1-transition, Retired). These are hidden operations
    of the API itself, not plain Django views: Django's CSRF middleware does not run on them, so a POST
    with no CSRF token, or a token-bearing agent, gets the same 404 as anyone else and never a 403. They
    take no credential and serve nothing, and they add no OpenAPI entry. ``v1`` stays a reserved label,
    so no app can mount there.

    Evidence for req-tap-api-route-shape-3 is its ACID-citing tests; the requirement's enforcement claim
    is ``docs_access``'s (one claim per requirement and role).
    """
    from tap_api.mounts import V1_SEGMENT

    def v1_bare(request: HttpRequest) -> HttpResponse:
        return _gone()

    def v1_root(request: HttpRequest) -> HttpResponse:
        return _gone()

    def v1_rest(request: HttpRequest, rest: str) -> HttpResponse:
        return _gone()

    hidden: dict[str, Any] = {"auth": None, "include_in_schema": False}
    target.api_operation(RETIRED_METHODS, f"/{V1_SEGMENT}", **hidden)(v1_bare)
    target.api_operation(RETIRED_METHODS, f"/{V1_SEGMENT}/", **hidden)(v1_root)
    target.api_operation(RETIRED_METHODS, f"/{V1_SEGMENT}/{{path:rest}}", **hidden)(v1_rest)


api = new_api("tap-api")


_built = False
_build_lock = threading.Lock()


def build_api() -> NinjaAPI:
    """Mount every installed app's router on :data:`api` (:func:`mount_routers`). Runs once per process."""
    global _built
    with _build_lock:
        if _built:
            return api
        from tap_api.mounts import installed_mounts

        mounts = installed_mounts()
        retire_global_version(api)
        mount_routers(api, mounts)
        register_mounts(mounts)
        _built = True
    return api
