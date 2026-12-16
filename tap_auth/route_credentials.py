"""Which credential kinds each API mount accepts (tap_auth; ruling k; contract #2).

Governed by ``tap_auth/specs/spec-tap-auth-agent-oauth-v0.md`` (req-tap-auth-oauth-middleware); the spec wins over this code.
Its working history is contract #2 on unified-systems-com/tap#1766 (comment 7462514241).

``tap_api`` mounts one router per app at ``/api/<app_label>/`` and, for every app whose operations accept
any kind besides ``session``, calls :func:`register_mount_credentials` once with the union of those kinds
and its live on/off reader. A session-only app registers nothing: the session path is the default and
needs no record. ``tap_auth``'s :class:`~tap_auth.middleware.CredentialMiddleware` and
:class:`~tap_auth.ninja_auth.Accepts` read this registry; ``tap_api`` only writes it.

A mount accepting ``oauth_bearer`` is also registered in :mod:`tap_auth.bearer_routes` here, so the RFC
9728 view and the authorization server's resource check see it. Every token's audience is the instance's
(:func:`tap_auth.agent_tokens.instance_audience`, AUD1); the mount names only the discovery document.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Final

from tap_auth import bearer_routes
from tap_auth.signed_request import SignedRequestScheme

#: Every credential kind, closed in code: each needs a resolver here.
CREDENTIAL_KINDS: Final[tuple[str, ...]] = ("session", "oauth_bearer", "signed_request", "idp_jwt")

_MOUNT = re.compile(r"/api/[A-Za-z_][A-Za-z0-9_]*/")


@dataclass(frozen=True)
class MountCredentials:
    """One mount's declared kinds, its live on/off reader, and its signed-request scheme if it has one."""

    mount: str
    kinds: frozenset[str]
    is_serving: Callable[[], bool]
    signed_request: SignedRequestScheme | None


_lock = threading.Lock()
_mounts: dict[str, MountCredentials] = {}


def register_mount_credentials(
    mount: str,
    *,
    kinds: Iterable[str],
    is_serving: Callable[[], bool],
    signed_request: SignedRequestScheme | None,
) -> None:
    """Record that ``mount`` accepts ``kinds``, switched by ``is_serving``.

    ``signed_request`` is the mount's scheme, required exactly when ``signed_request`` is among the kinds
    and ``None`` otherwise; it is a keyword with no default so the choice is always stated.

    Raises ``ValueError`` for a malformed mount, an unknown kind, a session-only set, a duplicate, or a
    scheme that does not match the kinds; ``TypeError`` for a non-callable reader.
    """
    if not isinstance(mount, str) or not _MOUNT.fullmatch(mount):
        raise ValueError(f"a credential mount is '/api/<app_label>/': {mount!r}")
    kind_set = frozenset(kinds)
    unknown = kind_set - set(CREDENTIAL_KINDS)
    if unknown:
        raise ValueError(f"unknown credential kinds for {mount!r}: {sorted(unknown)}")
    if not kind_set - {"session"}:
        raise ValueError(f"{mount!r} accepts only the session: a session-only mount registers nothing")
    if not callable(is_serving):
        raise TypeError("is_serving must be a callable returning whether the mount is on")
    if ("signed_request" in kind_set) != (signed_request is not None):
        raise ValueError(f"{mount!r}: a signed_request scheme is required exactly when signed_request is accepted")
    if signed_request is not None and not isinstance(signed_request, SignedRequestScheme):
        raise TypeError("signed_request must be a SignedRequestScheme")
    with _lock:
        if mount in _mounts:
            raise ValueError(f"credential mount {mount!r} is already registered")
        if signed_request is not None:
            # The signature covers only the body, so a key shared by two mounts would let a request signed
            # for one pass on the other, as the other's actor. A key belongs to one mount.
            for other in _mounts.values():
                if other.signed_request is not None and other.signed_request.key_secret == signed_request.key_secret:
                    raise ValueError(
                        f"{mount!r}: signing key {signed_request.key_secret!r} already belongs to {other.mount!r}"
                    )
        if "oauth_bearer" in kind_set:
            bearer_routes.register_bearer_route(mount, is_serving=is_serving)
        _mounts[mount] = MountCredentials(mount, kind_set, is_serving, signed_request)


def mount_for_path(path: str) -> MountCredentials | None:
    """The registered mount that ``path`` is under (the longest that prefixes it), or ``None``."""
    with _lock:
        candidates = [m for key, m in _mounts.items() if path.startswith(key)]
    return max(candidates, key=lambda m: len(m.mount), default=None)


def _reset_for_tests() -> tuple[dict[str, MountCredentials], object]:
    """Empty this registry and the bearer registry; return what they held, for a test to restore."""
    with _lock:
        saved = dict(_mounts)
        _mounts.clear()
    return saved, bearer_routes._reset_for_tests()


