"""TAP API URL configuration, included at ``/api/`` (tap/urls.py).

The one NinjaAPI serves everything: ``/api/v1/...`` (the transition, hidden operations of the API,
req-tap-api-v1-transition), ``/api/`` (its root), ``/api/docs``, ``/api/openapi.json`` and
``/api/<app_label>/...`` (req-tap-api-route-shape). The API is built here, when the URLconf is built
(req-tap-api-router-hook). There is no unversioned redirect any more: it would capture every
``/api/<app_label>/`` path.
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
