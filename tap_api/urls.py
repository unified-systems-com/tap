"""TAP API URL configuration, included at ``/api/`` (tap/urls.py).

The one NinjaAPI serves ``/api/`` (its root), ``/api/docs``, ``/api/openapi.json`` and
``/api/<app_label>/...`` (req-tap-api-route-shape). The API is built here, when the URLconf is built
(req-tap-api-router-hook). ``/api/v1/...`` answers 404: the one-release transition mount is gone
(req-tap-api-route-shape-3), and ``v1`` stays a reserved label so no app can take it back.
"""

from django.http import HttpRequest, HttpResponse, HttpResponseNotFound
from django.urls import path, re_path
from django.views.decorators.http import require_http_methods

from tap_api.api import build_api
from tap_api.mounts import V1_SEGMENT

api = build_api()


@require_http_methods(["GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"])
def not_found(request: HttpRequest, rest: str = "") -> HttpResponse:
    """Anything else under ``/api/`` is a plain 404, never a fall-through to ``tap_web``'s page catch-all."""
    return HttpResponseNotFound(b"", content_type="text/plain")


urlpatterns = [
    # No global version segment (req-tap-api-route-shape-3): stated, not left to the catch-all.
    re_path(rf"^{V1_SEGMENT}(?:/(?P<rest>.*))?$", not_found, name="tap-api-no-global-version"),
    path("", api.urls),
    re_path(r"^(?P<rest>.*)$", not_found, name="tap-api-not-found"),
]
