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

The user is the TAP user an ``ExternalIdentity`` row links to ``(issuer id, user claim value)``, made by
``manage.py link_external_identity``; failing a link, and only where the issuer states ``email_match``, the one
existing active user whose email the token asserts and marks verified, inside the stated allow-lists (owner
ruling Q166b). A link wins; nothing is ever created.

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
    "email_match",
)

#: The fields every non-null ``email_match`` states. Besides these it states exactly one of
#: ``email_verified_claim`` and ``issuer_vouches_for_email`` (the boot schema enforces it; owner ruling Q178a).
EMAIL_MATCH_KEYS: Final[tuple[str, ...]] = ("email_claim", "allowed_domains", "allowed_emails")


@dataclass(frozen=True)
class EmailMatch:
    """How an issuer's token may name an existing TAP user by email (owner ruling Q166b).

    The claim names are stated, never guessed. How the email counts as verified is stated too, one way or the
    other (owner ruling Q178a, never inferred from absence, Q85c): either ``email_verified_claim`` names the
    claim the issuer sets true, and a token without it true gets no email match; or the record states
    ``issuer_vouches_for_email: true``, that this issuer only ever puts an email it has itself verified in
    ``email_claim``, and no flag is read. The email's domain must be in ``allowed_domains`` and, when
    ``allowed_emails`` is non-empty, the email must be on it: the social adapter's own gate
    (``openid_connect.evaluate_access``).
    """

    email_claim: str
    email_verified_claim: str | None
    issuer_vouches_for_email: bool
    allowed_domains: frozenset[str]
    allowed_emails: frozenset[str]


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
    email_match: EmailMatch | None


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


def link_provider_id(issuer: IdpJwtIssuer) -> str:
    """The ``ExternalIdentity.provider_id`` this issuer's links live under:
    ``<id>@<12 hex of SHA-256(issuer URL, newline, user claim name)>``.

    Bound to the issuer URL (PR #1991 review, round 1) and to the claim the subject is read from (round 3)
    as well as the id: if a record points an existing id at a different issuer, or reads the subject from a
    different claim, links made under the old meaning do not carry over; they must be made again. The id is
    at most 50 characters (the schema), so this fits the column's 64.
    """
    namespace = f"{issuer.issuer}\n{issuer.user_claim}".encode()
    return f"{issuer.id}@{hashlib.sha256(namespace).hexdigest()[:12]}"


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
            email_match=_email_match(entry["email_match"]),
        )
        for entry in raw
    )


