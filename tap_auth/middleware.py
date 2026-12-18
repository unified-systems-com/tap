"""Edge AuthN → actor-context binding middleware (req-tap-auth-service-boundary).

An authenticated HTTP request resolves to a named TAP actor at the edge; the
service boundary then authorizes (req-tap-auth-policy). This middleware binds a
`CallerContext` from `request.user` for the duration of the request and restores
the prior context afterward, so the actor never leaks across requests
(req-tap-auth-logging boundary-clearing).

An unauthenticated request binds a `None`-actor context: the on-by-default
read/write enforcement then denies graph access (the user reaches a no-access
page / 403), per "passing request authentication never implies permission".

The prior context is saved and restored (rather than cleared to None) so that:
  - in production, where each request begins with no context, the prior is None
    and the request still ends clean — no cross-request leak;
  - under test, where an autouse fixture binds the test actor, service calls made
    after a test client request still see that actor.

The authorization ledger is managed by per-operation scopes (the decorators /
`authorized()`), not here.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast

import requests
from django.conf import settings
from django.contrib.auth.middleware import LoginRequiredMiddleware
from django.core.exceptions import RequestDataTooBig, TooManyFieldsSent, TooManyFilesSent
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseBase,
    HttpResponseForbidden,
)
from django.shortcuts import render

from tap.crypto_errors import explain_crypto_error
from tap_auth.errors import AuthzError, ScopeDenied
from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context

if TYPE_CHECKING:
    from django.contrib.auth.models import AbstractUser

logger = logging.getLogger(__name__)

# The federated login initiations allauth serves (req-tap-auth-google-oidc-13). allauth 65's
# OAuth2 providers read two request-controlled query parameters into the authorization request:
# ``?scope=a,b`` is appended to the configured scopes (``get_scope_from_request``), and
# ``?auth_params=k=v&...`` is merged OVER every generated parameter (``get_auth_params_from_request``
# then ``OAuth2Client.get_redirect_url``'s ``params.update``), scope and redirect_uri included. Both
# are read from the query string only, never the body. A request carrying either is refused.
# Matched on ``path_info``, the path Django routes on, so a deployment script prefix cannot move
# the login view out from under the check.
_PROVIDER_LOGIN_PATH = re.compile(r"^/auth/(?:oidc/[^/]+|github)/login/$")
_REQUEST_AUTH_OVERRIDES = ("scope", "auth_params")


class CallerContextMiddleware:
    """Bind a CallerContext from request.user for the request lifecycle, and
    translate an authorization denial that escapes a web view into a 403."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if _PROVIDER_LOGIN_PATH.match(request.path_info) and any(
            name in request.GET for name in _REQUEST_AUTH_OVERRIDES
        ):
            # A fixed label, never the path: the provider segment is unresolved request input, and a
            # raw path could carry control characters into the auth log (CWE-117).
            route = "github" if request.path_info.startswith("/auth/github/") else "oidc"
            logger.warning("[c3a1] login refused: request-supplied authorization parameters on the %s login", route)
            return HttpResponseBadRequest("A sign-in link cannot choose its own scopes or authorization parameters.")
        authed = getattr(request.user, "is_authenticated", False)
        user = cast("AbstractUser | None", request.user if authed else None)
        prior = get_caller_context()
        set_caller_context(CallerContext(user=user, scope_ceiling=_scope_ceiling(request)))
        try:
            return self.get_response(request)
        finally:
            set_caller_context(prior)

    def process_exception(self, request: HttpRequest, exception: Exception) -> HttpResponse | None:
        """Translate an auth-edge exception escaping a web view into a branded,
        actionable response rather than a raw 500/traceback:

        - a tap_auth authorization denial (`AuthzError`) → 403 no-access
          (req-tap-auth-policy: web layers translate denials to a 403);
        - a transient identity-provider reachability failure DURING the OAuth
          login/callback flow (`requests.RequestException` on an `/auth/` path) →
          a retryable 503 page (req-tap-auth-google-oidc callback hardening).
          allauth's callback fetches the provider discovery doc, exchanges the
          code, and fetches userinfo with `requests`; a network blip there is
          otherwise an uncaught 500 on a load-bearing path.

        - a FIPS/algorithm clash DURING the OAuth login flow — under `TAP_FIPS=1`
          an IdP signing its `id_token` with a non-approved algorithm (JWS
          `ES256K`, or RSA < 2048) fails inside allauth's `jwtkit.fetch_key ->
          algorithm.from_jwk()` with `cryptography.exceptions.InternalError:
          Unknown OpenSSL error` or `ValueError: Unable to sign/verify with this
          key`. Neither is a `PyJWTError` nor an allauth error type, so it escapes
          both allauth's handler and the AuthzError/RequestException branches
          above → an uncaught 500 with no hint that FIPS is the cause. Rendered
          instead as a branded 502 (req-tap-auth-google-oidc-fips-algorithm).
          `tap.crypto_errors.explain_crypto_error` recognizes the signatures;
          design: docs/misc/doc-fips-assessment-record.md sec 5.3.

        Scope is deliberate. `unguarded_operation` is NOT an AuthzError and stays
        a 500 — an internal defect, not a denial. A `RequestException` (or a
        crypto error) from any non-auth view likewise stays a 500 (a real
        defect): only the login flow, the one place TAP makes outbound IdP calls
        and verifies IdP-signed tokens inside a request, is rescued."""
        if isinstance(exception, ScopeDenied):
            logger.warning("[a6b8] web authz denied: reason=%s path=%s", exception.reason, request.path)
            forbidden = HttpResponseForbidden(b"")
            forbidden["WWW-Authenticate"] = insufficient_scope_challenge(exception.capability)
            return forbidden
        if isinstance(exception, AuthzError):
            logger.warning("[a6b7] web authz denied: reason=%s path=%s", exception.reason, request.path)
            return HttpResponseForbidden(f"Forbidden ({exception.reason}). You do not have access to this resource.")
        if request.path.startswith("/auth/"):
            if isinstance(exception, requests.RequestException):
                logger.warning(
                    "[55c6] identity provider unreachable during login: path=%s error=%s",
                    request.path,
                    type(exception).__name__,
                )
                response = render(request, "tap_web/auth/provider_unreachable.html", status=503)
                response["Retry-After"] = "10"
                return response
            explanation = explain_crypto_error(exception)
            if explanation is not None:
                # Not transient (a 503 with Retry-After would invite a pointless retry loop) —
                # the upstream IdP returned something this FIPS-mode instance cannot process, so 502.
                logger.warning(
                    "[1d67] FIPS-mode crypto refusal during login: path=%s error=%s detail=%s",
                    request.path,
                    type(exception).__name__,
                    explanation,
                )
                return render(
                    request,
                    "tap_web/auth/provider_algorithm_unsupported.html",
                    {"crypto_error_detail": explanation},
                    status=502,
                )
        return None


