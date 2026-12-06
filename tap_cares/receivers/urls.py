"""The receiver route: one URL entry before the ``tap_web`` catch-all (req-tap-cares-receiver-node).

Its resolver reads the request's serving snapshot (``serving.CURRENT_SNAPSHOT``, taken by the gate at
step 1), never the registry's live state. A path that belongs to a serving receiver resolves to that
receiver's view, ``csrf_exempt`` unless the receiver's authenticator is ``tap_auth.session``; any
other path does not match, and resolution continues exactly as if no receiver were registered.

The gate answers a serving receiver's request itself, so the view is never reached through the
middleware stack; it exists so routing says the same thing the gate does, and it refuses if it is
ever called.
"""

from __future__ import annotations

import re
from typing import Any

from django.http import HttpRequest, HttpResponse
from django.urls import ResolverMatch
from django.urls.resolvers import URLPattern
from django.views.decorators.csrf import csrf_exempt


def _receiver_view(request: HttpRequest, receiver_key: str) -> HttpResponse:
    """Reached only if something bypassed the gate; a receiver is served only through it."""
    raise RuntimeError(f"receiver {receiver_key} is served only through the receiver gate")


# CSRF is not skipped, it is moved: Django's CsrfViewMiddleware cannot run for a request the gate
# answers itself, so the gate runs the CSRF check for a `tap_auth.session` receiver at its step 3a
# (req-tap-cares-receiver-gate-12), and every other authenticator is denied the Cookie header
# outright, so a cross-site cookie can never authenticate it. This route is only reached if the gate
# was bypassed, and it refuses.
_EXEMPT_VIEW = csrf_exempt(_receiver_view)  # NOSONAR python:S4502 — CSRF enforced by the gate, step 3a


class _ServingReceiverPattern:
    """A route pattern that matches only a path the current request's snapshot says is serving."""

    name = "tap_cares_receiver"
    converters: dict[str, Any] = {}
    # Read when Django builds its reverse table; it matches nothing, so the route cannot be reversed
    # into a path. Matching is `match`, against the request's snapshot.
    regex = re.compile(r"(?!)")

    def match(self, path: str) -> tuple[str, tuple[()], dict[str, str]] | None:
        from tap_cares.receivers.registry import receiver_registry
        from tap_cares.receivers.serving import CURRENT_SNAPSHOT

        snapshot = CURRENT_SNAPSHOT.get()
        if snapshot is None or not snapshot.serving:
            return None
        registration = receiver_registry.get_optional(snapshot.receiver_key)
        if registration is None or registration.path is None:
            return None
        own = registration.path.lstrip("/")
        if path == own or path.startswith(own + "/"):
            return "", (), {"receiver_key": snapshot.receiver_key}
        return None

    def check(self) -> list[Any]:
        return []

    def describe(self) -> str:
        return "'<serving receiver>'"

    def __str__(self) -> str:
        return "<serving receiver>"


class ServingReceiverRoute(URLPattern):
    """``URLPattern`` whose view is chosen per receiver: CSRF-exempt unless it authenticates by session."""

    def __init__(self) -> None:
        super().__init__(_ServingReceiverPattern(), _EXEMPT_VIEW, name="tap_cares_receiver")  # type: ignore[arg-type]

    def resolve(self, path: str) -> ResolverMatch | None:
        from tap_cares.receivers.authenticators import is_session
        from tap_cares.receivers.registry import receiver_registry

        match = self.pattern.match(path)
        if not match:
            return None
        _new_path, args, kwargs = match
        registration = receiver_registry.get(str(kwargs["receiver_key"]))
        view = _receiver_view if is_session(registration.cls.AUTHENTICATOR) else _EXEMPT_VIEW
        return ResolverMatch(
            view,
            args,
            kwargs,
            _ServingReceiverPattern.name,
            route=str(self.pattern),
            captured_kwargs=kwargs,
            extra_kwargs={},
        )


def receiver_route() -> ServingReceiverRoute:
    """The one URL entry ``tap/urls.py`` inserts before the catch-all."""
    return ServingReceiverRoute()
