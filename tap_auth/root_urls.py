"""The routes tap_auth serves at the origin root, outside ``/auth/`` and outside ``/api`` (ruling f).

The agent authorization server's routes (``/.well-known/openid-configuration``, ``/identity/o/...``) are
mounted here, with the RFC 9728 protected-resource documents, only while the boot profile enables the server, so an install that does not declare it has no
idp route at all (req-tap-auth-oauth-server-1). The decision is taken once, when the URLConf is built,
which is after settings are final.

``tap/urls.py`` includes this module with one line. Every route here belongs to tap_auth.
"""

from __future__ import annotations

from typing import Any

from tap_auth.agent_tokens import server_enabled


def _patterns() -> list[Any]:
    if not server_enabled():
        return []
    from tap_auth import protected_resource
    from tap_auth.allauth_surface import tap_idp_urlpatterns

    # RFC 9728 first: its path is under /.well-known/ too, and is not one of allauth's.
    return [*protected_resource.urlpatterns, *tap_idp_urlpatterns()]


urlpatterns: list[Any] = _patterns()
