"""
TAP URL Configuration

URL structure:
    /admin/         Django admin interface — mounted only when the boot profile turns it on
                    (web.django_admin_enabled; req-tap-auth-django-admin), otherwise a 404
    /api/...        Versioned API — see tap_api/urls.py
    /auth/...       Authentication (login/logout/OIDC) — see tap_auth/urls.py
    /files/...      Held-file downloads — see tap_files/urls.py
    /viz/...        Visualization views
    /               Web interface (catch-all — must come last)
"""

from typing import Any

from django.conf import settings
from django.contrib import admin
from django.contrib.staticfiles.storage import staticfiles_storage
from django.http import Http404, HttpRequest, HttpResponse
from django.urls import include, path, re_path
from django.views.decorators.http import require_http_methods
from django.views.generic.base import RedirectView

#: Every method HTTP defines (RFC 9110 section 9, plus PATCH, RFC 5789). The off view answers 404 to each,
#: so an off admin looks the same whatever the method: no 405 tells a caller a route is there.
ADMIN_OFF_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"]


@require_http_methods(ADMIN_OFF_METHODS)
def admin_not_mounted(request: HttpRequest) -> HttpResponse:
    """Every ``/admin/`` path while Django admin is off: 404, the same as a route that was never there.

    The method list is explicit and names every method HTTP defines, so each answers 404 rather than
    405. A request the middleware refuses first is refused as on any other TAP path: an anonymous
    caller is sent to sign in, and an unsafe method without a CSRF token gets the CSRF 403.
    """
    raise Http404("Not found.")


def admin_urlpatterns(enabled: bool) -> list[Any]:
    """The ``/admin/`` mount: Django admin when ``enabled``, otherwise one pattern that answers 404.

    TAP-IMPLEMENTS: req-tap-auth-django-admin@3369b95a4ec0/88148e012509 (surface) — Django admin is served only when the boot
        profile turns it on; otherwise no admin view, login form or URL name exists.

    The off pattern has no name, so ``reverse("admin:...")`` raises ``NoReverseMatch``, and it answers
    before the tap_web catch-all, so no Page lookup runs for an ``/admin/`` path. ``/admin`` stays a
    reserved prefix either way (``tap_web.reserved``).
    """
    if enabled:
        return [path("admin/", admin.site.urls)]
    return [path("admin/", include([re_path(r"", admin_not_mounted)]))]


urlpatterns = [
    path("favicon.ico", RedirectView.as_view(url=staticfiles_storage.url("tap_web/favicon.ico"), permanent=True)),
    # Health has no network surface: the unauthenticated /healthz endpoint was
    # parked (req-tap-health-exposure-4). The instance introspects itself via the
    # in-process service (`tap_health.run_health`) and `manage.py health`.
    *admin_urlpatterns(settings.TAP_DJANGO_ADMIN_ENABLED),
    path("api/", include("tap_api.urls")),
    # Auth routes (login/logout/OIDC) owned by tap_auth, mounted under /auth/
    # rather than allauth's default /accounts/ (req-tap-auth-app-3). Must precede
    # the tap_web catch-all (path("") matches everything).
    path("auth/", include("tap_auth.urls")),
    # File downloads owned by tap_files (req-tap-files-download), behind the login wall.
    path("files/", include("tap_files.urls")),
    # viz must come before the tap_web catch-all (path("") matches everything)
    path("viz/", include("tap_viz.urls")),
    # tap_auth's root routes: the agent authorization server, only while the boot profile enables it
    # (spec-tap-auth-agent-oauth-v0). Before the tap_web catch-all.
    path("", include("tap_auth.root_urls")),
    path("", include("tap_web.urls")),
]
