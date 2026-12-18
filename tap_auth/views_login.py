"""Native passkey login — the IdP-free front door (req-tap-auth-passkey-rollout-2).

A zero-provider TAP instance has no federated login and (in passwordless mode) no
password login, so it needs a first-party authentication view. This is it:

    GET  /auth/passkey/login/          → login page ("Sign in with a passkey")
    POST /auth/passkey/login/options/  → usernameless authentication options
    POST /auth/passkey/login/verify/   → verify assertion + establish session

The ceremony is usernameless / discoverable: the user is unknown until the assertion
verifies (req-tap-auth-passkey-webauthn-9/-10). On success we finalize with
``auth.login`` under the :class:`PasskeyBackend`, cycling the session key. The page is
under ``/auth/`` so the login wall never gates it (that would loop).
"""

from __future__ import annotations

import logging
from typing import Any

from django.conf import settings
from django.contrib.auth import login as auth_login
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from tap_auth.http import read_json
from tap_auth.passkey import ceremony, challenge, config

logger = logging.getLogger(__name__)

_PASSKEY_BACKEND = "tap_auth.auth_backends.PasskeyBackend"
_CHALLENGE_KIND = "auth"


def _passkeys_enabled(view: Any) -> Any:
    """404 when the record turns passkey sign-in off (``auth.passkeys_enabled: false``,
    req-tap-auth-saml-lockdown-2): the ceremony's options and verify endpoints do not exist, nor do the
    enrollment routes, whose verify signs the person in. The login page itself still serves, without a
    passkey control, because it carries the SAML button (Q183b)."""
    import functools

    from django.http import Http404

    @functools.wraps(view)
    def wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if not getattr(settings, "TAP_PASSKEYS_ENABLED", True):
            raise Http404
        response: HttpResponse = view(request, *args, **kwargs)
        return response

    return wrapped


def saml_buttons() -> list[dict[str, str]]:
    """The SAML sign-in buttons TAP's login page shows (req-tap-auth-saml-lockdown-4, owner ruling Q183b).

    One per serving ``saml`` provider, in record order, each ``{"id", "label"}``. Under
    ``auth.only_provider`` only that provider's button: providers stating ``also_allowed: true`` keep
    their routes but get no button ("just that one button"). Settings already dropped the providers that
    do not serve (``providers_allowed_beside``), so a provider with no app never gets a button.
    """
    only = getattr(settings, "TAP_AUTH_ONLY_PROVIDER", None)
    buttons = []
    for provider in getattr(settings, "TAP_AUTH_PROVIDERS", None) or []:
        if not isinstance(provider, dict) or provider.get("type") != "saml" or not provider.get("id"):
            continue
        if only and provider["id"] != only:
            continue
        provider_id = str(provider["id"])
        buttons.append({"id": provider_id, "label": str(provider.get("display_name") or provider_id)})
    return buttons


@require_GET
@ensure_csrf_cookie
def login_page(request: HttpRequest) -> HttpResponse:
    """Render the native passkey login page (LOGIN_URL target).

    ``local_password_enabled`` decides whether the page offers the password fallback
    (req-tap-auth-passkey-rollout-5). It mirrors ``TAP_LOCAL_PASSWORD_ENABLED`` exactly,
    so the link's visibility tracks the capability: ``TapModelBackend`` refuses password
    auth everywhere when the flag is False, and a link to a path that refuses is worse
    than no link. The fallback is allauth's already-mounted, already-rate-limited login
    view rather than a native one — see the requirement for why serving our own would
    mean rebuilding brute-force protection.

    ``canonical_login_url`` is set exactly when this request arrived on an origin the
    passkey ceremony will refuse (req-tap-auth-passkey-rollout-6). The ceremony origin
    is pinned EXACTLY (scheme+host+port, req-tap-auth-passkey-webauthn-7), and dev
    sessions are also reachable at the labeled ``<name>.tap.localhost`` alias — where
    the browser rejects RP-ID ``localhost`` before any prompt appears. Detecting the
    mismatch server-side lets the page say "sign in over there" BEFORE the click,
    instead of a dead button and a post-hoc SecurityError message.

    The page also offers each serving SAML provider as a POST button (``saml_buttons``, Q183b). It is
    served whatever ``auth.passkeys_enabled`` says, because under ``auth.only_provider`` it is where the
    login wall sends people (req-tap-auth-saml-lockdown-2/-3). There it shows only the one SAML button:
    no passkey control and no password link. With passkeys off, the ceremony endpoints still answer 404.
    """
    lockdown = bool(getattr(settings, "TAP_AUTH_ONLY_PROVIDER", None))
    passkeys = getattr(settings, "TAP_PASSKEYS_ENABLED", True) and not lockdown
    return render(
        request,
        "tap_web/auth/passkey_login.html",
        {
            "next": _safe_next(request),
            "local_password_enabled": settings.TAP_LOCAL_PASSWORD_ENABLED and not lockdown,
            "passkeys_offered": passkeys,
            "saml_buttons": saml_buttons(),
            "canonical_login_url": _canonical_login_url(request) if passkeys else None,
        },
    )


