"""TAP API URL configuration, included at ``/api/`` (tap/urls.py).

The one NinjaAPI serves ``/api/`` (its root), ``/api/docs``, ``/api/openapi.json`` and
``/api/<app_label>/...`` (req-tap-api-route-shape). The API is built here, when the URLconf is built
(req-tap-api-router-hook). ``/api/v1/...`` answers 404 for every method, from hidden operations of
the API (``tap_api.api.retire_global_version``; req-tap-api-route-shape-3).
"""

from django.http import HttpRequest, HttpResponse, HttpResponseNotFound
from django.urls import path, re_path
from django.views.decorators.http import require_http_methods

from tap_api.api import build_api

api = build_api()


@require_http_methods(["GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"])
def not_found(request: HttpRequest, rest: str = "") -> HttpResponse:
    """Anything else under ``/api/`` is a plain 404, never a fall-through to ``tap_web``'s page catch-all."""
    return HttpResponseNotFound(b"", content_type="text/plain")


urlpatterns = [
    path("", api.urls),
    re_path(r"^(?P<rest>.*)$", not_found, name="tap-api-not-found"),
]
