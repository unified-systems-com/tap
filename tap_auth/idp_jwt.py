"""The ``idp_jwt`` resolver: verify a JWT an upstream identity provider signed, per request (tap_auth).

Governed by ``tap_auth/specs/spec-tap-auth-agent-oauth-v0.md`` (req-tap-auth-idp-jwt); the spec wins over this
code. First case: Teleport MCP access forwards ``Authorization: Bearer {{internal.id_token}}``, an RS256 JWT
its cluster signed, to the app behind it (unified-systems-com/tap#1990).

What makes such a token trusted is its signature verifying against the JWKS of an issuer the boot record
names, and nothing else: not a header's presence, not the network path. The record names each trusted issuer
in ``auth.idp_jwt`` with its JWKS URL, the audience its tokens must carry, the claim naming the user, the fixed
scopes such a call gets, and its clock leeway and JWKS cache lifetime. Nothing is defaulted (Q85c).

Routing: a Bearer value shaped like a JWT whose UNVERIFIED ``iss`` exactly equals a configured issuer is this
kind's; anything else stays ``oauth_bearer``. The peek only chooses the resolver. A token routed here is then
verified in full or refused as ``idp_jwt``; it is never retried as another kind.

The user is the TAP user an ``ExternalIdentity`` row links to ``(issuer id, user claim value)``. Rows are made
by ``manage.py link_external_identity``; there is no automatic creation and no match by email (Q165).

Like ``tap_auth.agent_tokens`` it never raises for anything a request can send and logs neither the header nor
the token. A JWKS that cannot be fetched is a refusal (``jwks_unavailable``), not a fault.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from django.conf import settings

if TYPE_CHECKING:
    from django.contrib.auth.base_user import AbstractBaseUser

#: The ``credential_kind`` of every verdict this module returns.
CREDENTIAL_KIND: Final = "idp_jwt"

#: The ``provider_type`` an ``ExternalIdentity`` row linked to an ``idp_jwt`` issuer carries.
PROVIDER_TYPE: Final = "idp_jwt"

#: The one signature algorithm accepted. Pinned: the header's ``alg`` never chooses (alg=none, HS256 with the
#: public key as secret, and every other algorithm are refused before any key is used).
ALGORITHM: Final = "RS256"

#: Every reason a failure verdict can carry; the audit validates against it.
IDP_JWT_REASONS: Final[tuple[str, ...]] = (
    "malformed",
    "bad_algorithm",
    "unknown_key",
    "bad_signature",
    "expired",
    "not_yet_valid",
    "wrong_audience",
    "jwks_unavailable",
    "unknown_principal",
    "not_delegated",
)

#: The challenge on every refusal: this kind has no metadata to point at.
CHALLENGE: Final = 'Bearer error="invalid_token"'

#: The JWKS fetch timeout, in seconds. Not a new number: the one ``openid_connect`` already uses for its
#: discovery fetch (tap_auth/providers/openid_connect.py).
JWKS_FETCH_TIMEOUT_SECONDS: Final = 10

#: The fields every ``auth.idp_jwt`` issuer states (the boot schema requires them all).
ISSUER_KEYS: Final[tuple[str, ...]] = (
    "id",
    "description",
    "issuer",
    "jwks_url",
    "audience",
    "user_claim",
    "scopes",
    "leeway_seconds",
    "jwks_cache_seconds",
)

_BEARER = re.compile(r"^[Bb][Ee][Aa][Rr][Ee][Rr] +([A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]*)$")


@dataclass(frozen=True)
class IdpJwtIssuer:
    """One trusted issuer, as the boot record declares it."""

    id: str
    issuer: str
    jwks_url: str
    audience: str
    user_claim: str
    scopes: tuple[str, ...]
    leeway_seconds: int
    jwks_cache_seconds: int


@dataclass(frozen=True)
class IdpJwtVerdict:
    """One resolution of an ``idp_jwt`` credential."""

    ok: bool
    user: AbstractBaseUser | None
    client_id: str
    scopes: tuple[str, ...]
    # The issuer id and a digest of the subject, never the token or the subject; out of repr all the same.
    credential_handle: str = field(repr=False)
    reason: str


def issuers() -> tuple[IdpJwtIssuer, ...]:
    """The issuers this install trusts (``settings.TAP_IDP_JWT_ISSUERS``, validated at boot); empty when none."""
    raw = getattr(settings, "TAP_IDP_JWT_ISSUERS", None) or ()
    return tuple(
        IdpJwtIssuer(
            id=entry["id"],
            issuer=entry["issuer"],
            jwks_url=entry["jwks_url"],
            audience=entry["audience"],
            user_claim=entry["user_claim"],
            scopes=tuple(entry["scopes"]),
            leeway_seconds=entry["leeway_seconds"],
            jwks_cache_seconds=entry["jwks_cache_seconds"],
        )
        for entry in raw
    )


def _b64url_json(segment: str) -> Any:
    padded = segment + "=" * (-len(segment) % 4)
    return json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))


def _token(authorization: str | None) -> str | None:
    """The compact JWT in ``authorization``, or ``None`` when it is not a Bearer value shaped like one."""
    if not authorization:
        return None
    match = _BEARER.fullmatch(authorization)
    return match.group(1) if match else None


def issuer_for(authorization: str | None) -> IdpJwtIssuer | None:
    """The configured issuer whose ``iss`` the token NAMES, read without verifying; ``None`` otherwise.

    This chooses the resolver only. A ``None`` means the credential is not this kind's (it goes to
    ``oauth_bearer``); a match means it is verified in full here or refused.
    """
    configured = issuers()
    if not configured:
        return None
    token = _token(authorization)
    if token is None:
        return None
    try:
        payload = _b64url_json(token.split(".")[1])
    except ValueError, binascii.Error, UnicodeDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    iss = payload.get("iss")
    return next((entry for entry in configured if isinstance(iss, str) and iss == entry.issuer), None)


# -- JWKS ----------------------------------------------------------------------------------------------------


class JwksUnavailable(Exception):
    """The issuer's JWKS could not be fetched or read."""


