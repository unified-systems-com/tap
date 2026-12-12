"""Signed requests: an HMAC-SHA256 of the raw body, keyed from an install secret (tap_auth; ruling k).

The ``signed_request`` credential kind (contract #2, tap#1766 comment 7462514241, and its signed-request
amendment). A mount that accepts it declares one :class:`SignedRequestScheme` when it registers with
:func:`tap_auth.route_credentials.register_mount_credentials`. Every field is declared by the owner; none
has a default (explicit over silent defaults), so nothing here decides a header, a body size or an actor
on a route's behalf.

The wire format is the sample receiver's (req-tap-cares-receiver-sample), generalised:

- the header named by the scheme carries ``<prefix><64 lowercase hex digits>``;
- the digest is HMAC-SHA256 over the raw request body, keyed by the UTF-8 bytes of the key field of the
  secret envelope the scheme names, and compared in constant time (``hmac.compare_digest``);
- the body is refused before it is read when its declared length exceeds the scheme's cap, and the
  read itself never takes more than the cap plus one byte, so a chunked body or an understated
  ``Content-Length`` cannot exceed it (hard-things' SR condition).

A verified request runs as the scheme's built-in program actor: the signature proves possession of the
shared key, not a person.

Replay protection (a timestamp or nonce window) is not built: it is a limit George has not ruled on.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final

from django.conf import settings

if TYPE_CHECKING:
    from django.contrib.auth.base_user import AbstractBaseUser
    from django.http import HttpRequest

#: The ``credential_kind`` of every verdict this module returns.
CREDENTIAL_KIND: Final = "signed_request"

#: Every reason a failure verdict can carry. ``key_unavailable`` and ``actor_unavailable`` are the
#: install's fault and answer a sanitized 500; ``body_too_large`` answers 413; the rest answer 401.
SIGNED_REQUEST_REASONS: Final[tuple[str, ...]] = (
    "missing",
    "malformed",
    "bad_signature",
    "body_too_large",
    "key_unavailable",
    "actor_unavailable",
)

_STATUS: Final[dict[str, int]] = {
    "missing": 401,
    "malformed": 401,
    "bad_signature": 401,
    "body_too_large": 413,
    "key_unavailable": 500,
    "actor_unavailable": 500,
}

_HEX64 = re.compile(r"[0-9a-f]{64}")
_HEADER_NAME = re.compile(r"[A-Za-z0-9-]+")
_SECRET_REF = re.compile(r"[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+")


@dataclass(frozen=True)
class SignedRequestScheme:
    """How one mount's signed requests are carried, keyed, bounded and attributed. Every field is required.

    Attributes:
        header: The request header carrying the signature, e.g. ``X-Sample-Signature``.
        prefix: What precedes the hex digest in that header, e.g. ``sha256=``. May be empty.
        challenge: The ``WWW-Authenticate`` value a refused or absent signature is answered with.
        key_secret: The install secret holding the key, as ``scope:key`` (resolved through
            :mod:`tap.runtime_secrets`, so an externally sourced envelope works the same way).
        key_kind: The envelope kind the key secret must declare; any other kind is refused as unavailable.
        key_field: The field of that envelope's ``data`` holding the key.
        max_body_bytes: The largest body accepted, checked against ``Content-Length`` before reading.
        actor: The built-in program actor key a verified request runs as (``tap_auth.actors``).
    """

    header: str
    prefix: str
    challenge: str
    # The secret's reference (scope:key), never the key; out of repr all the same.
    key_secret: str = field(repr=False)
    key_kind: str
    key_field: str
    max_body_bytes: int
    actor: str

    def __post_init__(self) -> None:
        if not isinstance(self.header, str) or not _HEADER_NAME.fullmatch(self.header):
            raise ValueError(f"signed-request header must be a header name: {self.header!r}")
        if self.header.lower() in {"authorization", "cookie"}:
            raise ValueError(f"signed-request header cannot be {self.header!r}")
        if not isinstance(self.prefix, str):
            raise TypeError("signed-request prefix must be a string")
        if not isinstance(self.challenge, str) or not self.challenge.strip():
            raise ValueError("signed-request challenge must be a non-empty WWW-Authenticate value")
        if not isinstance(self.key_secret, str) or not _SECRET_REF.fullmatch(self.key_secret):
            raise ValueError(f"signed-request key_secret must be 'scope:key': {self.key_secret!r}")
        if not isinstance(self.key_kind, str) or not self.key_kind:
            raise ValueError("signed-request key_kind must be stated")
        if not isinstance(self.key_field, str) or not self.key_field:
            raise ValueError("signed-request key_field must be stated")
        if isinstance(self.max_body_bytes, bool) or not isinstance(self.max_body_bytes, int) or self.max_body_bytes < 1:
            raise ValueError(f"signed-request max_body_bytes must be a positive int: {self.max_body_bytes!r}")
        if not isinstance(self.actor, str) or not self.actor:
            raise ValueError("signed-request actor must name a built-in program actor")

    @property
    def meta_key(self) -> str:
        """The ``request.META`` key of :attr:`header`."""
        return "HTTP_" + self.header.upper().replace("-", "_")


@dataclass(frozen=True)
class SignedVerdict:
    """One resolution of a signed request."""

    ok: bool
    user: AbstractBaseUser | None
    credential_handle: str = field(repr=False)
    reason: str
    status: int

    @property
    def credential_kind(self) -> str:
        return CREDENTIAL_KIND


def _fail(reason: str, handle: str) -> SignedVerdict:
    if reason not in SIGNED_REQUEST_REASONS:  # a programming error, not a request outcome
        raise ValueError(f"unknown signed-request reason {reason!r}")
    return SignedVerdict(ok=False, user=None, credential_handle=handle, reason=reason, status=_STATUS[reason])


def is_present(request: HttpRequest, scheme: SignedRequestScheme) -> bool:
    """Whether ``request`` carries the scheme's signature header at all."""
    return scheme.meta_key in request.META


