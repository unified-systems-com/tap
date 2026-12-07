"""A test URLConf with the agent authorization server mounted, exactly as tap_auth.root_urls mounts it.

The production URLConf decides once, at import, whether to mount the server; tests that need it on use
this module instead (``settings.ROOT_URLCONF``). Its root routes come from ``tap_auth.root_urls._patterns()``
itself, built with the server on, so an omission or ordering regression in production fails these tests
(PR #1838 review). tap/urls.py's tap_web catch-all comes last, so a /.well-known/ path nothing serves
reaches it here as it does in production.
"""

from __future__ import annotations

from django.test.utils import override_settings
from django.urls import include, path

from tap_auth import root_urls
from tap_auth.tests import credential_api

with override_settings(TAP_AGENT_OAUTH={"enabled": True}):
    _root = root_urls._patterns()

urlpatterns = [
    *_root,
    path("auth/", include("tap_auth.urls")),
    *credential_api.urlpatterns,
    path("", include("tap_web.urls")),
]
