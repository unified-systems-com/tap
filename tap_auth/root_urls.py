"""The routes tap_auth serves at the origin root, outside ``/auth/`` and outside ``/api`` (ruling f).

The agent authorization server's routes (``/.well-known/openid-configuration``, ``/identity/o/...``) are
mounted here, with the RFC 9728 protected-resource documents and the RFC 8414 server metadata, only while
the boot profile enables the server, so an install that does not declare it has no idp route at all
(req-tap-auth-oauth-server-1). Any other ``/.well-known/`` path answers 404 either way (``tap_auth.well_known``). The decision is taken once, when the URLConf is built,
which is after settings are final.

``tap/urls.py`` includes this module with one line. Every route here belongs to tap_auth.
"""

from __future__ import annotations

from typing import Any

from tap_auth.agent_tokens import server_enabled


def _patterns() -> list[Any]:
    from tap_auth import well_known

    # Last, whether or not the server is on: any other /.well-known/ path answers 404, never tap_web's
    # catch-all and its redirect to sign in (an MCP client parses the reply as JSON).
    fallback = well_known.fallback_urlpatterns
    if not server_enabled():
        return [*fallback]
    from tap_auth import protected_resource
    from tap_auth.allauth_surface import tap_idp_urlpatterns

    # RFC 9728 and RFC 8414 first: their paths are under /.well-known/ too, and are not allauth's.
    return [*protected_resource.urlpatterns, *well_known.server_urlpatterns, *tap_idp_urlpatterns(), *fallback]


urlpatterns: list[Any] = _patterns()
