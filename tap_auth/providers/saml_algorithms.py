"""TAP's own signature-algorithm check for a SAML Response (req-tap-auth-saml-dependency-7).

Runs on the decoded Response before python3-saml sees it. Every `ds:SignatureMethod` and
`ds:DigestMethod` in the document must name an RSA signature or a digest over SHA-256, SHA-384 or
SHA-512; anything else, a missing `Algorithm`, or a signature with neither element, is refused.

Why a second layer (owner ruling Q159a, 2026-12-15): the FIPS provider refuses SHA-1 *signing*
but still *verifies* an RSA-SHA1 signature, because FIPS 140-3 allows SHA-1 for verifying legacy
signatures (measured through xmlsec 1.3.18 in a FIPS image). So FIPS is not what keeps a SHA-1
assertion out. python3-saml's `reject_deprecated_algorithm` does, and this check does too,
independently, in both FIPS modes. Each layer is tested with the other off.

The parse uses python3-saml's own hardened parser (DTDs and entities forbidden), the same one
it validates with. Errors name the algorithm URI (public protocol text), never a document value.
"""

from __future__ import annotations

from onelogin.saml2.xmlparser import fromstring

_DS = "http://www.w3.org/2000/09/xmldsig#"

#: The only signature methods accepted: RSA over SHA-256/384/512 (Q159a).
ALLOWED_SIGNATURE_METHODS = frozenset(
    {
        "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256",
        "http://www.w3.org/2001/04/xmldsig-more#rsa-sha384",
        "http://www.w3.org/2001/04/xmldsig-more#rsa-sha512",
    }
)

#: The only digest methods accepted: SHA-256/384/512 (Q159a).
ALLOWED_DIGEST_METHODS = frozenset(
    {
        "http://www.w3.org/2001/04/xmlenc#sha256",
        "http://www.w3.org/2001/04/xmldsig-more#sha384",
        "http://www.w3.org/2001/04/xmlenc#sha512",
    }
)

#: The refusal code a caller records and shows; one code for every algorithm refusal.
REFUSAL_CODE = "signature_algorithm_refused"


class SamlAlgorithmRefused(Exception):
    """The Response names a signature or digest algorithm outside the allow-list."""

    code = REFUSAL_CODE


def check_signature_algorithms(response_xml: bytes) -> None:
    """Refuse a Response whose signatures use anything but RSA with SHA-256/384/512.

    Checks every `ds:Signature` in the document, wherever it sits (Response, Assertion, or
    elsewhere), so a wrapped or second signature cannot carry a weak algorithm past it. A document
    with no signature passes here: whether one is required is python3-saml's check
    (req-tap-auth-saml-assertion-1), not this one's.
    """
    try:
        root = fromstring(response_xml, forbid_dtd=True, forbid_entities=True)
    except Exception as exc:  # noqa: BLE001 - any parse failure is a refusal, not a crash.
        raise SamlAlgorithmRefused(
            f"{REFUSAL_CODE}: the Response is not well-formed XML ({type(exc).__name__})"
        ) from None
    for signature in root.iter(f"{{{_DS}}}Signature"):
        methods = signature.findall(f"{{{_DS}}}SignedInfo/{{{_DS}}}SignatureMethod")
        digests = signature.findall(f"{{{_DS}}}SignedInfo/{{{_DS}}}Reference/{{{_DS}}}DigestMethod")
        if not methods or not digests:
            raise SamlAlgorithmRefused(f"{REFUSAL_CODE}: a signature names no SignatureMethod or no DigestMethod")
        for element, allowed, kind in (
            *((m, ALLOWED_SIGNATURE_METHODS, "SignatureMethod") for m in methods),
            *((d, ALLOWED_DIGEST_METHODS, "DigestMethod") for d in digests),
        ):
            algorithm = element.get("Algorithm")
            if algorithm not in allowed:
                raise SamlAlgorithmRefused(f"{REFUSAL_CODE}: {kind} {algorithm!r} is not allowed")
