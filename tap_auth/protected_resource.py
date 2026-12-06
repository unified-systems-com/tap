"""RFC 9728 protected-resource metadata, one document per serving bearer mount (contract #2 section 6, AUD3).

``/.well-known/oauth-protected-resource<mount>`` answers a document only while ``<mount>`` is a bearer
mount serving right now (:func:`tap_auth.bearer_routes.is_serving_bearer_path`), and 404 for anything
else, an unknown or switched-off mount included (George, line 9: "an unknown or switched-off route's
metadata answers 404"). It is mounted only while the authorization server is enabled.

``resource`` is the mount the client asked about, so discovery from ``/api/mcp/`` is unchanged; the
token the authorization server then issues carries the instance audience (AUD1, AUD6).
"""

from __future__ import annotations

from django.contrib.auth.decorators import login_not_required
from django.http import Http404, HttpRequest, JsonResponse
from django.urls import re_path
from django.views.decorators.http import require_GET

from tap_auth.bearer_routes import is_serving_bearer_path
from tap_auth.origin import canonical_origin


@login_not_required
@require_GET
def protected_resource_metadata(request: HttpRequest, mount: str) -> JsonResponse:
    """The RFC 9728 document for ``mount``, or 404."""
    if not is_serving_bearer_path(mount):
        raise Http404
    from tap_auth.idp_adapter import tool_scopes

    origin = canonical_origin()
    response = JsonResponse(
        {
            "resource": origin + mount,
            "authorization_servers": [origin],
            "scopes_supported": tool_scopes(),
            "bearer_methods_supported": ["header"],
        }
    )
    response["Access-Control-Allow-Origin"] = "*"
    return response


urlpatterns = [
    re_path(
        r"^\.well-known/oauth-protected-resource(?P<mount>/.*)$",
        protected_resource_metadata,
        name="oauth_protected_resource",
    ),
]
