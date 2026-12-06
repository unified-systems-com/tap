"""The instance's one canonical public origin (req-tap-auth-oauth-server-2).

Shared by the credential middleware, ``Accepts`` and the resolver (the instance audience, AUD1) and by
the authorization server's adapter (the issuer). Never derived from the request's host.
"""

from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


def canonical_origin() -> str:
    """``TAP_PASSKEY_ORIGIN`` without a trailing slash; unset is refused, never replaced by the request's host.

    It is the passkey origin, so a user logs in at the authorize step on the origin their passkey works on.
    """
    origin = str(getattr(settings, "TAP_PASSKEY_ORIGIN", "") or "").rstrip("/")
    if not origin:
        raise ImproperlyConfigured("TAP_PASSKEY_ORIGIN is not set; the instance has no canonical origin")
    return origin
