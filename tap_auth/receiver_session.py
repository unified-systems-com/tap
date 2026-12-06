"""The ``tap_auth.session`` receiver authenticator (req-tap-cares-receiver-authenticators; owner ruling 2026-12-04, Q45).

It reads TAP's normal login session and reports the logged-in user as the caller
(``principal_kind = tap_user``), with no delegator, client or scopes. It is the only authenticator
through which a receiver consults cookies, and a receiver that names it gets the gate's login check
and Django's CSRF check before its handler runs (``tap_cares.receivers.gate``, step 3a).

``tap_auth`` does not import ``tap_cares``: the class meets the authenticator contract
(``authenticate(self, request, ctx)``) by shape, and ``tap_cares.receivers.authenticators`` names it
by path.
"""

from __future__ import annotations

from typing import Any, ClassVar


class SessionAuthenticator:
    """Report the session's logged-in user, or ``missing`` for an anonymous request."""

    NAME: ClassVar[str] = "tap_auth.session"

    def authenticate(self, request: Any, ctx: Any) -> None:
        user = request.session_user() if callable(request.session_user) else None
        if user is None or not getattr(user, "is_authenticated", False):
            ctx.authn_failed("missing")
            return
        ctx.authenticated("tap_user", user)
