"""Synthetic signed SAML Responses for the SAML dependency tests, signed by a key made at test time.

Each operation runs in its own child process so the test picks the OpenSSL configuration it runs
under: the image's FIPS configuration, or a `default`-provider-only one (FIPS not loaded). Only
the public certificate and the signed XML are written; the key stays in the test's tmp dir and is
never printed.

    python -m tap_auth.tests.saml_signing keygen <dir>
    python -m tap_auth.tests.saml_signing sign <dir> <sig-uri> <digest-uri> <out.xml>
    python -m tap_auth.tests.saml_signing verify <dir> <in.xml>        # xmlsec, no policy
    python -m tap_auth.tests.saml_signing policy <in.xml> <reject 0|1>  # python3-saml policy, no crypto
    python -m tap_auth.tests.saml_signing providers                     # loaded OpenSSL providers

Each prints one result line: `ok`, or `refused <ExceptionName> [<code>]`.
"""

from __future__ import annotations

import base64
import subprocess
import sys
from pathlib import Path

DS = "http://www.w3.org/2000/09/xmldsig#"
RSA_SHA256 = "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256"
RSA_SHA1 = "http://www.w3.org/2000/09/xmldsig#rsa-sha1"
SHA256 = "http://www.w3.org/2001/04/xmlenc#sha256"
SHA1 = "http://www.w3.org/2000/09/xmldsig#sha1"

RESPONSE = (
    '<samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" '
    'xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" ID="_resp" Version="2.0" '
    'IssueInstant="2026-12-15T00:00:00Z">'
    "<saml:Issuer>https://idp.invalid/metadata</saml:Issuer>"
    '<samlp:Status><samlp:StatusCode Value="urn:oasis:names:tc:SAML:2.0:status:Success"/></samlp:Status>'
    '<saml:Assertion ID="_assertion" Version="2.0" IssueInstant="2026-12-15T00:00:00Z">'
    "<saml:Issuer>https://idp.invalid/metadata</saml:Issuer>"
    "<saml:Subject><saml:NameID>synthetic-subject</saml:NameID></saml:Subject>"
    "</saml:Assertion></samlp:Response>"
)


def keygen(directory: Path) -> None:
    key, cert = directory / "key.pem", directory / "cert.pem"
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(key)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "openssl",
            "req",
            "-new",
            "-x509",
            "-key",
            str(key),
            "-subj",
            "/CN=tap-test-idp",
            "-days",
            "1",
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
    )


def sign(directory: Path, sig_uri: str, digest_uri: str, out: Path) -> None:
    """Sign the Assertion (enveloped, exclusive C14N), the shape an IdP sends."""
    import lxml.etree as etree
    import xmlsec

    transforms = {
        RSA_SHA256: xmlsec.constants.TransformRsaSha256,
        RSA_SHA1: xmlsec.constants.TransformRsaSha1,
        SHA256: xmlsec.constants.TransformSha256,
        SHA1: xmlsec.constants.TransformSha1,
    }
    root = etree.fromstring(RESPONSE.encode())
    assertion = root.find("{urn:oasis:names:tc:SAML:2.0:assertion}Assertion")
    xmlsec.tree.add_ids(root, ["ID"])
    signature = xmlsec.template.create(assertion, xmlsec.constants.TransformExclC14N, transforms[sig_uri])
    assertion.insert(1, signature)  # after Issuer, as the schema orders it
    ref = xmlsec.template.add_reference(signature, transforms[digest_uri], uri="#_assertion")
    xmlsec.template.add_transform(ref, xmlsec.constants.TransformEnveloped)
    xmlsec.template.add_transform(ref, xmlsec.constants.TransformExclC14N)
    xmlsec.template.add_x509_data(xmlsec.template.ensure_key_info(signature))
    ctx = xmlsec.SignatureContext()
    ctx.key = xmlsec.Key.from_file(str(directory / "key.pem"), xmlsec.constants.KeyDataFormatPem)
    ctx.key.load_cert_from_file(str(directory / "cert.pem"), xmlsec.constants.KeyDataFormatPem)
    ctx.sign(signature)
    out.write_bytes(etree.tostring(root))


def verify(directory: Path, xml: Path) -> None:
    """Cryptographic verification only, through xmlsec: no algorithm policy anywhere."""
    import lxml.etree as etree
    import xmlsec

    root = etree.fromstring(xml.read_bytes())
    xmlsec.tree.add_ids(root, ["ID"])
    ctx = xmlsec.SignatureContext()
    ctx.key = xmlsec.Key.from_file(str(directory / "cert.pem"), xmlsec.constants.KeyDataFormatCertPem)
    ctx.verify(xmlsec.tree.find_node(root, xmlsec.constants.NodeSignature))


def policy(xml: Path, reject: bool) -> None:
    """python3-saml's algorithm policy only (`process_signed_elements`), with TAP's check absent."""
    from onelogin.saml2.response import OneLogin_Saml2_Response
    from onelogin.saml2.settings import OneLogin_Saml2_Settings

    settings = OneLogin_Saml2_Settings(
        {
            "strict": True,
            "sp": {
                "entityId": "https://tap.invalid/saml/metadata",
                "assertionConsumerService": {"url": "https://tap.invalid/saml/acs"},
            },
            "idp": {
                "entityId": "https://idp.invalid/metadata",
                "singleSignOnService": {"url": "https://idp.invalid/sso"},
                "x509cert": "",
            },
            "security": {"rejectDeprecatedAlgorithm": reject},
        },
        sp_validation_only=True,
    )
    response = OneLogin_Saml2_Response(settings, base64.b64encode(xml.read_bytes()).decode())
    response.process_signed_elements()


def providers() -> None:
    out = subprocess.run(["openssl", "list", "-providers"], check=True, capture_output=True, text=True).stdout
    print(" ".join(sorted(line.split(":", 1)[1].strip() for line in out.splitlines() if "name:" in line)))


def main(argv: list[str]) -> int:
    op, *args = argv
    if op == "providers":
        providers()
        return 0
    try:
        if op == "keygen":
            keygen(Path(args[0]))
        elif op == "sign":
            sign(Path(args[0]), args[1], args[2], Path(args[3]))
        elif op == "verify":
            verify(Path(args[0]), Path(args[1]))
        elif op == "policy":
            policy(Path(args[0]), args[1] == "1")
        else:
            raise SystemExit(f"unknown operation {op!r}")
    except Exception as exc:  # noqa: BLE001 - the result line names the refusal.
        print(f"refused {type(exc).__name__} {getattr(exc, 'code', '')}".rstrip())
        return 0
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
