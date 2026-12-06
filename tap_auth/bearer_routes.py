"""The registry of routes that accept OAuth bearer tokens (tap_auth; rulings f, m, i).

Governed by ``tap_auth/specs/spec-tap-auth-agent-oauth-v0.md`` (req-tap-auth-oauth-middleware, req-tap-auth-oauth-audience); the
spec wins over this code. Its working history is on unified-systems-com/tap#1766 (comment 7462234812).

``tap_api`` registers each route whose declared credential kinds include ``oauth_bearer`` when it mounts a
router, giving the route's exact path and a live on/off reader. ``tap_auth`` reads the registry for two
things:

- the generic RFC 9728 protected-resource metadata view, which serves only a currently serving path and
  answers 404 for anything else;
- the RFC 8707 ``resource=`` check at authorize time, so a token is issued only for a serving route.

``tap_auth`` owns the registry because ``tap_api`` already depends on ``tap_auth`` for its auth classes. A
lookup the other way would make a cycle. Matching is exact (ruling i): no prefixes, and no trailing-slash
normalisation.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

_lock = threading.Lock()
_routes: dict[str, Callable[[], bool]] = {}


def _check_path(path: str) -> None:
    if not isinstance(path, str) or not path.startswith("/") or "//" in path or "?" in path or "#" in path:
        raise ValueError(f"a bearer route path is an absolute URL path with no query or fragment: {path!r}")


def register_bearer_route(path: str, *, is_serving: Callable[[], bool]) -> None:
    """Register the route at ``path`` as accepting bearer tokens, with its live on/off reader.

    Raises ``ValueError`` for a malformed path or a path already registered.
    """
    _check_path(path)
    if not callable(is_serving):
        raise TypeError("is_serving must be a callable returning whether the route is on")
    with _lock:
        if path in _routes:
            raise ValueError(f"bearer route {path!r} is already registered")
        _routes[path] = is_serving


def serving_bearer_paths() -> frozenset[str]:
    """Every registered path whose route is on right now."""
    with _lock:
        items = list(_routes.items())
    return frozenset(path for path, serving in items if serving())


def is_serving_bearer_path(path: str) -> bool:
    """Whether ``path`` is, exactly, a registered route that is on right now."""
    with _lock:
        serving = _routes.get(path)
    return serving is not None and bool(serving())


def _reset_for_tests() -> dict[str, Callable[[], bool]]:
    """Empty the registry and return what it held, for a test to restore."""
    with _lock:
        saved = dict(_routes)
        _routes.clear()
    return saved


def _restore_for_tests(saved: dict[str, Callable[[], bool]]) -> None:
    with _lock:
        _routes.clear()
        _routes.update(saved)