def _canonical_login_url(request: HttpRequest) -> str | None:
    """The same login URL on the pinned ceremony origin, or None if already there.

    Comparison is exact-origin (scheme+host+port), mirroring the server-side assertion
    check — if verify would reject this origin, the page should say so up front. When
    ``TAP_PASSKEY_ORIGIN`` is unset the page renders no signpost and the ceremony
    endpoints raise their own configuration error; a misconfigured instance must not
    500 the login page itself.
    """
    try:
        origins = config.expected_origins()
    except ImproperlyConfigured:
        return None
    request_origin = f"{request.scheme}://{request.get_host()}"
    if request_origin in origins:
        return None
    return origins[0].rstrip("/") + request.get_full_path()


@_passkeys_enabled
@require_POST
def login_options(request: HttpRequest) -> HttpResponse:
    """Return usernameless (discoverable) authentication options + stash the challenge.

    An anonymous session that holds only the challenge expires with it
    (req-tap-auth-passkey-webauthn-16); the login that follows restores the normal length
    (``tap_auth.signals.restore_session_length_on_login``).
    """
    options_json, challenge_bytes = ceremony.authentication_options()
    challenge.stash(request.session, _CHALLENGE_KIND, challenge_bytes)
    challenge.bound_anonymous_session(request, _CHALLENGE_KIND)
    logger.info("[f985] passkey login options issued")
    return HttpResponse(options_json, content_type="application/json")


@_passkeys_enabled
@require_POST
def login_verify(request: HttpRequest) -> HttpResponse:
    """Verify the assertion and establish an authenticated session (key cycled)."""
    body = read_json(request)
    credential = body.get("credential")
    if not isinstance(credential, dict):
        return JsonResponse({"error": "invalid assertion"}, status=400)

    stashed = challenge.pop(request.session, _CHALLENGE_KIND)
    if stashed is None:
        logger.warning("[173c] passkey login without a live challenge")
        return JsonResponse({"error": "authentication failed"}, status=400)
    expected_challenge, _bound = stashed

    try:
        user = ceremony.authenticate(credential, expected_challenge)
    except ceremony.PasskeyCeremonyError:
        # One generic client-facing failure — clone / forgery / UV-absent / unknown
        # credential are already discriminated in the audit log, never to the client.
        return JsonResponse({"error": "authentication failed"}, status=400)

    auth_login(request, user, backend=_PASSKEY_BACKEND)
    redirect_to = str(body.get("next") or "") or _safe_next(request)
    if not url_has_allowed_host_and_scheme(redirect_to, allowed_hosts={request.get_host()}):
        redirect_to = "/"
    logger.info("[160c] passkey login ok user=%s", user.pk)
    return JsonResponse({"redirect": redirect_to})


def _safe_next(request: HttpRequest) -> str:
    candidate = request.GET.get("next", "")
    if candidate and url_has_allowed_host_and_scheme(candidate, allowed_hosts={request.get_host()}):
        return candidate
    return "/"