def sign(key: str, body: bytes, *, prefix: str) -> str:
    """The header value a sender computes for ``body`` under ``key``."""
    return prefix + hmac.new(key.encode("utf-8"), body, hashlib.sha256).hexdigest()


def _load_key(scheme: SignedRequestScheme) -> str | None:
    from tap.runtime_secrets import RuntimeSecretError, resolve_secret_envelope

    root = getattr(settings, "TAP_SECRETS_ROOT", "")
    if not root:
        return None
    scope, key = scheme.key_secret.split(":", 1)
    try:
        envelope = resolve_secret_envelope(Path(root), scope, key)
    except RuntimeSecretError:
        return None
    if envelope.kind != scheme.key_kind:
        return None
    value = envelope.data.get(scheme.key_field)
    # An empty key is one anyone can sign with: refused as unavailable, never used.
    return value if isinstance(value, str) and value else None


def _declared_length(request: HttpRequest) -> int | None:
    raw = request.META.get("CONTENT_LENGTH") or ""
    if not raw:
        return 0
    try:
        length = int(raw)
    except ValueError:
        return None
    return length if length >= 0 else None


def _read_bounded(request: HttpRequest, cap: int) -> bytes | None:
    """Read the body, never more than ``cap + 1`` bytes, whatever ``Content-Length`` says.

    A chunked body (no ``Content-Length``) or an understated header cannot make this read more than the
    cap. Over the cap is ``None``. The bytes read become ``request.body`` for the view, as Django's own
    reader leaves them.
    """
    if hasattr(request, "_body"):
        data = bytes(request.body)
        return data if len(data) <= cap else None
    data = request.read(cap + 1)
    if len(data) > cap:
        return None
    request._body = data
    request._stream = io.BytesIO(data)
    return data


def verify(request: HttpRequest, scheme: SignedRequestScheme) -> SignedVerdict:
    """Verify ``request``'s signature under ``scheme``. Never raises for anything a request can send.

    The credential handle is the key's secret reference: it names the key, never its material.
    """
    from tap_auth.actors import get_builtin_actor
    from tap_auth.errors import MissingActor

    handle = scheme.key_secret
    given = request.META.get(scheme.meta_key)
    if given is None:
        return _fail("missing", handle)
    if not given.startswith(scheme.prefix) or not _HEX64.fullmatch(given[len(scheme.prefix) :]):
        return _fail("malformed", handle)
    length = _declared_length(request)
    if length is None:
        return _fail("malformed", handle)
    if length > scheme.max_body_bytes:
        return _fail("body_too_large", handle)
    key = _load_key(scheme)
    if key is None:
        return _fail("key_unavailable", handle)
    body = _read_bounded(request, scheme.max_body_bytes)
    if body is None:
        return _fail("body_too_large", handle)
    if not hmac.compare_digest(sign(key, body, prefix=scheme.prefix).encode(), given.encode()):
        return _fail("bad_signature", handle)
    try:
        actor = get_builtin_actor(scheme.actor)
    except MissingActor:
        return _fail("actor_unavailable", handle)
    return SignedVerdict(ok=True, user=actor, credential_handle=handle, reason="", status=200)
