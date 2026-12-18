"""TAP's own fetch of a SAML IdP's metadata (req-tap-auth-saml-provider, S3, S13, S14).

Governed by ``tap_auth/specs/spec-tap-auth-saml-v0.md``; the spec wins over this code.

allauth can fetch metadata itself (``idp.metadata_url``), but python3-saml's fetch follows redirects, and
owner ruling S14 refuses them. So TAP fetches it here, with ``https`` only, redirects refused and a 10 s
timeout, parses it with python3-saml's hardened parser (DTDs and entities forbidden), refuses an SSO URL
that is not ``https``, and keeps the parsed IdP block for an hour (S13). The adapter hands allauth that
block as an ordinary ``idp`` with ``entity_id``, ``sso_url`` and ``x509cert``, so allauth's own fetch never
runs.

The trust anchor is the TLS certificate of the metadata server, checked against the image's trust store
(S3). A pinned IdP certificate and a record CA bundle are backlog (tap#1954).
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

#: Fetch timeout in seconds (owner ruling S13, George's number).
METADATA_FETCH_TIMEOUT_SECONDS: Final = 10

#: How long a successfully parsed IdP block is reused, in seconds (S13). It is also how long a rotated or
#: revoked IdP signing certificate keeps being trusted.
METADATA_CACHE_SECONDS: Final = 60 * 60


class SamlMetadataUnavailable(Exception):
    """The IdP's metadata could not be fetched, parsed or accepted. Carries a reason fit for a log line."""


@dataclass(frozen=True)
class IdpBlock:
    """What allauth needs from the IdP's metadata."""

    entity_id: str
    sso_url: str
    x509cert: str

    @property
    def certificate_fingerprint(self) -> str:
        """SHA-256 of the signing certificate's DER bytes, hex. Public material; for the self-test."""
        import base64

        der = base64.b64decode("".join(self.x509cert.split()))
        return hashlib.sha256(der).hexdigest()

    def as_allauth_idp(self) -> dict[str, str]:
        return {"entity_id": self.entity_id, "sso_url": self.sso_url, "x509cert": self.x509cert}


@dataclass
class _Cached:
    block: IdpBlock
    fetched_at: float


_lock = threading.Lock()
_cache: dict[tuple[str, str], _Cached] = {}


def _https(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:  # an unparseable URL (e.g. an unclosed IPv6 bracket) is not an https URL
        return False
    return parts.scheme == "https" and bool(parts.hostname)


def fetch_idp(metadata_url: str, entity_id: str) -> IdpBlock:
    """The IdP block for ``entity_id`` from ``metadata_url``: cached for an hour, fetched otherwise.

    Raises :class:`SamlMetadataUnavailable` for any failure: a non-https URL, a network error, a redirect,
    a non-200 answer, a document with a DTD or entity, no entity matching ``entity_id``, no signing
    certificate, or a non-https SSO URL.
    """
    key = (metadata_url, entity_id)
    with _lock:
        cached = _cache.get(key)
        if cached is not None and time.monotonic() - cached.fetched_at < METADATA_CACHE_SECONDS:
            return cached.block
    block = _fetch_and_parse(metadata_url, entity_id)
    with _lock:
        _cache[key] = _Cached(block, time.monotonic())
    return block


def _fetch_and_parse(metadata_url: str, entity_id: str) -> IdpBlock:
    import requests

    if not _https(metadata_url):
        raise SamlMetadataUnavailable("the metadata URL is not https")
    # The timeout bounds each connect and each read; the deadline stops reading once 10 s have passed since
    # the fetch started, so an IdP that trickles bytes cannot stretch it read by read. A read already
    # waiting still ends at its own timeout (req-tap-auth-saml-provider-6).
    deadline = time.monotonic() + METADATA_FETCH_TIMEOUT_SECONDS
    try:
        with requests.get(
            metadata_url, timeout=METADATA_FETCH_TIMEOUT_SECONDS, allow_redirects=False, stream=True
        ) as response:
            if response.is_redirect or 300 <= response.status_code < 400:
                raise SamlMetadataUnavailable(
                    f"the metadata URL redirects (HTTP {response.status_code}); redirects are refused"
                )
            if response.status_code != 200:
                raise SamlMetadataUnavailable(f"HTTP {response.status_code}")
            chunks: list[bytes] = []
            # requests' default chunk size, not chunk_size=None: with None, urllib3 reads a non-chunked body
            # in one call, and the deadline below would only be checked after the whole body arrived.
            for chunk in response.iter_content():
                if time.monotonic() > deadline:
                    raise SamlMetadataUnavailable(
                        f"the fetch took longer than {METADATA_FETCH_TIMEOUT_SECONDS} seconds"
                    )
                chunks.append(chunk)
    except requests.RequestException as exc:
        raise SamlMetadataUnavailable(f"fetch failed ({type(exc).__name__})") from None
    return parse_idp(b"".join(chunks), entity_id)


def parse_idp(document: bytes, entity_id: str) -> IdpBlock:
    """Parse ``document`` with python3-saml's hardened parser and return ``entity_id``'s IdP block."""
    from onelogin.saml2.idp_metadata_parser import OneLogin_Saml2_IdPMetadataParser

    try:
        parsed = OneLogin_Saml2_IdPMetadataParser.parse(document, entity_id=entity_id)
    except Exception as exc:  # noqa: BLE001 - a DTD, an entity, malformed XML: all refused, never a crash.
        raise SamlMetadataUnavailable(f"the metadata could not be parsed ({type(exc).__name__})") from None
    idp = parsed.get("idp") or {}
    found = idp.get("entityId")
    if found != entity_id:
        raise SamlMetadataUnavailable("the metadata names no IdP with the configured idp_entity_id")
    sso_url = (idp.get("singleSignOnService") or {}).get("url") or ""
    if not _https(sso_url):
        raise SamlMetadataUnavailable("the metadata's SSO URL is not https")
    cert = idp.get("x509cert") or ""
    if not cert:
        certs = (idp.get("x509certMulti") or {}).get("signing") or []
        cert = certs[0] if certs else ""
    if not cert:
        raise SamlMetadataUnavailable("the metadata carries no signing certificate")
    if not _is_x509(cert):
        raise SamlMetadataUnavailable("the metadata's signing certificate is not a valid X.509 certificate")
    return IdpBlock(entity_id=found, sso_url=sso_url, x509cert=cert)


def _is_x509(cert: str) -> bool:
    """Whether ``cert`` (metadata's base64 text) decodes strictly and loads as an X.509 certificate, so a
    malformed one is refused here and never reaches the cache or the self-test's fingerprint."""
    import base64
    import binascii

    from cryptography import x509

    try:
        x509.load_der_x509_certificate(base64.b64decode("".join(cert.split()), validate=True))
    except binascii.Error, ValueError:
        return False
    return True


def _reset_for_tests() -> None:
    with _lock:
        _cache.clear()