def _email_match(raw: Mapping[str, Any] | None) -> EmailMatch | None:
    if raw is None:
        return None
    return EmailMatch(
        email_claim=raw["email_claim"],
        email_verified_claim=raw.get("email_verified_claim"),
        issuer_vouches_for_email=raw.get("issuer_vouches_for_email") is True,
        allowed_domains=frozenset(str(d).strip().lower() for d in raw["allowed_domains"]),
        allowed_emails=frozenset(str(e).strip().lower() for e in raw["allowed_emails"]),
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
    except ValueError, binascii.Error, UnicodeDecodeError, RecursionError:
        # RecursionError: a deeply nested payload. Not this kind's, so it goes on to oauth_bearer, which
        # refuses it like any value it never issued; the peek itself never raises.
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
    # When an unknown kid last forced a refetch inside a fresh window; at most one per window (Q167c).
    unknown_refetch_at: float | None = None


# Two locks, so the network is never waited on while holding the shared one (PR #1991 review, round 1):
# `_jwks_lock` guards only the dict, held for a lookup or a store; each issuer's own fetch lock serializes
# that issuer's refreshes, so one issuer's slow or failing JWKS never delays another issuer's warm keys.
_jwks_lock = threading.Lock()
_jwks: dict[str, _KeySet] = {}
_fetch_locks: dict[str, threading.Lock] = {}


def _cached(issuer: IdpJwtIssuer) -> _KeySet | None:
    with _jwks_lock:
        return _jwks.get(link_provider_id(issuer))


def _store(issuer: IdpJwtIssuer, key_set: _KeySet) -> None:
    with _jwks_lock:
        _jwks[link_provider_id(issuer)] = key_set


def _fetch_lock(issuer: IdpJwtIssuer) -> threading.Lock:
    with _jwks_lock:
        return _fetch_locks.setdefault(link_provider_id(issuer), threading.Lock())


def _fetch_jwks(url: str) -> dict[str, Any]:
    """Fetch and parse ``url``: RSA signing keys by ``kid``. Only that URL: a redirect is refused, not followed."""
    import requests

    try:
        response = requests.get(url, timeout=JWKS_FETCH_TIMEOUT_SECONDS, allow_redirects=False)
    except requests.RequestException as exc:
        raise JwksUnavailable(type(exc).__name__) from None
    if response.status_code != 200:
        raise JwksUnavailable(f"HTTP {response.status_code}")
    try:
        document = response.json()
    except ValueError, RecursionError:
        # RecursionError: a key set nested too deeply to decode is unusable, like any other bad JSON
        # (review-mop-up tap#1998, finding a).
        raise JwksUnavailable("not JSON") from None
    entries = document.get("keys") if isinstance(document, dict) else None
    if not isinstance(entries, list):
        raise JwksUnavailable("no keys array")
    keys: dict[str, Any] = {}
    for jwk in entries:
        key = _rsa_signing_key(jwk)
        if key is not None:
            keys[jwk["kid"]] = key
    return keys


def _rsa_signing_key(jwk: object) -> Any | None:
    """The public key of one JWKS entry if it is an RSA signing key with a ``kid`` for RS256, else ``None``.

    An entry that is not one, or that does not parse as a key, is left out of the set rather than failing it:
    an issuer may publish keys of other kinds beside its signing key.
    """
    from jwt.algorithms import RSAAlgorithm
    from jwt.exceptions import InvalidKeyError

    if not isinstance(jwk, dict) or jwk.get("kty") != "RSA" or not isinstance(jwk.get("kid"), str):
        return None
    if jwk.get("use", "sig") != "sig" or jwk.get("alg", ALGORITHM) != ALGORITHM:
        return None
    # RFC 7517 §4.3: when the issuer publishes key_ops, it is a restriction; a key not listed for "verify"
    # never verifies a token here (PR #1991 review, round 3). Absent key_ops leaves the key usable.
    # A key_ops that is present but null is a published value, not an omission (tap#1998, finding c).
    if "key_ops" in jwk and (not isinstance(jwk["key_ops"], list) or "verify" not in jwk["key_ops"]):
        return None
    try:
        return RSAAlgorithm.from_jwk(jwk)
    except InvalidKeyError, ValueError, TypeError, KeyError:
        return None


def _signing_key(issuer: IdpJwtIssuer, kid: str) -> Any | None:
    """The key ``kid`` from ``issuer``'s JWKS, cached for ``jwks_cache_seconds``.

    A warm hit takes only the dict lock. A miss takes the issuer's fetch lock, then looks again, because
    another request may have refreshed the set while it waited: concurrent misses cause one fetch. A ``kid``
    not in a fresh set refetches at once, so a rotated key works on its first token, but at most once per
    ``jwks_cache_seconds`` window (owner ruling Q167c): tokens naming keys that do not exist cost one fetch
    per window, not one each.
    """
    cached = _cached(issuer)
    if cached is not None and time.monotonic() - cached.fetched_at < issuer.jwks_cache_seconds and kid in cached.keys:
        return cached.keys[kid]
    with _fetch_lock(issuer):
        now = time.monotonic()
        cached = _cached(issuer)
        if cached is not None and now - cached.fetched_at < issuer.jwks_cache_seconds:
            if kid in cached.keys:
                return cached.keys[kid]
            last = cached.unknown_refetch_at
            if last is not None and now - last < issuer.jwks_cache_seconds:
                return None
            # The attempt counts against the window whether or not the fetch succeeds (PR #1991 review,
            # round 2): during an outage, unknown kids cost one failed fetch per window, not one each.
            _store(issuer, _KeySet(cached.keys, cached.fetched_at, unknown_refetch_at=now))
            keys = _fetch_jwks(issuer.jwks_url)
            _store(issuer, _KeySet(keys, now, unknown_refetch_at=now))
            return keys.get(kid)
        keys = _fetch_jwks(issuer.jwks_url)
        _store(issuer, _KeySet(keys, now))
        return keys.get(kid)


def _reset_jwks_for_tests() -> None:
    with _jwks_lock:
        _jwks.clear()
        _fetch_locks.clear()


# -- verification --------------------------------------------------------------------------------------------


#: How the user was found, recorded in the credential handle (and so in the audit and the batch provenance):
#: ``link`` (an ExternalIdentity row), ``email`` (a verified email on an existing user), or ``none``.
MATCH_PATHS: Final[tuple[str, ...]] = ("link", "email", "none")


def _handle(issuer: IdpJwtIssuer, subject: str = "", path: str = "") -> str:
    """``<issuer id>[:<path>]:<16 hex of SHA-256(subject)>``: never the token, the subject or the email."""
    if not subject:
        return issuer.id
    digest = hashlib.sha256(subject.encode()).hexdigest()[:16]
    return f"{issuer.id}:{path}:{digest}" if path else f"{issuer.id}:{digest}"


def _fail(issuer: IdpJwtIssuer, reason: str, subject: str = "", path: str = "") -> IdpJwtVerdict:
    if reason not in IDP_JWT_REASONS:  # a programming error, not a request outcome
        raise ValueError(f"unknown idp_jwt reason {reason!r}")
    return IdpJwtVerdict(
        ok=False,
        user=None,
        client_id=issuer.id,
        scopes=(),
        credential_handle=_handle(issuer, subject, path),
        reason=reason,
    )


def verify(authorization: str | None, issuer: IdpJwtIssuer) -> IdpJwtVerdict:
    """Verify ``authorization`` as a token from ``issuer`` and resolve its user, or say why not."""
    import jwt

    token = _token(authorization)
    if token is None:
        return _fail(issuer, "malformed")
    try:
        header = jwt.get_unverified_header(token)
    except jwt.InvalidTokenError, RecursionError:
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
    except jwt.InvalidTokenError, RecursionError:
        return _fail(issuer, "malformed")
    return _principal(issuer, claims)


def _principal(issuer: IdpJwtIssuer, claims: Mapping[str, Any]) -> IdpJwtVerdict:
    """Find the TAP user: an explicit link first, then (if the issuer states one) a verified email match.

    A link wins over an email match. A subject whose link was deactivated is refused outright and never falls
    through to the email match: unlinking someone must stop them, whatever their token says.
    """
    from tap_auth.agent_tokens import holds_delegation
    from tap_auth.models import ExternalIdentity, ExternalIdentityStatus

    subject = claims.get(issuer.user_claim)
    if not isinstance(subject, str) or not subject:
        return _fail(issuer, "malformed")
    link = (
        ExternalIdentity.objects.filter(
            provider_id=link_provider_id(issuer), provider_type=PROVIDER_TYPE, subject=subject
        )
        .select_related("user")
        .first()
    )
    user: Any
    if link is not None:
        if link.status != ExternalIdentityStatus.ACTIVE or not link.user.is_active:
            return _fail(issuer, "unknown_principal", subject, "link")
        user, path = link.user, "link"
    else:
        user = _user_by_verified_email(issuer.email_match, claims)
        if user is None:
            return _fail(issuer, "unknown_principal", subject, "none")
        if not holds_delegation(user):
            # Checked before the join: only a call the match ADMITS writes the link (req-tap-auth-idp-jwt-10),
            # so a refused caller reserves no subject-to-user mapping for later.
            return _fail(issuer, "not_delegated", subject, "email")
        # The first match writes the link (owner rulings Q184d, Q216b); later calls take the link path. A row
        # written by a concurrent call first is read back, so the caller is never joined twice.
        from tap_auth.identity_links import LinkTarget, auto_join_by_email

        target = LinkTarget(PROVIDER_TYPE, issuer.id, link_provider_id(issuer), "", "")
        if auto_join_by_email(target, subject=subject, user=user) is None:
            return (
                _principal(issuer, claims)
                if _has_link(issuer, subject)
                else _fail(issuer, "unknown_principal", subject, "none")
            )
        path = "email"
    if not holds_delegation(user):
        # The same gate an OAuth token meets: a call made for a human by an agent needs ai.delegate
        # (req-tap-auth-oauth-delegated-actor-3). The policy also enforces it on every check (the ceiling).
        return _fail(issuer, "not_delegated", subject, path)
    return IdpJwtVerdict(
        ok=True,
        user=user,
        client_id=issuer.id,
        scopes=issuer.scopes,
        credential_handle=_handle(issuer, subject, path),
        reason="",
    )


def _has_link(issuer: IdpJwtIssuer, subject: str) -> bool:
    from tap_auth.models import ExternalIdentity

    # Filtered on the type as _principal's own lookup is, so the re-read below always finds what this found.
    return ExternalIdentity.objects.filter(
        provider_id=link_provider_id(issuer), provider_type=PROVIDER_TYPE, subject=subject
    ).exists()


def _verified(value: Any) -> bool:
    """A JSON ``true``, or the string ``"true"`` some issuers send, as ``openid_connect`` reads it. An absent
    flag, or anything else, is not verified."""
    if isinstance(value, bool):
        return value
    return isinstance(value, str) and value.strip().lower() == "true"


def _user_by_verified_email(match: EmailMatch | None, claims: Mapping[str, Any]) -> Any | None:
    """The one existing active user whose email the token asserts as verified, inside the allow-lists.

    Verified means the stated ``email_verified_claim`` is true, or the issuer vouches for the claim
    (``issuer_vouches_for_email``, owner ruling Q178a). ``None`` when the issuer states no email match, the
    claim is absent, the email is not verified in one of those two ways, the domain or address is outside
    the allow-lists, or not exactly one active user has the email
    (email is not unique in TAP, so two matches are refused rather than one picked). Nothing is created.
    """
    from tap_auth.identity_links import user_for_email

    if match is None:
        return None
    if not match.issuer_vouches_for_email and (
        match.email_verified_claim is None or not _verified(claims.get(match.email_verified_claim))
    ):
        return None
    return user_for_email(
        claims.get(match.email_claim), allowed_domains=match.allowed_domains, allowed_emails=match.allowed_emails
    )
