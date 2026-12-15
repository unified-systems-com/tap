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
from typing import Any

from webauthn.helpers import base64url_to_bytes, bytes_to_base64url

CHALLENGE_TTL_SECONDS = 300  # short-lived: a ceremony completes in seconds
_SESSION_PREFIX = "webauthn_challenge_"
# Set beside the challenge when `bound_anonymous_session` shortened the session, so the login that
# follows knows the short expiry is this module's and restores the normal length (and touches no
# expiry anything else set).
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


def bound_anonymous_session(request: Any) -> bool:
    """Give an anonymous session that holds only passkey challenges the challenge's own lifetime.

    The usernameless login options endpoint is the one place an anonymous browser makes TAP write
    a session row (CSRF is cookie-held). Left at ``SESSION_COOKIE_AGE`` that row outlives the
    300-second challenge in it by two weeks, so a loop of anonymous POSTs leaves a row each time
    (req-tap-auth-passkey-webauthn-16). Shortening the session to ``CHALLENGE_TTL_SECONDS`` makes
    the row expire when the challenge does; the challenge stays server-side
    (req-tap-auth-passkey-webauthn-9).

    Only a session that is anonymous and holds nothing but challenges (and this module's own
    expiry) is shortened: an authenticated session, or an anonymous one carrying another flow's
    state, keeps its length. Returns whether the session was shortened.
    """
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        return False
    session = request.session
    ours = _SHORTENED_MARK in session
    for key in session.keys():
        if key.startswith(_SESSION_PREFIX) or key == _SHORTENED_MARK:
            continue
        if key == _DJANGO_EXPIRY_KEY and ours:
            continue
        return False
    session.set_expiry(CHALLENGE_TTL_SECONDS)
    session[_SHORTENED_MARK] = True
    return True


def restore_session_length(session: Any) -> bool:
    """Undo :func:`bound_anonymous_session` once the session is authenticated.

    ``auth.login`` cycles the session key but carries the session's data across, Django's
    ``_session_expiry`` included, so without this the signed-in session would expire with the
    challenge. Clears only an expiry this module set; returns whether it did
    (req-tap-auth-passkey-webauthn-16).
    """
    if session is None or not session.pop(_SHORTENED_MARK, False):
        return False
    session.set_expiry(None)
    return True
