"""TAP API URL configuration, included at ``/api/`` (tap/urls.py).

``/api/v1/...`` is the transition mount, served in-process for one release (req-tap-api-v1-transition).
Everything else is the one NinjaAPI: ``/api/`` (its root), ``/api/docs``, ``/api/openapi.json`` and
``/api/<app_label>/...`` (req-tap-api-route-shape). The API is built here, when the URLconf is built
(req-tap-api-router-hook). There is no unversioned redirect any more: it would capture every
``/api/<app_label>/`` path.
"""

from django.http import HttpRequest, HttpResponse, HttpResponseNotFound
from django.urls import path, re_path

from tap_api.api import build_api
from tap_api.mounts import V1_SEGMENT
from tap_api.transition import v1_dispatch

api = build_api()


def not_found(request: HttpRequest, rest: str = "") -> HttpResponse:
    """Anything else under ``/api/`` is a plain 404, never a fall-through to ``tap_web``'s page catch-all."""
    return HttpResponseNotFound(b"", content_type="text/plain")


urlpatterns = [
    re_path(rf"^{V1_SEGMENT}/(?P<rest>.*)$", v1_dispatch, name="tap-api-v1-transition"),
    path("", api.urls),
    re_path(r"^(?P<rest>.*)$", not_found, name="tap-api-not-found"),
]
