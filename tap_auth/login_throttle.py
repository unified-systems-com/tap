"""Password sign-in throttling: the two hooks TAP gives django-axes (req-tap-auth-login-throttle).

django-axes does the throttling itself. ``axes.backends.AxesStandaloneBackend`` sits first in
``AUTHENTICATION_BACKENDS`` and refuses a locked-out attempt before any password backend runs,
and its ``user_login_failed`` handler records each failure in the database. Every password
sign-in reaches it, because both password paths (the Django admin form at ``/admin/login/`` and
allauth's ``/auth/login/``) end in ``django.contrib.auth.authenticate()``. The settings that
choose the policy are in ``tap/settings.py``, each one declared, none left to axes's default.

This module holds only what TAP has to decide for itself:

* **Which spelling of a username is one account.** ``username_key`` lower-cases the submitted
  username (and, when that no longer fits the attempt's username column, keys on its sha256). A sign-in resolves a username case-insensitively: ``TapAllauthBackend`` (second in
  ``AUTHENTICATION_BACKENDS``, reached on both login forms) looks it up with allauth's
  ``get_user_by_username`` (``username__iexact``, then a ``.lower()`` comparison, because TAP
  leaves ``ACCOUNT_PRESERVE_USERNAME_CASING`` at allauth's True), so ``Admin`` and ``ADMIN`` sign in
  as ``admin``. Counting them separately would multiply the allowance by the number of casings.

* **Which address is the client.** ``client_ip`` reads ``REMOTE_ADDR`` and nothing else. TAP
  trusts a declared proxy for the request SCHEME only (``tap.serving.trusted_proxy``,
  ``req-tap-serving-proxy``, tap#503): gunicorn's ``forwarder_headers`` is empty and no part of
  Django reads ``X-Forwarded-For``. A throttle that believed that header would let any client
  choose the address its failures are counted against. Behind a proxy every client therefore
  shares the proxy's address, and the throttle counts per username there; see the spec.
* **What is stored with an attempt.** ``drop_request_text`` empties ``AccessAttempt.get_data``
  and ``post_data`` before every save. axes 9.1.0 fills them with the request's whole query
  string and form body (``AxesDatabaseHandler.user_login_failed``) and has no setting to stop it;
  masking named fields would still keep any field it does not know. Throttling and unlocking
  read only the username, address, user agent, time and count.
* **What a locked-out client is told.** ``lockout_response`` answers 429 with one fixed message.
  It names no username, no count and no time left, sets no CORS header, and is the same
  whether or not the username exists, so it tells a guesser nothing a failed sign-in does not.
"""

from __future__ import annotations

import hashlib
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


def username_key(request: HttpRequest, credentials: dict[str, Any] | None) -> str | None:
    """The username a failure is counted against: the submitted one, lower-cased.

    axes passes the credentials ``authenticate()`` was given (both login forms submit
    ``username``), or none, when it falls back to the form body. ``None`` when no username was
    submitted at all.
    """
    if credentials is not None:
        submitted = credentials.get(settings.AXES_USERNAME_FORM_FIELD)
    else:
        submitted = request.POST.get(settings.AXES_USERNAME_FORM_FIELD)
    if not isinstance(submitted, str):
        return None
    lowered = submitted.lower()
    # Lower-casing can LENGTHEN a string ("İ", U+0130, becomes two code points), so a username the
    # forms accept (at most 150 characters: the user model's field, which both login forms take
    # their limit from) can come out wider than the attempt's username column. axes would cut it to
    # fit (axes.helpers.get_client_username), and two long usernames sharing a prefix would then
    # share one count. A key that does not fit is replaced by a fixed-width digest of the whole
    # lowered value instead: distinct, stable, and the same for every casing of one username.
    from axes.models import AccessAttempt

    width = AccessAttempt._meta.get_field("username").max_length
    if width is not None and len(lowered) > width:
        digest_key = "sha256:" + hashlib.sha256(lowered.encode("utf-8")).hexdigest()
        return digest_key
    return lowered


def drop_request_text(sender: type, instance: Any, **kwargs: Any) -> None:
    """``pre_save`` on ``axes.AccessAttempt``: store none of the request's GET or POST text.

    Connected in ``TapAuthConfig.ready()``. Runs on the create and on every later update of a
    row, so neither the first failure's text nor an appended one reaches the database.
    """
    del sender, kwargs
    instance.get_data = ""
    instance.post_data = ""
