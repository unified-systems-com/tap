"""TAP's own signature-algorithm check for a SAML Response (req-tap-auth-saml-dependency-7).

Runs on the decoded Response before python3-saml sees it. Every `ds:SignatureMethod` and
`ds:DigestMethod` inside any `ds:Signature`, at any depth, must name an RSA signature or a digest
over SHA-256, SHA-384 or SHA-512; anything else or a missing `Algorithm` is refused, and so is a
signature whose `SignedInfo` names no `SignatureMethod` or has a `Reference` without its own
`DigestMethod`. Elements outside a signature are not this check's: RSA-OAEP key transport in an
encrypted assertion carries its own `ds:DigestMethod`, which is not a signature algorithm.

Why a second layer (owner ruling Q159a, 2026-12-15): the FIPS provider refuses SHA-1 *signing*
but still *verifies* an RSA-SHA1 signature, because FIPS 140-3 allows SHA-1 for verifying legacy
signatures (measured through xmlsec 1.3.18 in a FIPS image). So FIPS is not what keeps a SHA-1
assertion out. python3-saml's `reject_deprecated_algorithm` does, and this check does too,
independently, in both FIPS modes. Each layer is tested with the other off.

The parse uses python3-saml's own hardened parser (DTDs and entities forbidden), the same one
it validates with. A refusal names the method kind, and the refused `Algorithm` only when it is
one of the identifiers TAP knows (public protocol text); any other value is untrusted input and is not echoed.
"""

from __future__ import annotations

from typing import Final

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

#: The only transforms and canonicalizations a signature may name: the ones SAML signatures use (enveloped
#: signature, Exclusive and inclusive C14N, with or without comments). XSLT, XPath and the rest run code or
#: queries inside signature verification and are refused before it (AI review, PR# 2017 - tap).
ALLOWED_TRANSFORMS = frozenset(
    {
        "http://www.w3.org/2000/09/xmldsig#enveloped-signature",
        "http://www.w3.org/2001/10/xml-exc-c14n#",
        "http://www.w3.org/2001/10/xml-exc-c14n#WithComments",
        "http://www.w3.org/TR/2001/REC-xml-c14n-20010315",
        "http://www.w3.org/TR/2001/REC-xml-c14n-20010315#WithComments",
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
        signed_info = signature.find(f"{{{_DS}}}SignedInfo")
        if signed_info is None or signed_info.find(f"{{{_DS}}}SignatureMethod") is None:
            raise SamlAlgorithmRefused(f"{REFUSAL_CODE}: a signature names no SignatureMethod")
        references = signed_info.findall(f"{{{_DS}}}Reference")
        if not references or any(ref.find(f"{{{_DS}}}DigestMethod") is None for ref in references):
            raise SamlAlgorithmRefused(f"{REFUSAL_CODE}: a signature reference names no DigestMethod")
        if signature.find(f".//{{{_DS}}}RetrievalMethod") is not None:
            raise SamlAlgorithmRefused(f"{REFUSAL_CODE}: a signature names a RetrievalMethod")
        for kind, allowed in (
            ("SignatureMethod", ALLOWED_SIGNATURE_METHODS),
            ("DigestMethod", ALLOWED_DIGEST_METHODS),
            ("Transform", ALLOWED_TRANSFORMS),
            ("CanonicalizationMethod", ALLOWED_TRANSFORMS),
        ):
            for element in signature.iter(f"{{{_DS}}}{kind}"):
                algorithm = element.get("Algorithm")
                if algorithm not in allowed:
                    raise SamlAlgorithmRefused(f"{REFUSAL_CODE}: {kind} {_shown(algorithm)} is not allowed")


#: The identifiers a refusal may repeat: the allow-lists and the common weak methods it refuses. Any other
#: `Algorithm` value is untrusted input and is never echoed.
KNOWN_IDENTIFIERS: Final = (
    ALLOWED_SIGNATURE_METHODS
    | ALLOWED_DIGEST_METHODS
    | ALLOWED_TRANSFORMS
    | frozenset(
        {
            "http://www.w3.org/2000/09/xmldsig#rsa-sha1",
            "http://www.w3.org/2000/09/xmldsig#dsa-sha1",
            "http://www.w3.org/2000/09/xmldsig#hmac-sha1",
            "http://www.w3.org/2000/09/xmldsig#sha1",
            "http://www.w3.org/2001/04/xmldsig-more#rsa-md5",
            "http://www.w3.org/2001/04/xmldsig-more#md5",
        }
    )
)


def _shown(algorithm: str | None) -> str:
    """The refused value as a refusal may print it: a known identifier verbatim, else a placeholder."""
    if algorithm is None:
        return "(no Algorithm)"
    if algorithm in KNOWN_IDENTIFIERS:
        return repr(algorithm)
    return "(an identifier TAP does not recognise)"
