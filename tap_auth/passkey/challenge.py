"""Server-side WebAuthn challenge store — single-use + TTL (req-tap-auth-passkey-webauthn-9).

py_webauthn mints the challenge (>=16B CSPRNG; library default 64B) and verifies the
value passed to it, but it does NOT store, bind, or expire it — that is entirely
TAP's responsibility. TAP stashes the challenge in the Django session and consumes
it atomically (``pop``) so a challenge minted for one ceremony cannot be redeemed in
another. Binding is by ceremony ``kind`` + the session itself: registration/
enrollment additionally carries the invitation/user it is bound to; authentication
(usernameless) is bound to the session only — the user is unknown until the assertion
verifies, so binding an auth challenge to a specific user up front is impossible and
is not required.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from webauthn.helpers import base64url_to_bytes, bytes_to_base64url

CHALLENGE_TTL_SECONDS = 300  # short-lived: a ceremony completes in seconds
_SESSION_PREFIX = "webauthn_challenge_"
# Holds the exact expiry value `bound_anonymous_session` set, so the login that follows restores the
# normal length only while that value is still the session's expiry (and touches no expiry anything
# else set).
_SHORTENED_MARK = "webauthn_anonymous_expiry"
# Django's own session key for a per-session expiry (`SessionBase.set_expiry`).
_DJANGO_EXPIRY_KEY = "_session_expiry"


def stash(session: Any, kind: str, challenge: bytes, *, bound: dict[str, Any] | None = None) -> None:
    """Store `challenge` for ceremony `kind` in the session with a TTL and optional
    binding metadata (e.g. the invitation public-id for an enrollment)."""
    session[_SESSION_PREFIX + kind] = {
        "challenge": bytes_to_base64url(challenge),
        "expires_at": time.time() + CHALLENGE_TTL_SECONDS,
        "bound": bound or {},
    }
    session.modified = True


def pop(session: Any, kind: str) -> tuple[bytes, dict[str, Any]] | None:
    """Atomically consume the stashed challenge for `kind`.

    Returns ``(challenge_bytes, bound)`` or ``None`` if absent or expired. Single-use
    by construction: the entry is removed on read, so a second pop returns ``None``.
    """
    data = session.pop(_SESSION_PREFIX + kind, None)
    session.modified = True
    if not data:
        return None
    if time.time() > float(data.get("expires_at", 0)):
        return None
    return base64url_to_bytes(data["challenge"]), dict(data.get("bound", {}))


def bound_anonymous_session(request: Any, kind: str) -> bool:
    """Give an anonymous session that holds only passkey challenges the challenge's own deadline.

    The passkey options endpoints (usernameless sign-in; enrollment once the invitation secret
    checks out) are where an anonymous browser makes TAP write a session row (CSRF is cookie-held).
    Left at ``SESSION_COOKIE_AGE`` that row outlives the 300-second challenge in it by two weeks,
    so a loop of anonymous POSTs leaves a row each time (req-tap-auth-passkey-webauthn-16). The
    session is given the stashed ``kind`` challenge's absolute ``expires_at`` as its expiry, a
    datetime rather than a relative 300 s, so a later save that does not re-stash cannot push the
    row past the challenge. The challenge stays server-side (req-tap-auth-passkey-webauthn-9).

    Only a session that is anonymous and holds nothing but challenges (plus an expiry this module
    set and still owns) is shortened: an authenticated session, or an anonymous one carrying another
    flow's state, keeps its length. The exact expiry value set is recorded under the marker key, so
    :func:`restore_session_length` can tell it from one another flow set later. Returns whether the
    session was shortened.
    """
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        return False
    session = request.session
    entry = session.get(_SESSION_PREFIX + kind)
    if not entry:
        return False
    owned = session.get(_SHORTENED_MARK)
    for key in session.keys():
        if key.startswith(_SESSION_PREFIX) or key == _SHORTENED_MARK:
            continue
        if key == _DJANGO_EXPIRY_KEY and owned is not None and session.get(key) == owned:
            continue
        return False
    session.set_expiry(datetime.fromtimestamp(float(entry["expires_at"]), tz=UTC))
    session[_SHORTENED_MARK] = session[_DJANGO_EXPIRY_KEY]
    return True


def restore_session_length(session: Any) -> bool:
    """Undo :func:`bound_anonymous_session` once the session is authenticated.

    ``auth.login`` cycles the session key but carries the session's data across, Django's
    ``_session_expiry`` included, so without this the signed-in session would expire with the
    challenge. Clears the expiry only while it still equals the exact value this module recorded;
    an expiry another flow set after it is left in place. Returns whether it cleared one
    (req-tap-auth-passkey-webauthn-16).
    """
    if session is None or _SHORTENED_MARK not in session:
        return False
    owned = session.pop(_SHORTENED_MARK)
    if session.get(_DJANGO_EXPIRY_KEY) != owned:
        return False
    session.set_expiry(None)
    return True
