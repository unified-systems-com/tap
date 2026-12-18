"""TAP's checks on a validated SAML Response, and its single-use request records (req-tap-auth-saml-assertion).

Governed by ``tap_auth/specs/spec-tap-auth-saml-v0.md``; the spec wins over this code.

python3-saml (strict, assertion signature required) validates the signature and the standard fields first.
TAP then reads the validated assertion and holds it to what python3-saml leaves open, each failure with its
own refusal code (tap#1957 must-fixes):

- ``audience_missing``: no ``AudienceRestriction/Audience`` naming this SP. python3-saml 1.16 checks the
  audience only when one is present (``response.py``: ``if valid_audiences and ...``), so an assertion with
  none passes it.
- ``subject_confirmation_invalid``: no single ``SubjectConfirmation`` with ``Method`` bearer and a
  ``SubjectConfirmationData`` whose ``Recipient`` equals the canonical ACS URL exactly. python3-saml accepts
  the first confirmation passing its checks, each of which passes when its attribute is absent, and tests
  ``Recipient`` as a substring.
- ``confirmation_expired``: that confirmation's ``NotOnOrAfter`` is absent or passed (with python3-saml's
  300 s skew, S7).
- ``confirmation_not_yet_valid``: its ``NotBefore`` is in the future (same skew).
- ``in_response_to_mismatch``: its ``InResponseTo`` is absent, or differs from the Response's outer
  ``InResponseTo`` that allauth looks its state up by (unsigned when ``want_message_signed`` is false).
- ``request_state_consumed``: no outstanding request matches the signed ``InResponseTo``, this provider and
  this browser session, because it was used already, started on another provider or in another session, or
  expired. The consume is one ``DELETE``, so of two overlapping completions only one succeeds.

All checks are on one confirmation element: evidence split across two is refused.
"""

from __future__ import annotations

import datetime
import hashlib
import logging
from typing import Final

from django.utils import timezone

logger = logging.getLogger(__name__)

_SAMLP: Final = "urn:oasis:names:tc:SAML:2.0:protocol"
_SAML: Final = "urn:oasis:names:tc:SAML:2.0:assertion"
BEARER: Final = "urn:oasis:names:tc:SAML:2.0:cm:bearer"

#: python3-saml's clock skew, kept as is (owner ruling S7); stated here so TAP's own checks use the same.
CLOCK_SKEW_SECONDS: Final = 300

#: How long an outstanding request stays answerable: allauth's own state lifetime (``statekit.STATE_TTL``),
#: so no new number is introduced.
REQUEST_TTL_SECONDS: Final = 600

#: Every code TAP refuses a validated Response with.
REFUSAL_CODES: Final[tuple[str, ...]] = (
    "audience_missing",
    "subject_confirmation_invalid",
    "confirmation_expired",
    "confirmation_not_yet_valid",
    "in_response_to_mismatch",
    "request_state_consumed",
)


class SamlRefused(Exception):
    """A validated Response TAP refuses; ``code`` is one of :data:`REFUSAL_CODES`."""

    def __init__(self, code: str) -> None:
        if code not in REFUSAL_CODES:  # a programming error
            raise ValueError(f"unknown SAML refusal code {code!r}")
        super().__init__(code)
        self.code = code


def session_hash(session_key: str) -> str:
    return hashlib.sha256(session_key.encode()).hexdigest()


def record_request(request_id: str, provider_id: str, session_key: str) -> None:
    """Record an AuthnRequest TAP sent, and sweep records older than the request lifetime."""
    from tap_auth.models import OutstandingSamlRequest

    cutoff = timezone.now() - datetime.timedelta(seconds=REQUEST_TTL_SECONDS)
    OutstandingSamlRequest.objects.filter(created_at__lt=cutoff).delete()
    OutstandingSamlRequest.objects.create(
        request_id=request_id, provider_id=provider_id, session_key_hash=session_hash(session_key)
    )


def consume_request(request_id: str, provider_id: str, session_key: str) -> bool:
    """Consume the outstanding request, once: ``True`` for exactly one caller, ``False`` for every other."""
    from tap_auth.models import OutstandingSamlRequest

    cutoff = timezone.now() - datetime.timedelta(seconds=REQUEST_TTL_SECONDS)
    deleted, _ = OutstandingSamlRequest.objects.filter(
        request_id=request_id,
        provider_id=provider_id,
        session_key_hash=session_hash(session_key),
        created_at__gte=cutoff,
    ).delete()
    return deleted == 1


def _instant(value: str | None) -> datetime.datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    # SAML instants are UTC with an explicit zone; one without is unreadable here, never compared with an
    # aware clock (a TypeError would be a server error, not a refusal: AI review, PR# 2017 - tap).
    return parsed if parsed.tzinfo is not None else None


def checked_request_id(
    response_xml: str | bytes, *, sp_entity_id: str, acs_url: str, now: datetime.datetime | None = None
) -> str:
    """The signed ``InResponseTo`` of a Response python3-saml has validated, or raise :class:`SamlRefused`.

    ``response_xml`` is python3-saml's validated document (``auth.get_last_response_xml()``); python3-saml has
    already required exactly one signed assertion, so the one ``Assertion`` here is the signed one.
    """
    from onelogin.saml2.xmlparser import fromstring

    root = fromstring(
        response_xml if isinstance(response_xml, bytes) else response_xml.encode(),
        forbid_dtd=True,
        forbid_entities=True,
    )
    assertion = root.find(f"{{{_SAML}}}Assertion")
    if assertion is None:
        raise SamlRefused("subject_confirmation_invalid")
    # Each AudienceRestriction must name this SP: alternatives within one restriction, every restriction
    # required (SAML core 2.5.1.4). Flattening them would accept an assertion one restriction excludes TAP from.
    restrictions = assertion.findall(f"{{{_SAML}}}Conditions/{{{_SAML}}}AudienceRestriction")
    if not restrictions or any(
        sp_entity_id not in [(node.text or "").strip() for node in restriction.findall(f"{{{_SAML}}}Audience")]
        for restriction in restrictions
    ):
        raise SamlRefused("audience_missing")
    now = now or timezone.now()
    skew = datetime.timedelta(seconds=CLOCK_SKEW_SECONDS)
    # One element must carry every piece of evidence: Method, exact Recipient, then the time window.
    candidates = []
    for confirmation in assertion.findall(f"{{{_SAML}}}Subject/{{{_SAML}}}SubjectConfirmation"):
        data = confirmation.find(f"{{{_SAML}}}SubjectConfirmationData")
        if confirmation.get("Method") == BEARER and data is not None and data.get("Recipient") == acs_url:
            candidates.append(data)
    if not candidates:
        raise SamlRefused("subject_confirmation_invalid")
    in_time = []
    refusal = "confirmation_expired"
    for data in candidates:
        not_on_or_after, not_before = _instant(data.get("NotOnOrAfter")), _instant(data.get("NotBefore"))
        if not_on_or_after is None or now >= not_on_or_after + skew:
            continue
        if not_before is not None and now < not_before - skew:
            refusal = "confirmation_not_yet_valid"
            continue
        in_time.append(data)
    if not in_time:
        raise SamlRefused(refusal)
    outer = root.get("InResponseTo")
    for data in in_time:
        signed = data.get("InResponseTo")
        if signed and signed == outer:
            return str(signed)
    raise SamlRefused("in_response_to_mismatch")