def _scope_ceiling(request: HttpRequest) -> frozenset[str] | None:
    """The credential's scopes for an OAuth bearer or ``idp_jwt`` request; ``None`` for a session or a signed
    request (Q7a; req-tap-auth-idp-jwt-5)."""
    credential = getattr(request, "tap_credential", None)
    if credential is None or credential.kind not in ("oauth_bearer", "idp_jwt"):
        return None
    return frozenset(credential.scopes)


def insufficient_scope_challenge(capability: str) -> str:
    """The ``WWW-Authenticate`` value for a token that lacks ``capability`` (RFC 6750 §3.1)."""
    return f'Bearer error="insufficient_scope", scope="{capability}"'


#: The path Django admin is mounted at when the boot profile turns it on (tap/urls.py).
ADMIN_PREFIX = "/admin/"


class SamlLinkSessionMiddleware:
    """End a session from a SAML sign-in once its link is no longer active (req-tap-auth-saml-session-4).

    ``unlink_external_identity`` deletes the sessions it finds, but a sign-in that passed the link check just
    before the unlink can save its session after that scan. So the link is checked on every request of a
    session that carries one: one primary-key lookup, only for SAML sessions. The user id comes from the
    session itself, so ``request.user`` is not evaluated here.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        from django.contrib.auth import SESSION_KEY, logout

        from tap_auth.adapter import SAML_LINK_SESSION_KEY
        from tap_auth.models import ExternalIdentity, ExternalIdentityStatus

        session = getattr(request, "session", None)
        if session is None:
            return self.get_response(request)
        link_pk = session.get(SAML_LINK_SESSION_KEY)
        if link_pk is not None:
            live = ExternalIdentity.objects.filter(
                pk=link_pk, status=ExternalIdentityStatus.ACTIVE, user_id=session.get(SESSION_KEY)
            ).exists()
            if not live:
                logger.warning("[3441] SAML session ended: its identity link is no longer active")
                logout(request)
        return self.get_response(request)


class TapLoginRequiredMiddleware(LoginRequiredMiddleware):
    """Default-deny login wall (req-tap-auth-service-boundary).

    Subclasses Django's `LoginRequiredMiddleware` so every view requires an
    authenticated session by default, EXCEPT requests whose path starts with a
    prefix in `settings.TAP_LOGIN_EXEMPT_PREFIXES`. Those prefixes each carry
    their own enforcement (the login routes, the API's session_auth → 401, the
    Django admin login while admin is mounted, static assets), so applying an HTML login redirect on
    top would either loop or corrupt non-HTML clients.

    A non-exempt anonymous request is redirected to `LOGIN_URL` with `?next=` —
    fail-closed. This is a coarse, request-level gate that complements (never
    replaces) the service-boundary capability checks: passing the wall proves a
    named session exists, not that the actor may read/write the grid.
    """

    def process_view(
        self,
        request: HttpRequest,
        view_func: Callable[..., HttpResponseBase],
        view_args: tuple[object, ...],
        view_kwargs: dict[str, object],
    ) -> HttpResponseBase | None:
        path = request.path_info
        for prefix in getattr(settings, "TAP_LOGIN_EXEMPT_PREFIXES", ()):
            if path.startswith(prefix):
                return None
        # Django admin carries its own staff login, so it is exempt, but only while it is mounted
        # (req-tap-auth-django-admin). Off, /admin/ is walled like any other path.
        if getattr(settings, "TAP_DJANGO_ADMIN_ENABLED", False) and path.startswith(ADMIN_PREFIX):
            return None
        return super().process_view(request, view_func, view_args, view_kwargs)


def _refusal(status: int, challenge: str | None) -> HttpResponse:
    """A refusal with no detail in its body. Only a 401 carries a challenge."""
    response = HttpResponse(b"", status=status, content_type="text/plain")
    if challenge:
        response["WWW-Authenticate"] = challenge
    return response


class CredentialMiddleware:
    """Resolve an explicit credential before anything reads the session user (contract #2 section 2).

    Directly after ``AuthenticationMiddleware`` and before ``CallerContextMiddleware``. On a path under a
    registered mount that is serving:

    - no explicit credential: nothing happens; the request continues on the session path (cookies, CSRF);
    - a kind the mount does not accept: 401 ``Bearer error="invalid_token"``, audited ``kind_not_accepted``;
    - a credential that fails: 400 (``malformed`` bearer), 401, or 413 (an oversize signed body), with the
      resolver's challenge, audited; no view runs;
    - a credential that succeeds: ``request.user`` is its principal, the session cookie is ignored for the
      request, CSRF is not enforced, and ``request.tap_credential`` is set.

    On any other path, or a mount that is off, it does nothing at all: ``Accepts`` answers those.
    An infrastructure fault answers a sanitized 500 and logs only the exception's class.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        try:
            refused = self._resolve(request)
        except (TooManyFieldsSent, TooManyFilesSent):
            # A request Django itself refuses to parse is the client's error, answered 400 as Django would,
            # not an authentication fault. A credential its headers already show is audited.
            _audit_unjudged(request, reason="malformed", status=400)
            return _refusal(400, None)
        except RequestDataTooBig:
            # The body is over Django's in-memory limit (DATA_UPLOAD_MAX_MEMORY_SIZE): refused, not a fault.
            # A credential its headers already show is audited (req-tap-auth-oauth-middleware-6).
            _audit_unjudged(request, reason="body_too_large", status=413)
            return _refusal(413, None)
        except Exception as exc:  # an infrastructure fault: never a request outcome
            logger.error("[c7d0] authentication infrastructure fault: %s", type(exc).__name__)
            _audit_unjudged(request, reason="resolver_error", status=500)
            return _refusal(500, None)
        if refused is not None:
            return refused
        credential = getattr(request, "tap_credential", None)
        if credential is None:
            return self.get_response(request)
        from tap_auth.apps import CREDENTIAL_PROVENANCE_KEY
        from tap_auth.audit import request_id
        from tap_grid.batch_provenance import batch_provenance

        # Every batch this request creates records which credential made it (owner rulings Q13a, Q13b).
        provenance = {
            "kind": credential.kind,
            "mount": credential.mount,
            "client_id": credential.client_id,
            "credential_handle": credential.credential_handle,
            "request_id": request_id(request),
        }
        with batch_provenance("tap_auth", CREDENTIAL_PROVENANCE_KEY, provenance):
            return self.get_response(request)

    def _resolve(self, request: HttpRequest) -> HttpResponse | None:
        from tap_auth.audit import record_auth_failure
        from tap_auth.route_credentials import explicit_kind, mount_for_path

        mount = mount_for_path(request.path_info)
        if mount is None or not mount.is_serving():
            return None
        kind = explicit_kind(request, mount)
        if kind is None:
            return None
        if kind not in mount.kinds:
            record_auth_failure(
                request, kind=kind, reason="kind_not_accepted", credential_handle="", mount=mount.mount, status=401
            )
            return _refusal(401, 'Bearer error="invalid_token"')
        if kind == "oauth_bearer":
            return self._bearer(request, mount)
        if kind == "idp_jwt":
            return self._idp_jwt(request, mount)
        return self._signed(request, mount)

    def _bearer(self, request: HttpRequest, mount: Any) -> HttpResponse | None:
        from tap_auth.agent_tokens import instance_audience, validate_access_token
        from tap_auth.audit import record_auth_failure
        from tap_auth.origin import canonical_origin
        from tap_auth.route_credentials import ResolvedCredential, token_outside_header

        verdict = validate_access_token(
            request.META.get("HTTP_AUTHORIZATION"),
            resource=instance_audience(),
            metadata_resource=canonical_origin() + mount.mount,
            query_has_token=token_outside_header(request, mount),
        )
        if not verdict.ok:
            status = 400 if verdict.reason == "malformed" else 401
            record_auth_failure(
                request,
                kind="oauth_bearer",
                reason=verdict.reason,
                credential_handle=verdict.credential_handle,
                mount=mount.mount,
                status=status,
            )
            return _refusal(status, verdict.challenge)
        _bind(
            request,
            ResolvedCredential(
                kind="oauth_bearer",
                mount=mount.mount,
                user=verdict.user,
                client_id=verdict.client_id,
                scopes=verdict.scopes,
                credential_handle=verdict.credential_handle,
            ),
        )
        return None

    def _idp_jwt(self, request: HttpRequest, mount: Any) -> HttpResponse | None:
        from tap_auth.audit import record_auth_failure
        from tap_auth.idp_jwt import CHALLENGE, issuer_for, verify
        from tap_auth.route_credentials import ResolvedCredential, token_outside_header

        authorization = request.META.get("HTTP_AUTHORIZATION")
        issuer = issuer_for(authorization)
        if issuer is None:  # classification and resolution read the same header; a programming error
            raise RuntimeError("idp_jwt resolver reached without a configured issuer")
        if token_outside_header(request, mount):
            # As for an OAuth token: a token in the query or body is refused, header or not (contract 1).
            verdict_reason, status, handle = "malformed", 400, issuer.id
        else:
            verdict = verify(authorization, issuer)
            if verdict.ok:
                _bind(
                    request,
                    ResolvedCredential(
                        kind="idp_jwt",
                        mount=mount.mount,
                        user=verdict.user,
                        client_id=verdict.client_id,
                        scopes=verdict.scopes,
                        credential_handle=verdict.credential_handle,
                    ),
                )
                return None
            verdict_reason, handle = verdict.reason, verdict.credential_handle
            # The issuer's keys being unreachable is not the caller's fault and is worth retrying.
            status = {"malformed": 400, "jwks_unavailable": 503}.get(verdict_reason, 401)
        record_auth_failure(
            request, kind="idp_jwt", reason=verdict_reason, credential_handle=handle, mount=mount.mount, status=status
        )
        return _refusal(status, CHALLENGE if status == 401 else None)

    def _signed(self, request: HttpRequest, mount: Any) -> HttpResponse | None:
        from tap_auth.audit import record_auth_failure
        from tap_auth.route_credentials import ResolvedCredential
        from tap_auth.signed_request import verify

        scheme = mount.signed_request
        verdict = verify(request, scheme)
        if not verdict.ok:
            record_auth_failure(
                request,
                kind="signed_request",
                reason=verdict.reason,
                credential_handle=verdict.credential_handle,
                mount=mount.mount,
                status=verdict.status,
            )
            return _refusal(verdict.status, scheme.challenge if verdict.status == 401 else None)
        _bind(
            request,
            ResolvedCredential(
                kind="signed_request",
                mount=mount.mount,
                user=verdict.user,
                client_id="",
                scopes=(),
                credential_handle=verdict.credential_handle,
            ),
        )
        return None


def _audit_unjudged(request: HttpRequest, *, reason: str, status: int) -> None:
    """Best effort: the audit record for a credential refused before it could be judged.

    The kind comes from the headers and query only (:func:`header_kind`), never the body, which may be
    the very thing that could not be read.
    """
    from tap_auth.audit import record_auth_failure
    from tap_auth.route_credentials import header_kind, mount_for_path

    try:
        mount = mount_for_path(request.path_info)
        kind = header_kind(request, mount) if mount is not None else None
        if mount is not None and kind is not None:
            record_auth_failure(
                request, kind=kind, reason=reason, credential_handle="", mount=mount.mount, status=status
            )
    except Exception as exc:  # the audit must not turn a sanitized 500 into an unhandled one
        logger.error("[c7d1] the audit of an authentication fault failed: %s", type(exc).__name__)


def _bind(request: HttpRequest, credential: Any) -> None:
    """Make the credential's principal the request's user, replacing the lazy session user unevaluated."""
    user = credential.user

    async def auser() -> Any:
        return user

    request.user = user
    request.auser = auser
    request._dont_enforce_csrf_checks = True  # type: ignore[attr-defined]
    request.tap_credential = credential  # type: ignore[attr-defined]
