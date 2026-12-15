"""Password sign-in throttling: the two hooks TAP gives django-axes (req-tap-auth-login-throttle).

django-axes does the throttling itself. ``axes.backends.AxesStandaloneBackend`` sits first in
``AUTHENTICATION_BACKENDS`` and refuses a locked-out attempt before any password backend runs,
and its ``user_login_failed`` handler records each failure in the database. Every password
sign-in reaches it, because both password paths (the Django admin form at ``/admin/login/`` and
allauth's ``/auth/login/``) end in ``django.contrib.auth.authenticate()``. The settings that
choose the policy are in ``tap/settings.py``, each one declared, none left to axes's default.

This module holds only what TAP has to decide for itself:

* **Which address is the client.** ``client_ip`` reads ``REMOTE_ADDR`` and nothing else. TAP
  trusts a declared proxy for the request SCHEME only (``tap.serving.trusted_proxy``,
  ``req-tap-serving-proxy``, tap#503): gunicorn's ``forwarder_headers`` is empty and no part of
  Django reads ``X-Forwarded-For``. A throttle that believed that header would let any client
  choose the address its failures are counted against. Behind a proxy every client therefore
  shares the proxy's address, and the throttle counts per username there; see the spec.
* **What a locked-out client is told.** ``lockout_response`` answers 429 with one fixed message.
  It names no username, no count and no time left, sets no CORS header, and is the same
  whether or not the username exists, so it tells a guesser nothing a failed sign-in does not.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.http import HttpRequest, HttpResponse


def client_ip(request: HttpRequest) -> str | None:
    """The address a failed sign-in is counted against: the connecting peer, ``REMOTE_ADDR``.

    ``None`` when the server supplied no peer address (a test client can do this); axes then
    records the attempt with no address, and the username still keys it.
    """
    peer = request.META.get("REMOTE_ADDR")
    return peer or None


def lockout_response(
    request: HttpRequest, original_response: HttpResponse | None, credentials: dict[str, Any] | None
) -> HttpResponse:
    """The answer to a sign-in attempt refused by the throttle: 429 and one fixed sentence.

    axes calls this with the request, the view's own response and the submitted credentials;
    none of them shapes the answer, which is the point.
    """
    del request, original_response, credentials
    return HttpResponse(
        str(settings.AXES_COOLOFF_MESSAGE),
        status=settings.AXES_HTTP_RESPONSE_CODE,
        content_type="text/plain; charset=utf-8",
    )
