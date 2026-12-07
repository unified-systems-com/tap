"""TAP's wrappers around allauth's authorize and token views: one audience per instance (AUD6).

Contract #2 amendment AUD1-AUD6 (tap#1766; George, Q8): every token's audience is exactly
``<canonical origin>/api/``. allauth 65.23 stores the ``resource`` the client REQUESTS on each code, access
and refresh token and has no hook to issue another, and an MCP client requests the mount it discovered
(``<origin>/api/mcp/``) at both steps. So before allauth reads the request:

- every requested ``resource`` must be a bearer mount that is serving right now;
- the request then reaches allauth with exactly one ``resource=<origin>/api/``, also when it named none,
  which binds every token at issue;
- anything else, the instance audience named directly included, is refused as ``invalid_target`` by this
  module at both endpoints (at the token endpoint because allauth's token view lets a resource
  ``ValidationError`` escape as a 500).
- a signed-in human without ``ai.delegate`` cannot authorize an agent, and a code or refresh token of such a
  human is refused ``invalid_grant`` at the token endpoint (req-tap-auth-oauth-delegated-actor-3).

A refresh that re-sends the mount (Claude Code does) becomes ``<origin>/api/`` and stays a subset of the
grant, so it succeeds and the new tokens carry the same single audience.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    JsonResponse,
    QueryDict,
)

from tap_auth.agent_tokens import holds_delegation, instance_audience
from tap_auth.bearer_routes import serving_bearer_paths
from tap_auth.origin import canonical_origin


def normalized_resources(params: QueryDict) -> QueryDict | None:
    """``params`` with its ``resource`` values replaced by the one instance audience, or ``None``.

    ``None`` when any requested value is not a serving bearer mount on the canonical origin.
    """
    origin = canonical_origin()
    allowed = {origin + path for path in serving_bearer_paths()}
    if any(value not in allowed for value in params.getlist("resource")):
        return None
    rewritten = params.copy()
    rewritten.setlist("resource", [instance_audience()])
    rewritten._mutable = False
    return rewritten


def wrap_authorization(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
    """The authorize view, its GET ``resource`` normalised; unknown values are left for allauth to refuse."""

    @functools.wraps(view)
    def authorization(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if request.method == "GET":
            rewritten = normalized_resources(request.GET)
            if rewritten is None:
                # Refused here, as the token endpoint refuses it: the instance audience itself, a mount that
                # is not serving, or another origin is never a resource a client may name.
                return HttpResponseBadRequest("invalid_target: the requested resource is not served here.")
            request.GET = rewritten  # type: ignore[assignment]
        user = getattr(request, "user", None)
        if getattr(user, "is_authenticated", False) and not holds_delegation(user):
            # Consent needs ai.delegate (req-tap-auth-oauth-delegated-actor-3); a token would be refused anyway.
            return HttpResponseForbidden("You cannot authorize an agent: your account does not hold ai.delegate.")
        return view(request, *args, **kwargs)

    return authorization


def wrap_token(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
    """The token view, its POST ``resource`` normalised; an unknown value is RFC 8707 ``invalid_target``."""

    @functools.wraps(view)
    def token(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if request.method == "POST":
            rewritten = normalized_resources(request.POST)
            if rewritten is None:
                return JsonResponse(
                    {
                        "error": "invalid_target",
                        "error_description": "The requested resource is invalid, missing, unknown, or malformed.",
                    },
                    status=400,
                )
            request.POST = rewritten  # type: ignore[assignment]
            if not _grant_holder_may_delegate(request.POST):
                # The same body allauth answers for any grant it rejects, so the response says nothing
                # about the grant's holder (PR #1796 review, Codex).
                return JsonResponse({"error": "invalid_grant"}, status=400)
        return view(request, *args, **kwargs)

    return token


def _grant_holder_may_delegate(params: QueryDict) -> bool:
    """False when the code or refresh token being exchanged belongs to a human without ``ai.delegate``.

    Removing ``ai.delegate`` stops a grant at its next refresh or code exchange, not only at its next call
    (req-tap-auth-oauth-delegated-actor-3). A value allauth does not know is left for allauth to refuse.
    """
    from allauth.idp.oidc.models import Token

    grant_type = params.get("grant_type")
    if grant_type == "refresh_token":
        value, kind = params.get("refresh_token"), Token.Type.REFRESH_TOKEN
    elif grant_type == "authorization_code":
        value, kind = params.get("code"), Token.Type.AUTHORIZATION_CODE
    else:
        return True
    if not value:
        return True
    grant = Token.objects.by_value(value).filter(type=kind).select_related("user", "client").first()
    if grant is None or grant.user is None or grant.client is None or grant.client.id != params.get("client_id"):
        # Unknown, or not this client's: allauth refuses it with the same body, after its own checks.
        return True
    return holds_delegation(grant.user)


#: The allauth route names whose views are wrapped, and the wrapper for each.
WRAPPED_ROUTES: dict[str, Callable[[Callable[..., HttpResponse]], Callable[..., HttpResponse]]] = {
    "authorization": wrap_authorization,
    "token": wrap_token,
}