@dataclass
class _KeySet:
    keys: dict[str, Any]
    fetched_at: float


_jwks_lock = threading.Lock()
_jwks: dict[str, _KeySet] = {}


def _fetch_jwks(url: str) -> dict[str, Any]:
    """Fetch and parse ``url``: RSA signing keys by ``kid``. Only that URL: a redirect is refused, not followed."""
    import requests
    from jwt.algorithms import RSAAlgorithm

    try:
        response = requests.get(url, timeout=JWKS_FETCH_TIMEOUT_SECONDS, allow_redirects=False)
    except requests.RequestException as exc:
        raise JwksUnavailable(type(exc).__name__) from None
    if response.status_code != 200:
        raise JwksUnavailable(f"HTTP {response.status_code}")
    try:
        document = response.json()
    except ValueError:
        raise JwksUnavailable("not JSON") from None
    entries = document.get("keys") if isinstance(document, dict) else None
    if not isinstance(entries, list):
        raise JwksUnavailable("no keys array")
    keys: dict[str, Any] = {}
    for jwk in entries:
        if not isinstance(jwk, dict) or jwk.get("kty") != "RSA" or not isinstance(jwk.get("kid"), str):
            continue
        if jwk.get("use", "sig") != "sig" or jwk.get("alg", ALGORITHM) != ALGORITHM:
            continue
        try:
            keys[jwk["kid"]] = RSAAlgorithm.from_jwk(jwk)
        except Exception:  # noqa: BLE001 - one unusable key is skipped, not fatal to the set.
            continue
    return keys


