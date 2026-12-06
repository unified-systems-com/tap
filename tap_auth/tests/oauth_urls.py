"""A test URLConf with the agent authorization server mounted, as tap_auth.root_urls mounts it when enabled.

The production URLConf decides once, at import, whether to mount the server; tests that need it on use
this module instead (``settings.ROOT_URLCONF``), alongside the credential test API and the auth routes.
"""

from __future__ import annotations

from django.urls import include, path

from tap_auth import protected_resource
from tap_auth.allauth_surface import tap_idp_urlpatterns
from tap_auth.tests import credential_api

urlpatterns = [
    *protected_resource.urlpatterns,
    *tap_idp_urlpatterns(),
    path("auth/", include("tap_auth.urls")),
    *credential_api.urlpatterns,
]
