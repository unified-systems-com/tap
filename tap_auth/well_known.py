"""TAP's ``/.well-known/`` routes outside allauth's: RFC 8414 server metadata, and 404 for anything unknown.

An MCP client discovers the authorization server from the RFC 9728 document's ``authorization_servers``,
then asks that server for ``/.well-known/oauth-authorization-server`` (RFC 8414) before it tries
``/.well-known/openid-configuration``. Without the first, the request fell through to tap_web's catch-all
and was redirected to the login page, and the client failed to parse HTML as JSON (the X2 local proof,
2026-12-07).

- :func:`authorization_server_metadata` answers the RFC 8414 document while the agent authorization
  server is enabled. It is allauth's own discovery document, trimmed by ``TapOIDCAdapter`` exactly as
  ``/.well-known/openid-configuration`` is, so the two can never disagree: the issuer is the canonical
  origin, which has no path, so this one URL is the issuer's metadata (RFC 8414 §3.1).
- :func:`unknown_well_known` answers 404 for every other ``/.well-known/`` path, whether or not the
  server is enabled. ``/.well-known`` is tap_auth's reserved prefix (``TapAuthConfig.reserved_url_prefixes``),
  and an unknown or switched-off route answers 404, never a redirect to sign in.
"""

from __future__ import annotations

from importlib import import_module

from django.contrib.auth.decorators import login_not_required
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import re_path
from django.views.decorators.http import require_GET, require_safe


@login_not_required
@require_GET
def authorization_server_metadata(request: HttpRequest) -> HttpResponse:
    """RFC 8414 authorization server metadata: the same document as the OIDC discovery one."""
    response: HttpResponse = import_module("allauth.idp.oidc.views").configuration(request)
    response["Access-Control-Allow-Origin"] = "*"
    return response


@login_not_required
@require_safe
def unknown_well_known(request: HttpRequest, rest: str) -> JsonResponse:
    """404 for a ``/.well-known/`` path nothing serves: JSON, so a client reading metadata sees a miss.

    GET and HEAD only, as every ``/.well-known/`` document is read with them; any other method is 405.
    """
    return JsonResponse({"error": "not_found"}, status=404)


#: Served only while the agent authorization server is enabled.
server_urlpatterns = [
    re_path(
        r"^\.well-known/oauth-authorization-server$",
        authorization_server_metadata,
        name="oauth_authorization_server",
    ),
]

#: Always served, after every specific ``/.well-known/`` route.
fallback_urlpatterns = [
    re_path(r"^\.well-known/(?P<rest>.*)$", unknown_well_known, name="well_known_unknown"),
]
