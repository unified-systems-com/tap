"""A test URLConf with the agent authorization server mounted, as tap_auth.root_urls mounts it when enabled.

The production URLConf decides once, at import, whether to mount the server; tests that need it on use
this module instead (``settings.ROOT_URLCONF``), alongside the credential test API and the auth routes.
"""

from __future__ import annotations

from django.urls import include, path

from tap_auth import protected_resource, well_known
from tap_auth.allauth_surface import tap_idp_urlpatterns
from tap_auth.tests import credential_api

urlpatterns = [
    # In tap_auth.root_urls' order, then tap/urls.py's tap_web catch-all last, so a /.well-known/ path
    # nothing serves would reach it here as it does in production.
    *protected_resource.urlpatterns,
    *well_known.server_urlpatterns,
    *tap_idp_urlpatterns(),
    *well_known.fallback_urlpatterns,
    path("auth/", include("tap_auth.urls")),
    *credential_api.urlpatterns,
    path("", include("tap_web.urls")),
]
