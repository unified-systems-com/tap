"""The SAML routes' gate: canonical origin, TAP's algorithm check, and metadata failures (req-tap-auth-saml-provider).

Governed by ``tap_auth/specs/spec-tap-auth-saml-v0.md``; the spec wins over this code.

allauth builds the ACS URL, the SP metadata and the AuthnRequest's ACS URL from the request's ``Host``, and
python3-saml's Destination check compares against that same host-derived URL. ``Host`` cannot be trusted
to be TAP's public address (forwarded host is not trusted, ``ALLOWED_HOSTS`` may list several names), so
every request under ``/auth/saml/`` whose scheme, host and port are not exactly the canonical origin's is
refused here with a 400, before allauth builds anything (``req-tap-auth-saml-provider-7``).

On the ACS (``POST .../acs/``) the decoded Response then passes TAP's own signature-algorithm allow-list
before python3-saml sees it (``req-tap-auth-saml-dependency-7``, owner ruling Q159a).

A metadata fetch that fails during a SAML request is answered with the sign-in-unavailable page, logged
with the provider id and reason, never a server error (``req-tap-auth-saml-provider-3``).
"""

from __future__ import annotations

import base64
import binascii
import logging
import re
from collections.abc import Callable
from typing import Final

from django.apps import apps
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest
from django.shortcuts import render

from tap_auth.installed import SAML_APP

logger = logging.getLogger(__name__)

#: ``/auth/saml/<provider id>/<route>/``, matched on ``path_info`` (the path Django routes on).
_SAML_PATH: Final = re.compile(r"^/auth/saml/(?P<provider>[^/]+)/(?P<route>[a-z/]*)$")


def _serves(provider_id: str) -> bool:
    """Whether ``provider_id`` is a ``saml`` provider that serves here. Settings keep only serving providers
    (``providers_allowed_beside``), so one turned off under ``auth.only_provider`` falls through to the 404
    its unmounted routes give (req-tap-auth-saml-lockdown-2), unparsed."""
    from django.conf import settings

    return any(
        isinstance(p, dict) and p.get("type") == "saml" and p.get("id") == provider_id
        for p in getattr(settings, "TAP_AUTH_PROVIDERS", None) or []
    )


def _request_origin_ok(request: HttpRequest) -> bool:
    """The request's scheme (after ``req-tap-serving-proxy-1``) and ``Host``, parsed, equal the canonical origin's."""
    from tap_auth.providers.saml import on_canonical_origin

    host = request.META.get("HTTP_HOST", "")
    if not host or "@" in host or "/" in host:
        return False
    return on_canonical_origin(f"{request.scheme}://{host}/")


class SamlGateMiddleware:
    """Refuse a SAML request off the canonical origin; check the ACS Response's algorithms; render metadata
    failures. Does nothing on any other path."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        match = _SAML_PATH.match(request.path_info)
        if match is None or not apps.is_installed(SAML_APP) or not _serves(match["provider"]):
            # No saml provider on this instance: its app is not installed and its routes do not mount, so
            # the gate parses nothing and the request falls through to the ordinary 404.
            return self.get_response(request)
        if not _request_origin_ok(request):
            logger.warning("[5a71] SAML request refused: not on the canonical origin (route=%s)", match["route"])
            return HttpResponseBadRequest("SAML requests are served only on this deployment's canonical address.")
        if match["route"] == "acs/" and request.method == "POST":
            refused = _algorithm_refusal(request, match["provider"])
            if refused is not None:
                return refused
        response = self.get_response(request)
        if match["route"] == "login/":
            _record_outstanding_request(request, response, match["provider"])
        return response

    def process_exception(self, request: HttpRequest, exception: Exception) -> HttpResponse | None:
        from tap_auth.saml_metadata import SamlMetadataUnavailable

        if not isinstance(exception, SamlMetadataUnavailable):
            return None
        match = _SAML_PATH.match(request.path_info)
        provider = match["provider"] if match else "<unknown>"
        # The provider id is a configured value matched by allauth's route; %r keeps a control character out.
        logger.warning("[5a72] SAML IdP metadata unavailable: provider=%r reason=%s", provider, exception)
        response = render(request, "tap_web/auth/provider_unreachable.html", status=503)
        response["Retry-After"] = "10"
        return response


def _algorithm_refusal(request: HttpRequest, provider: str) -> HttpResponse | None:
    """TAP's allow-list over the posted Response's signatures, before python3-saml runs. A Response that
    cannot be decoded is left to python3-saml, which refuses it on its own terms."""
    from tap_auth.providers.saml_algorithms import SamlAlgorithmRefused, check_signature_algorithms

    raw = request.POST.get("SAMLResponse")
    if not raw:
        return None
    try:
        document = base64.b64decode(raw, validate=False)
    except binascii.Error, ValueError:
        return None
    try:
        check_signature_algorithms(document)
    except SamlAlgorithmRefused as exc:
        logger.warning("[5a73] SAML response refused: provider=%r reason=%s", provider, exc.code)
        return render(
            request,
            "tap_web/auth/login_denied.html",
            {
                "reason": exc.code,
                "message": "The identity provider's response used a signature method this deployment does not accept.",
            },
            status=400,
        )
    return None


def _record_outstanding_request(request: HttpRequest, response: HttpResponse, provider: str) -> None:
    """When ``saml_login`` sends the browser to the IdP, record the AuthnRequest for single use
    (req-tap-auth-saml-assertion). The session is saved by then (SessionMiddleware runs inside this one), so its
    key exists; only a hash of it is stored."""
    from urllib.parse import parse_qs, urlsplit

    from tap_auth.saml_assertion import record_request

    location = response.get("Location", "") if response.status_code in (301, 302, 303, 307) else ""
    encoded = parse_qs(urlsplit(location).query).get("SAMLRequest", [""])[0]
    session_key = getattr(getattr(request, "session", None), "session_key", None)
    if not encoded or not session_key:
        return
    import zlib

    from onelogin.saml2.xmlparser import fromstring

    try:
        document = fromstring(zlib.decompress(base64.b64decode(encoded), -15), forbid_dtd=True)
    except Exception:  # noqa: BLE001 - TAP built this request; a failure here means it never reached the IdP.
        logger.error("[5a74] SAML login: could not read the AuthnRequest TAP sent (provider=%r)", provider)
        return
    request_id = document.get("ID")
    if request_id:
        record_request(request_id, provider, session_key)

