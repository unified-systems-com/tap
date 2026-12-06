"""The core authenticator library, by name (req-tap-cares-receiver-authenticators).

Small by intent. A receiver names a core authenticator in ``AUTHENTICATOR``, or supplies its own
``Authenticator`` subclass; either way core calls it the same way and records it the same way.

Shipped in this version:

- ``tap_auth.session``: ``tap_auth``'s. It reads TAP's normal login session and reports the
  logged-in user. The only authenticator through which a receiver consults cookies, and the one
  that gets the gate's login and CSRF checks (owner ruling 2026-12-04, Q45).

Not shipped yet, so a receiver naming it is refused at registration:

- ``tap_auth.oauth_bearer``: lands with the OAuth bearer validation (``spec-tap-auth-agent-oauth-v0.md``);
  its name is reserved here so the seam is visible. Add it to :data:`_CORE` when it exists.
"""

from __future__ import annotations

from typing import Any, Final

from django.utils.module_loading import import_string

from tap_cares.receivers.base import Authenticator

#: The session authenticator's name.
SESSION: Final = "tap_auth.session"

#: The OAuth bearer authenticator's name; not shipped yet (see the module docstring).
OAUTH_BEARER: Final = "tap_auth.oauth_bearer"

#: Core authenticators shipped in this version: name -> dotted path of the class. ``tap_auth`` does
#: not import ``tap_cares``, so its class is named here by path and called by the same contract.
_CORE: Final[dict[str, str]] = {
    SESSION: "tap_auth.receiver_session.SessionAuthenticator",
}


def core_authenticator_names() -> frozenset[str]:
    """The names of the core authenticators this version ships."""
    return frozenset(_CORE)


def authenticator_problem(declared: Any) -> str:
    """Why ``declared`` is not an authenticator core can call, or ``""``."""
    if isinstance(declared, str):
        if declared not in _CORE:
            return (
                f"AUTHENTICATOR {declared!r} is not a core authenticator this version ships "
                f"({sorted(_CORE)}); name one, or supply an Authenticator subclass"
            )
        return ""
    if isinstance(declared, type) and issubclass(declared, Authenticator):
        if getattr(declared, "__abstractmethods__", None):
            return f"AUTHENTICATOR {declared.__qualname__} is abstract; it implements authenticate(self, request, ctx)"
        return ""
    return f"AUTHENTICATOR is {declared!r}; it is a core authenticator's name or an Authenticator subclass"


def authenticator_name(declared: str | type[Authenticator]) -> str:
    """The name a record carries: a core name, or the dotted path of the receiver's own class."""
    if isinstance(declared, str):
        return declared
    return f"{declared.__module__}.{declared.__qualname__}"


def resolve_authenticator(declared: str | type[Authenticator]) -> type[Any]:
    """The class core instantiates for ``declared``."""
    if isinstance(declared, str):
        resolved: type[Any] = import_string(_CORE[declared])
        return resolved
    return declared


def is_session(declared: str | type[Authenticator]) -> bool:
    """Whether ``declared`` is the session authenticator: the one that consults cookies and gets CSRF."""
    return declared == SESSION
