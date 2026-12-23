"""Believe forwarded headers only from the declared proxy (req-tap-serving-proxy-1, -5; tap#503, tap#706).

Django's ``SECURE_PROXY_SSL_HEADER`` makes ``request.is_secure()`` trust the header from
whoever sent it. Gunicorn already restricts its own rewrite to ``forwarded_allow_ips``, but
Django reads the raw header from ``META``, so a client that reaches the app directly could
still claim HTTPS. This middleware, first in the chain, removes the header when the peer
(``REMOTE_ADDR``, which gunicorn sets to the connecting address) is not a declared proxy.
Both checks read the same declaration (``tap.serving.trusted_proxy``).

The client address is the second forwarded fact. ``client_ip`` is the one place TAP decides it:
``REMOTE_ADDR``, unless the peer is a declared proxy and ``TAP_TRUSTED_PROXY_COUNT`` is above 0,
in which case it is the ``X-Forwarded-For`` entry that many places from the right. The middleware
removes ``X-Forwarded-For`` from every request that header is not believed on, and on a request it is
believed on cuts it to the entries the counted proxies appended, so no library downstream can read
an entry the client supplied.
"""

from __future__ import annotations

import ipaddress
import logging
from collections.abc import Callable

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse

from tap.serving import FORWARDED_FOR_META_HEADER as FORWARDED_FOR_META

logger = logging.getLogger(__name__)


def _entries(request: HttpRequest) -> list[str]:
    """The ``X-Forwarded-For`` entries, each stripped; one empty entry when the header is absent."""
    return [entry.strip() for entry in request.META.get(FORWARDED_FOR_META, "").split(",")]


def _forwarded_for_believed(request: HttpRequest) -> bool:
    """Whether this request's ``X-Forwarded-For`` comes from a declared proxy and a count reads it."""
    proxy = getattr(settings, "TAP_TRUSTED_PROXY", None)
    return (
        settings.TAP_TRUSTED_PROXY_COUNT > 0 and proxy is not None and proxy.trusts(request.META.get("REMOTE_ADDR", ""))
    )


def client_ip(request: HttpRequest) -> str:
    """The client's address, normalised; ``PermissionDenied`` when it cannot be known.

    TAP-IMPLEMENTS: req-tap-serving-proxy@ce4ec05639f4/443e08f438f0 (enforcement) — believes X-Forwarded-For only
        from a peer the one trusted-proxy declaration names, at the declared count; the client
        address every per-address throttle keys on (allauth through TapAccountAdapter.get_client_ip).

    From a peer that is not a declared proxy, or with a count of 0, it is ``REMOTE_ADDR`` and
    ``X-Forwarded-For`` is never read. From a declared proxy with a count of N, it is the Nth
    ``X-Forwarded-For`` entry from the right: each counted proxy appends one, so that entry is the
    address the outermost counted proxy saw. A request from a declared proxy whose header has
    fewer than N entries, or an entry that is not an address, is refused rather than keyed on the
    proxy: a throttle keyed on the proxy is one bucket shared by every client.
    """
    if _forwarded_for_believed(request):
        count = settings.TAP_TRUSTED_PROXY_COUNT
        entries = _entries(request)
        if len(entries) < count or not entries[-count]:
            logger.warning("a declared proxy's X-Forwarded-For has fewer entries than TAP_TRUSTED_PROXY_COUNT; refused")
            raise PermissionDenied("Unable to determine client IP address")
        candidate = entries[-count]
    else:
        candidate = request.META.get("REMOTE_ADDR", "")
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        raise PermissionDenied("Unable to determine client IP address") from None


class UntrustedForwardedHeaderMiddleware:
    """Drop forwarded headers that are not believed on this request.

    The declared scheme header is dropped when the peer is not a declared proxy
    (req-tap-serving-proxy-1); ``X-Forwarded-For`` is dropped whenever ``client_ip`` would not read
    it, and otherwise cut to its rightmost ``TAP_TRUSTED_PROXY_COUNT`` entries, the ones the counted
    proxies appended (req-tap-serving-proxy-5). ``client_ip`` reads the same entry either way.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        proxy = getattr(settings, "TAP_TRUSTED_PROXY", None)
        if proxy is not None and not proxy.trusts(request.META.get("REMOTE_ADDR", "")):
            request.META.pop(proxy.header, None)
        if not _forwarded_for_believed(request):
            request.META.pop(FORWARDED_FOR_META, None)
        elif FORWARDED_FOR_META in request.META:
            request.META[FORWARDED_FOR_META] = ", ".join(_entries(request)[-settings.TAP_TRUSTED_PROXY_COUNT :])
        return self.get_response(request)