def _signing_key(issuer: IdpJwtIssuer, kid: str) -> Any | None:
    """The key ``kid`` from ``issuer``'s JWKS: cached for ``jwks_cache_seconds``, refetched once on an unknown kid.

    Serialized per process, so concurrent requests with an unknown kid cause one fetch, not one each.
    """
    with _jwks_lock:
        cached = _jwks.get(issuer.id)
        fresh = cached is not None and time.monotonic() - cached.fetched_at < issuer.jwks_cache_seconds
        if fresh and cached is not None and kid in cached.keys:
            return cached.keys[kid]
        keys = _fetch_jwks(issuer.jwks_url)
        _jwks[issuer.id] = _KeySet(keys, time.monotonic())
        return keys.get(kid)


def _reset_jwks_for_tests() -> None:
    with _jwks_lock:
        _jwks.clear()


# -- verification --------------------------------------------------------------------------------------------


def _handle(issuer: IdpJwtIssuer, subject: str = "") -> str:
    if not subject:
        return issuer.id
    return f"{issuer.id}:{hashlib.sha256(subject.encode()).hexdigest()[:16]}"


def _fail(issuer: IdpJwtIssuer, reason: str, subject: str = "") -> IdpJwtVerdict:
    if reason not in IDP_JWT_REASONS:  # a programming error, not a request outcome
        raise ValueError(f"unknown idp_jwt reason {reason!r}")
    return IdpJwtVerdict(
        ok=False, user=None, client_id=issuer.id, scopes=(), credential_handle=_handle(issuer, subject), reason=reason
    )


def verify(authorization: str | None, issuer: IdpJwtIssuer) -> IdpJwtVerdict:
    """Verify ``authorization`` as a token from ``issuer`` and resolve its user, or say why not."""
    import jwt

    token = _token(authorization)
    if token is None:
        return _fail(issuer, "malformed")
    try:
        header = jwt.get_unverified_header(token)
    except jwt.InvalidTokenError:
        return _fail(issuer, "malformed")
    if header.get("alg") != ALGORITHM:
        return _fail(issuer, "bad_algorithm")
    kid = header.get("kid")
    if not isinstance(kid, str) or not kid:
        return _fail(issuer, "unknown_key")
    try:
        key = _signing_key(issuer, kid)
    except JwksUnavailable:
        return _fail(issuer, "jwks_unavailable")
    if key is None:
        return _fail(issuer, "unknown_key")
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=[ALGORITHM],
            audience=issuer.audience,
            issuer=issuer.issuer,
            leeway=issuer.leeway_seconds,
            options={"require": ["exp", "iss", "aud"]},
        )
    except jwt.ExpiredSignatureError:
        return _fail(issuer, "expired")
    except jwt.ImmatureSignatureError:
        return _fail(issuer, "not_yet_valid")
    except jwt.InvalidAudienceError:
        return _fail(issuer, "wrong_audience")
    except jwt.InvalidSignatureError:
        return _fail(issuer, "bad_signature")
    except jwt.InvalidTokenError:
        return _fail(issuer, "malformed")
    return _principal(issuer, claims)


def _principal(issuer: IdpJwtIssuer, claims: Mapping[str, Any]) -> IdpJwtVerdict:
    from tap_auth.agent_tokens import holds_delegation
    from tap_auth.models import ExternalIdentity, ExternalIdentityStatus

    subject = claims.get(issuer.user_claim)
    if not isinstance(subject, str) or not subject:
        return _fail(issuer, "malformed")
    link = (
        ExternalIdentity.objects.filter(
            provider_id=issuer.id,
            provider_type=PROVIDER_TYPE,
            subject=subject,
            status=ExternalIdentityStatus.ACTIVE,
        )
        .select_related("user")
        .first()
    )
    user = link.user if link is not None else None
    if user is None or not user.is_active:
        return _fail(issuer, "unknown_principal", subject)
    if not holds_delegation(user):
        # The same gate an OAuth token meets: a call made for a human by an agent needs ai.delegate
        # (req-tap-auth-oauth-delegated-actor-3). The policy also enforces it on every check (the ceiling).
        return _fail(issuer, "not_delegated", subject)
    return IdpJwtVerdict(
        ok=True,
        user=user,
        client_id=issuer.id,
        scopes=issuer.scopes,
        credential_handle=_handle(issuer, subject),
        reason="",
    )
