"""The OAuth bearer resolver: validate an agent's access token for one resource (tap_auth; ruling k1).

Governed by ``tap_auth/specs/spec-tap-auth-agent-oauth-v0.md`` (req-tap-auth-oauth-middleware, req-tap-auth-oauth-audience); the
spec wins over this code. Its working history is on unified-systems-com/tap#1766 (comments 7462168069,
7462181855).

It is host-neutral: it takes the raw ``Authorization`` value and the exact resource of the route being
served, and returns a :class:`BearerVerdict`. It imports no Django request and nothing from ``tap_cares``
or ``tap_api``, so the k1 credential middleware, a Ninja auth class and a test can all call it. It never
raises for anything a request can send. It raises only for an infrastructure fault or a misconfiguration,
which the caller answers with a sanitized 500.

It has no side effects: it writes nothing and logs neither the header nor the token. The caller audits a
failure from ``reason`` and ``credential_handle``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from django.apps import apps
from django.conf import settings
from django.utils import timezone

if TYPE_CHECKING:
    from django.contrib.auth.base_user import AbstractBaseUser

#: Every reason a failure verdict can carry; the audit and any label check validate against it.
BEARER_REASONS: Final[tuple[str, ...]] = (
    "missing",
    "malformed",
    "expired",
    "revoked",
    "wrong_audience",
    "unknown_principal",
)

#: The ``credential_kind`` of every verdict this module returns.
CREDENTIAL_KIND: Final = "oauth_bearer"

# RFC 6750 §2.1: "Bearer" 1*SP b64token, the scheme matched without regard to case.
_BEARER = re.compile(r"^[Bb][Ee][Aa][Rr][Ee][Rr] +([A-Za-z0-9\-._~+/]+=*)$")

# RFC 6750 §3.1 error code per failure reason; "missing" carries none.
_ERROR_CODE: Final[dict[str, str]] = {
    "malformed": "invalid_request",
    "expired": "invalid_token",
    "revoked": "invalid_token",
    "wrong_audience": "invalid_token",
    "unknown_principal": "invalid_token",
}

#: The challenge when this install runs no authorization server: never empty, and no metadata to point at.
SERVER_OFF_CHALLENGE: Final = 'Bearer error="invalid_token"'


@dataclass(frozen=True)
class BearerVerdict:
    """One resolution of a bearer credential (tap#1766 contract)."""

    ok: bool
    credential_kind: str
    user: AbstractBaseUser | None
    client_id: str
    scopes: tuple[str, ...]
    # A token row's id, never the token; kept out of repr all the same (secret-flow guard).
    credential_handle: str = field(repr=False)
    reason: str
    challenge: str


def metadata_url(resource: str) -> str:
    """The RFC 9728 protected-resource metadata URL for ``resource`` (origin + path).

    The well-known segment goes between the origin and the resource's path, per RFC 9728 §3.1.
    """
    scheme_end = resource.index("://") + 3
    path_start = resource.find("/", scheme_end)
    if path_start == -1:
        return resource + "/.well-known/oauth-protected-resource"
    return resource[:path_start] + "/.well-known/oauth-protected-resource" + resource[path_start:]


def instance_audience() -> str:
    """The one audience every access token of this instance carries: ``<canonical origin>/api/``.

    Contract #2 amendment AUD1 (tap#1766; George, Q8): the instance is the token boundary and capabilities
    and scopes are the permission system. The origin is ``TAP_PASSKEY_ORIGIN``, never the request's host.
    """
    from tap_auth.origin import canonical_origin

    return canonical_origin() + "/api/"


def _check_reason(reason: str) -> None:
    if reason not in BEARER_REASONS:  # a programming error, not a request outcome
        raise ValueError(f"unknown bearer reason {reason!r}")


def bearer_challenge(reason: str, *, metadata_resource: str) -> str:
    """The ``WWW-Authenticate`` value for a bearer failure of ``reason``.

    The one builder of it (contract #2, A1, tap#1766 comment 7462514241): the resolver's verdicts and
    ``tap_auth.ninja_auth.Accepts``' anonymous 401 both come from here, so the two cannot drift. ``missing``
    carries no ``error`` (RFC 6750 §3.1); it is how an MCP client discovers the authorization server.
    ``metadata_resource`` is the mount the client called (``<origin><mount>``): its RFC 9728 document is
    the one named (AUD3), even though the token's audience is the instance's (AUD1).
    When this install runs no authorization server it is :data:`SERVER_OFF_CHALLENGE`, with no metadata.
    """
    _check_reason(reason)
    if not server_enabled():
        return SERVER_OFF_CHALLENGE
    value = f'Bearer resource_metadata="{metadata_url(metadata_resource)}"'
    code = _ERROR_CODE.get(reason)
    if code:
        value += f', error="{code}"'
    return value


def _fail(reason: str, metadata_resource: str, *, handle: str = "", challenge: str | None = None) -> BearerVerdict:
    _check_reason(reason)
    return BearerVerdict(
        ok=False,
        credential_kind=CREDENTIAL_KIND,
        user=None,
        client_id="",
        scopes=(),
        credential_handle=handle,
        reason=reason,
        challenge=bearer_challenge(reason, metadata_resource=metadata_resource) if challenge is None else challenge,
    )


def holds_delegation(user: Any) -> bool:
    """Whether ``user`` is an active actor holding ``ai.delegate``, the gate on every delegated call (SC5)."""
    from tap_auth.policy import DELEGATE_CAPABILITY, can
    from tap_grid.caller_context import CallerContext

    return can(CallerContext(user=user, scope_ceiling=None), DELEGATE_CAPABILITY)


def server_enabled() -> bool:
    """Whether this install runs the agent authorization server.

    Both must hold: the boot profile enabled it (``settings.TAP_AGENT_OAUTH`` is the enabled block, else
    empty) and ``allauth.idp.oidc`` is installed. In production the second follows from the first. The test
    runner installs the app always, so its tables exist, and leaves the server off unless a test enables it.
    """
    return bool(getattr(settings, "TAP_AGENT_OAUTH", None)) and apps.is_installed("allauth.idp.oidc")


def validate_access_token(
    authorization: str | None, *, resource: str, metadata_resource: str, query_has_token: bool
) -> BearerVerdict:
    """Resolve ``authorization`` against ``resource``, exactly as the tap#1766 contract defines.

    Args:
        authorization: The raw ``Authorization`` header value, or ``None`` when absent.
        resource: The exact audience the token must carry: :func:`instance_audience` (AUD1, AUD2). No
            normalisation; an exact element match against the token's stored resources.
        metadata_resource: ``<origin><mount>`` of the route the client called; a failure's challenge
            points at its RFC 9728 document (AUD3).
        query_has_token: True when the request also carries ``access_token`` in its query or body.
    """
    m = metadata_resource
    if not server_enabled():
        return _fail("revoked", m, challenge=SERVER_OFF_CHALLENGE)
    if query_has_token:
        # Contract 1: a token in the query or body is refused as malformed, header or not (RFC 6750 §2.3
        # is not supported; a URL is logged in too many places).
        return _fail("malformed", m)
    if authorization is None or not authorization.strip() or not authorization.lower().startswith("bearer"):
        return _fail("missing", m)
    match = _BEARER.fullmatch(authorization)
    if match is None:
        return _fail("malformed", m)

    from allauth.idp.oidc.models import Token

    token = (
        Token.objects.by_value(match.group(1))
        .filter(type=Token.Type.ACCESS_TOKEN)
        .select_related("user", "client")
        .first()
    )
    if token is None:
        return _fail("revoked", m)
    handle = str(token.pk)
    # A token with no expiry is refused, never valid forever (allauth sets one on every access token).
    if token.expires_at is None or token.expires_at <= timezone.now():
        return _fail("expired", m, handle=handle)
    if resource not in token.get_resources():
        return _fail("wrong_audience", m, handle=handle)
    user = token.user
    if user is None or not user.is_active or token.client is None:
        return _fail("unknown_principal", m, handle=handle)
    if not holds_delegation(user):
        # The human no longer holds ai.delegate (or never did): every token they granted stops at the next
        # call, whether or not the operation itself makes a capability check (req-tap-auth-oauth-delegated-actor-3).
        return _fail("revoked", m, handle=handle)
    if not token.check_user_auth_hash():
        # The user's credentials changed since the grant (allauth 65.23.1 fails these tokens too).
        return _fail("revoked", m, handle=handle)
    return BearerVerdict(
        ok=True,
        credential_kind=CREDENTIAL_KIND,
        user=user,
        client_id=str(token.client.id),
        scopes=tuple(sorted(token.get_scopes())),
        credential_handle=handle,
        reason="",
        challenge="",
    )
