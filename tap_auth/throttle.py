"""Per-client throttle on the anonymous sign-in ceremony routes (req-tap-auth-passkey-webauthn-17).

The passkey ceremony endpoints and the SAML sign-in start are reachable by anyone, and each call
mints server-side state (a challenge in the session, an AuthnRequest) or spends a signature check.
Nothing bounded how often one client could call them (Q140c; ``webauthn-13``'s "ceremony/redeem
endpoints are throttled" clause).

The limiter is allauth's, not a TAP one: ``allauth.core.ratelimit.consume_or_429`` keeps its
counters in Django's default cache (the ``DatabaseCache``, so they survive a web-container swap and
need no Redis), keys a per-``ip`` rate on the account adapter's ``get_client_ip``, and answers 429.
``TapAccountAdapter.get_client_ip`` answers with ``tap.proxy_trust.client_ip``, TAP's one client
address, so behind the declared proxy each client is counted by its own address
(``webauthn-19``, ``req-tap-serving-proxy-5``). Each throttled route
names an allauth rate-limit *action*; the action's rate is declared in ``ACCOUNT_RATE_LIMITS`` in
``tap/settings.py`` beside the source it came from. django-axes was considered and is the wrong
tool here: it locks out repeated *failed credential checks*, and an options call checks no
credential.

Routes are matched by URL name (``ResolverMatch.url_name``), never by the namespaced
``view_name``, so a route mounted under a namespace is still throttled, and a route that has not
landed yet (``saml_login``, while the SAML
provider is being built, ``tap_auth/specs/spec-tap-auth-saml-v0.md``) is throttled the moment it is
mounted under that name, with no edit here.

Only the methods that start or finish a ceremony spend budget (``COUNTED_METHODS``). The passkey
routes are POST-only views, so only a POST is counted there. A GET, HEAD or OPTIONS request gets
405 from the view and spends nothing, because any page could make a visitor's browser send one and
drain that address's budget (CSRF refuses a cross-site POST before this middleware runs). The SAML
sign-in start is a POST too: ``SOCIALACCOUNT_LOGIN_ON_GET`` stays False (owner ruling Q183a), so a GET
of ``saml_login`` only shows allauth's confirm page and is not counted either.

A throttled action with no declared rate would be silently unlimited (allauth treats a missing
action as "no limit"), so the middleware refuses to start until every action it uses has one
(Q85c: no silent defaults).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse

logger = logging.getLogger(__name__)

#: URL name -> allauth rate-limit action. Both halves of one ceremony share one action, so a
#: client's budget counts calls to either.
THROTTLED_ROUTES: dict[str, str] = {
    "passkey_login_options": "tap_passkey_login",
    "passkey_login_verify": "tap_passkey_login",
    "passkey_enroll_options": "tap_passkey_enroll",
    "passkey_enroll_verify": "tap_passkey_enroll",
    # The SAML provider's sign-in start (allauth's `saml_login`), once it is mounted.
    "saml_login": "tap_saml_login",
}

#: The request methods that spend budget on each throttled route. A method not listed passes through
#: uncounted: a safe method can be sent cross-site, so counting one on a POST-only route would let
#: any page drain a visitor's budget.
COUNTED_METHODS: dict[str, frozenset[str]] = {
    "passkey_login_options": frozenset({"POST"}),
    "passkey_login_verify": frozenset({"POST"}),
    "passkey_enroll_options": frozenset({"POST"}),
    "passkey_enroll_verify": frozenset({"POST"}),
    # The SAML sign-in start is a POST from TAP's login page (Q183a: no GET start).
    "saml_login": frozenset({"POST"}),
}


def undeclared_actions() -> list[str]:
    """The throttled actions with no rate in ``ACCOUNT_RATE_LIMITS``, sorted."""
    from allauth.account import app_settings

    rates = app_settings.RATE_LIMITS
    return sorted({action for action in THROTTLED_ROUTES.values() if not rates.get(action)})


class CeremonyThrottleMiddleware:
    """Answer 429 to a client over the declared rate on a throttled route (req-tap-auth-passkey-webauthn-17)."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        missing = undeclared_actions()
        if missing:
            raise ImproperlyConfigured(
                "ACCOUNT_RATE_LIMITS declares no rate for the ceremony throttle action(s) "
                f"{', '.join(missing)}; each must be stated (req-tap-auth-passkey-webauthn-17)"
            )
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        return self.get_response(request)

    def process_view(
        self, request: HttpRequest, view_func: Any, view_args: Any, view_kwargs: Any
    ) -> HttpResponse | None:
        match = request.resolver_match
        # url_name, not view_name: a namespaced mount (`ns:saml_login`) must not slip past (fail-open).
        route = match.url_name if match is not None else None
        action = THROTTLED_ROUTES.get(route) if route is not None else None
        if route is None or action is None or request.method not in COUNTED_METHODS[route]:
            return None
        from allauth.core.ratelimit import consume_or_429

        response: HttpResponse | None = consume_or_429(request, action=action, limit_get=request.method == "GET")
        if response is not None:
            # Route and action only: the client's address is allauth's key and is not logged here.
            logger.warning("[c7e4] ceremony throttle refused route=%s action=%s", route, action)
        return response
