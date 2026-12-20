"""A synthetic SAML IdP for tests: a key made at test time, its metadata, and real signed Responses.

Nothing here comes from a real IdP (tap_auth/specs/spec-tap-auth-saml-v0.md: a real assertion never enters a
fixture). The default attribute names are Teleport's documented ones (``uid`` as
``urn:oid:0.9.2342.19200300.100.1.1``, roles as ``urn:oid:1.3.6.1.4.1.5923.1.1.1.1``, NameFormat ``uri``).
Signing goes through xmlsec with RSA-SHA256 and SHA-256, which FIPS allows.
"""

from __future__ import annotations

import base64
import datetime
import uuid
import zlib
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

UID_OID = "urn:oid:0.9.2342.19200300.100.1.1"
ROLES_OID = "urn:oid:1.3.6.1.4.1.5923.1.1.1.1"
URI_FORMAT = "urn:oasis:names:tc:SAML:2.0:attrname-format:uri"
BEARER = "urn:oasis:names:tc:SAML:2.0:cm:bearer"
_SAMLP = "urn:oasis:names:tc:SAML:2.0:protocol"
_SAML = "urn:oasis:names:tc:SAML:2.0:assertion"


def instant(delta_seconds: int = 0) -> str:
    """An ISO-8601 UTC instant `delta_seconds` from now, in the form SAML uses."""
    moment = datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=delta_seconds)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class SyntheticIdp:
    """One IdP: entity ID, SSO URL, and a signing key and certificate generated at construction."""

    entity_id: str = "https://idp.example.test/enterprise/saml-idp/metadata"
    sso_url: str = "https://idp.example.test/enterprise/saml-idp/sso"
    key: Any = field(init=False)
    cert_b64: str = field(init=False)
    cert_pem: bytes = field(init=False)

    def __post_init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic-idp")])
        now = datetime.datetime.now(datetime.UTC)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(self.key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=1))
            .sign(self.key, hashes.SHA256())
        )
        self.cert_b64 = base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode()
        self.cert_pem = cert.public_bytes(serialization.Encoding.PEM)

    def metadata(self) -> bytes:
        return (
            f'<md:EntityDescriptor xmlns:md="urn:oasis:names:tc:SAML:2.0:metadata" entityID="{self.entity_id}">'
            '<md:IDPSSODescriptor protocolSupportEnumeration="urn:oasis:names:tc:SAML:2.0:protocol">'
            '<md:KeyDescriptor use="signing"><ds:KeyInfo xmlns:ds="http://www.w3.org/2000/09/xmldsig#">'
            f"<ds:X509Data><ds:X509Certificate>{self.cert_b64}</ds:X509Certificate></ds:X509Data></ds:KeyInfo>"
            '</md:KeyDescriptor><md:SingleSignOnService Binding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect" '
            f'Location="{self.sso_url}"/></md:IDPSSODescriptor></md:EntityDescriptor>'
        ).encode()

    def response(
        self,
        *,
        in_response_to: str,
        acs_url: str,
        audience: str | None,
        attributes: dict[str, list[str]],
        name_id: str = "nameid-value",
        sign_assertion: bool = True,
        sign_response: bool = False,
        lifetime_seconds: int = 300,
        confirmations: list[dict[str, str | None]] | None = None,
        outer_in_response_to: str | None = "",
    ) -> str:
        """A base64 SAML Response answering ``in_response_to``, signed as asked, attributes in ``uri`` form.

        ``audience=None`` leaves out the AudienceRestriction. ``confirmations`` replaces the one well-formed
        bearer confirmation: each dict gives ``Method`` and the ``SubjectConfirmationData`` attributes, and a
        ``None`` value leaves that attribute out. ``outer_in_response_to`` sets the Response's own
        ``InResponseTo``: ``""`` (default) copies ``in_response_to``, ``None`` leaves it out."""
        import lxml.etree as etree
        import xmlsec

        response_id, assertion_id = f"_r{uuid.uuid4().hex}", f"_a{uuid.uuid4().hex}"
        attrs = "".join(
            f'<saml:Attribute Name="{name}" NameFormat="{URI_FORMAT}">'
            + "".join(f"<saml:AttributeValue>{value}</saml:AttributeValue>" for value in values)
            + "</saml:Attribute>"
            for name, values in attributes.items()
        )
        if confirmations is None:
            confirmations = [
                {
                    "Method": BEARER,
                    "NotOnOrAfter": instant(lifetime_seconds),
                    "Recipient": acs_url,
                    "InResponseTo": in_response_to,
                }
            ]
        subject_confirmations = "".join(
            "<saml:SubjectConfirmation"
            + (f' Method="{c["Method"]}"' if c.get("Method") else "")
            + "><saml:SubjectConfirmationData "
            + " ".join(f'{k}="{v}"' for k, v in c.items() if k != "Method" and v is not None)
            + "/></saml:SubjectConfirmation>"
            for c in confirmations
        )
        outer = in_response_to if outer_in_response_to == "" else outer_in_response_to
        outer_attr = f' InResponseTo="{outer}"' if outer else ""
        restriction = (
            f"<saml:AudienceRestriction><saml:Audience>{audience}</saml:Audience></saml:AudienceRestriction>"
            if audience is not None
            else ""
        )
        xml = (
            f'<samlp:Response xmlns:samlp="{_SAMLP}" xmlns:saml="{_SAML}" ID="{response_id}" Version="2.0" '
            f'IssueInstant="{instant()}" Destination="{acs_url}"{outer_attr}>'
            f"<saml:Issuer>{self.entity_id}</saml:Issuer>"
            '<samlp:Status><samlp:StatusCode Value="urn:oasis:names:tc:SAML:2.0:status:Success"/></samlp:Status>'
            f'<saml:Assertion ID="{assertion_id}" Version="2.0" IssueInstant="{instant()}">'
            f"<saml:Issuer>{self.entity_id}</saml:Issuer>"
            f"<saml:Subject><saml:NameID>{name_id}</saml:NameID>{subject_confirmations}</saml:Subject>"
            f'<saml:Conditions NotBefore="{instant(-5)}" NotOnOrAfter="{instant(lifetime_seconds)}">'
            f"{restriction}</saml:Conditions>"
            f'<saml:AuthnStatement AuthnInstant="{instant()}" SessionIndex="{assertion_id}"><saml:AuthnContext>'
            "<saml:AuthnContextClassRef>urn:oasis:names:tc:SAML:2.0:ac:classes:unspecified</saml:AuthnContextClassRef>"
            "</saml:AuthnContext></saml:AuthnStatement>"
            f"<saml:AttributeStatement>{attrs}</saml:AttributeStatement>"
            "</saml:Assertion></samlp:Response>"
        )
        root = etree.fromstring(xml.encode())
        xmlsec.tree.add_ids(root, ["ID"])
        assertion = root.find(f"{{{_SAML}}}Assertion")
        if sign_assertion:
            self._sign(assertion, assertion_id, position=1)
        if sign_response:
            self._sign(root, response_id, position=1)
        return base64.b64encode(etree.tostring(root)).decode()

    def _sign(self, element: Any, element_id: str, *, position: int) -> None:
        import xmlsec

        signature = xmlsec.template.create(
            element, xmlsec.constants.TransformExclC14N, xmlsec.constants.TransformRsaSha256
        )
        element.insert(position, signature)
        ref = xmlsec.template.add_reference(signature, xmlsec.constants.TransformSha256, uri=f"#{element_id}")
        xmlsec.template.add_transform(ref, xmlsec.constants.TransformEnveloped)
        xmlsec.template.add_transform(ref, xmlsec.constants.TransformExclC14N)
        xmlsec.template.add_x509_data(xmlsec.template.ensure_key_info(signature))
        ctx = xmlsec.SignatureContext()
        pem = self.key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        ctx.key = xmlsec.Key.from_memory(pem, xmlsec.constants.KeyDataFormatPem)
        ctx.key.load_cert_from_memory(self.cert_pem, xmlsec.constants.KeyDataFormatPem)
        ctx.sign(signature)


def authn_request(location: str) -> tuple[str, str]:
    """The AuthnRequest ``ID`` and the ``RelayState`` from a redirect to the IdP's SSO URL."""
    import lxml.etree as etree

    query = parse_qs(urlsplit(location).query)
    request = etree.fromstring(zlib.decompress(base64.b64decode(query["SAMLRequest"][0]), -15))
    return request.get("ID"), query.get("RelayState", [""])[0]


def https_client(host: str, *, secure: bool = True) -> Any:
    """A Django test client on ``host`` whose requests are https unless told otherwise.

    ``Client`` takes ``secure`` per request, not at construction, and ``get``/``post`` pass ``secure=False``
    down explicitly, so both are overridden."""
    from django.test import Client

    class _SchemeClient(Client):
        def get(self, *args: Any, **kwargs: Any) -> Any:
            kwargs.setdefault("secure", secure)
            return super().get(*args, **kwargs)

        def post(self, *args: Any, **kwargs: Any) -> Any:
            kwargs.setdefault("secure", secure)
            return super().post(*args, **kwargs)

    return _SchemeClient(HTTP_HOST=host)