def _restore_for_tests(saved: tuple[dict[str, MountCredentials], object]) -> None:
    mounts, bearer = saved
    with _lock:
        _mounts.clear()
        _mounts.update(mounts)
    bearer_routes._restore_for_tests(bearer)  # type: ignore[arg-type]


@dataclass(frozen=True)
class ResolvedCredential:
    """``request.tap_credential``: set only after an explicit credential succeeds (contract #2 section 3)."""

    kind: str
    mount: str
    user: object
    client_id: str
    scopes: tuple[str, ...]
    # A token row's id or a key's secret reference, never material; out of repr all the same.
    credential_handle: str = field(repr=False)


_FORM: Final = "application/x-www-form-urlencoded"


def token_outside_header(request: object, mount: MountCredentials | None) -> bool:
    """Whether ``request`` carries ``access_token`` in its query, or in a form-encoded body (RFC 6750 §2.2-2.3).

    The query is always checked. A form-encoded body, the one body RFC 6750 defines a token field for, is
    checked for any method, but only where a bearer token could be meant or a cookie could stand in for one:
    under no registered mount, or under one that accepts ``oauth_bearer`` or ``session``. A signed-only
    mount never has its body parsed here, and a signed request on any mount is recognised by its header
    before any body is parsed, so its body is read first, and only, by its bounded verifier. Django
    bounds the parse by ``DATA_UPLOAD_MAX_MEMORY_SIZE`` and raises ``RequestDataTooBig`` above it.
    """
    if "access_token" in getattr(request, "GET", {}):
        return True
    # Only a mount that accepts neither bearer tokens nor the session skips the body: there no token could
    # be meant and no cookie could stand in for one, and its signed body is read first by its verifier.
    if mount is not None and not ({"oauth_bearer", "idp_jwt", "session"} & mount.kinds):
        return False
    meta = getattr(request, "META", {})
    content_type = str(meta.get("CONTENT_TYPE", "")).split(";", 1)[0].strip().lower()
    if content_type != _FORM:
        return False
    if getattr(request, "method", "") == "POST":
        return "access_token" in getattr(request, "POST", {})
    from django.http import QueryDict

    return "access_token" in QueryDict(getattr(request, "body", b""))


def header_kind(request: object, mount: MountCredentials | None) -> str | None:
    """The explicit credential kind ``request``'s headers and query present; never reads the body."""
    meta = getattr(request, "META", {})
    if "HTTP_AUTHORIZATION" in meta:
        from tap_auth.idp_jwt import issuer_for

        # A Bearer JWT that names a configured upstream issuer is that kind's; the unverified read of `iss`
        # only chooses the resolver, which then verifies it in full or refuses it (req-tap-auth-idp-jwt-2).
        return "idp_jwt" if issuer_for(meta["HTTP_AUTHORIZATION"]) is not None else "oauth_bearer"
    if "access_token" in getattr(request, "GET", {}):
        return "oauth_bearer"
    if mount is not None and mount.signed_request is not None and mount.signed_request.meta_key in meta:
        return "signed_request"
    return None


def explicit_kind(request: object, mount: MountCredentials | None) -> str | None:
    """The explicit credential kind ``request`` presents, or ``None`` for the session path.

    An ``Authorization`` header carrying a Bearer JWT whose unverified ``iss`` is an ``auth.idp_jwt`` issuer is an
    ``idp_jwt`` attempt. Any other ``Authorization`` header, even an empty one, or an ``access_token`` query
    parameter, is an ``oauth_bearer`` attempt: a header this module does not understand is still an explicit credential
    and is never ignored in favour of the session cookie (contract 1). The mount's signed-request header
    is ``signed_request``; it is checked before any body is parsed. Last, a form-encoded body token
    (:func:`token_outside_header`) is an ``oauth_bearer`` attempt.
    """
    kind = header_kind(request, mount)
    if kind is not None:
        return kind
    if token_outside_header(request, mount):
        return "oauth_bearer"
    return None


def any_explicit_credential(request: object, mount: MountCredentials | None) -> bool:
    """Whether ``request`` carries an explicit credential for any registered scheme (the AM2 check).

    ``mount`` is the request's own mount, or ``None``: it decides, as in :func:`explicit_kind`, whether a
    form-encoded body may be parsed for a token, so a signed-only mount's body is never parsed here.
    """
    if explicit_kind(request, mount) is not None:
        return True
    meta = getattr(request, "META", {})
    with _lock:
        schemes = [m.signed_request for m in _mounts.values() if m.signed_request is not None]
    return any(s.meta_key in meta for s in schemes)
