"""Believe a forwarded scheme header only from the declared proxy (req-tap-serving-proxy-1, tap#503).

Django's ``SECURE_PROXY_SSL_HEADER`` makes ``request.is_secure()`` trust the header from
whoever sent it. Gunicorn already restricts its own rewrite to ``forwarded_allow_ips``, but
Django reads the raw header from ``META``, so a client that reaches the app directly could
still claim HTTPS. This middleware, first in the chain, removes the header when the peer
(``REMOTE_ADDR``, which gunicorn sets to the connecting address) is not a declared proxy.
Both checks read the same declaration (``tap.serving.trusted_proxy``).
"""

from __future__ import annotations

from collections.abc import Callable

from django.conf import settings
from django.http import HttpRequest, HttpResponse


class UntrustedForwardedHeaderMiddleware:
    """Drop the declared scheme header from requests whose peer is not a declared proxy."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        proxy = getattr(settings, "TAP_TRUSTED_PROXY", None)
        if proxy is not None and not proxy.trusts(request.META.get("REMOTE_ADDR", "")):
            request.META.pop(proxy.header, None)
        return self.get_response(request)
