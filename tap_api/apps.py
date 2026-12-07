"""TAP API application configuration."""

from django.apps import AppConfig


class TapApiConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "tap_api"
    verbose_name = "TAP API"

    # Top-level URL prefix this app mounts (tap/urls.py), reserved against Page
    # slugs. Collected by tap_web.reserved.get_reserved_url_prefixes().
    reserved_url_prefixes: list[str] = ["/api"]

    def ready(self) -> None:
        """Connect a one-shot hook that builds the URLconf before a worker's first request.

        Routers are collected when the URLconf is built (tap_api.urls), never here (req-tap-api-router-hook).
        But Django builds the URLconf lazily, when it resolves the first request, and that is after
        tap_auth's credential middleware has already looked the request's mount up. On a fresh worker
        that lookup would miss a switched-on mount and refuse its first token. ``request_started`` fires
        before any middleware, so the registry is complete before the first credential is judged.
        """
        from django.core.signals import request_started

        request_started.connect(build_urlconf_once, dispatch_uid="tap_api.build_urlconf_once")


def build_urlconf_once(**kwargs: object) -> None:
    """Import the URLconf (which builds the API and registers mounts with tap_auth), then disconnect."""
    from django.core.signals import request_started
    from django.urls import get_resolver

    get_resolver().url_patterns  # noqa: B018 — the import is the point
    request_started.disconnect(dispatch_uid="tap_api.build_urlconf_once")
