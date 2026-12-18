"""The ``saml`` provider type (tap_auth/specs/spec-tap-auth-saml-v0.md, req-tap-auth-saml-provider).

Synthetic IdP metadata only: the signing certificate is generated at test time, the metadata is served by a
stub of ``requests.get``, and Teleport's documented forms are used where an IdP is named (uid as
``urn:oid:0.9.2342.19200300.100.1.1``, roles as ``urn:oid:1.3.6.1.4.1.5923.1.1.1.1``). No network is used.
"""

from __future__ import annotations

import base64
import datetime
import logging
import time
import zlib
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from django.test import Client

from tap_auth import saml_metadata
from tap_auth.boot import AuthBootError, validate_auth_section
from tap_auth.providers import ProviderConfig, build_socialaccount_providers, get_provider
from tap_auth.providers.base import SelfTestStatus
from tap_auth.providers.saml import SamlProvider, acs_url, advanced_block

pytestmark = pytest.mark.django_db

ORIGIN = "https://tap.example.test"
HOST = "tap.example.test"
IDP_ENTITY = "https://idp.example.test/enterprise/saml-idp/metadata"
METADATA_URL = "https://idp.example.test/enterprise/saml-idp/metadata"
SSO_URL = "https://idp.example.test/enterprise/saml-idp/sso"
UID_OID = "urn:oid:0.9.2342.19200300.100.1.1"
ROLES_OID = "urn:oid:1.3.6.1.4.1.5923.1.1.1.1"

ENTRY: dict[str, Any] = {
    "id": "teleport",
    "type": "saml",
    "display_name": "Teleport",
    "description": "test IdP",
    "auto_provision": False,
    "idp_entity_id": IDP_ENTITY,
    "idp_metadata_url": METADATA_URL,
    "sp_entity_id": f"{ORIGIN}/auth/saml/teleport/metadata/",
    "want_message_signed": False,
    "subject_attribute": UID_OID,
    "email_attribute": "email",
    "email_match": None,
}


def _certificate() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test-idp")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    return base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode()


def _metadata(cert: str, *, entity: str = IDP_ENTITY, sso: str = SSO_URL, prolog: str = "") -> bytes:
    return (
        f'{prolog}<md:EntityDescriptor xmlns:md="urn:oasis:names:tc:SAML:2.0:metadata" entityID="{entity}">'
        '<md:IDPSSODescriptor protocolSupportEnumeration="urn:oasis:names:tc:SAML:2.0:protocol">'
        '<md:KeyDescriptor use="signing"><ds:KeyInfo xmlns:ds="http://www.w3.org/2000/09/xmldsig#">'
        f"<ds:X509Data><ds:X509Certificate>{cert}</ds:X509Certificate></ds:X509Data></ds:KeyInfo></md:KeyDescriptor>"
        '<md:SingleSignOnService Binding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect" '
        f'Location="{sso}"/></md:IDPSSODescriptor></md:EntityDescriptor>'
    ).encode()


class _Idp:
    """A stub of ``requests.get`` serving one metadata document, recording each fetch."""

    def __init__(self) -> None:
        self.cert = _certificate()
        self.document = _metadata(self.cert)
        self.status = 200
        self.chunks: int = 1
        self.chunk_size_seen: int | None = 0
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def get(self, url: str, **kwargs: Any) -> Any:
        self.calls.append((url, kwargs))
        idp = self

        class _Response:
            status_code = idp.status
            is_redirect = 300 <= idp.status < 400

            def __enter__(self) -> Any:
                return self

            def __exit__(self, *exc: object) -> None:
                return None

            def iter_content(self, chunk_size: int | None = 1) -> Any:  # requests' own default
                idp.chunk_size_seen = chunk_size
                size = -(-len(idp.document) // idp.chunks)
                for start in range(0, len(idp.document), size):
                    yield idp.document[start : start + size]

        return _Response()


@pytest.fixture
def idp(monkeypatch: pytest.MonkeyPatch) -> _Idp:
    import requests

    stub = _Idp()
    monkeypatch.setattr(requests, "get", stub.get)
    return stub


@pytest.fixture(autouse=True)
def wired(settings: Any) -> Any:
    settings.TAP_PASSKEY_ORIGIN = ORIGIN
    settings.ALLOWED_HOSTS = [HOST, "localhost", "testserver", f"{HOST}.evil"]
    settings.TAP_AUTH_PROVIDERS = [dict(ENTRY)]
    settings.SOCIALACCOUNT_PROVIDERS = build_socialaccount_providers([dict(ENTRY)])
    saml_metadata._reset_for_tests()
    yield
    saml_metadata._reset_for_tests()


def _config(**changes: Any) -> ProviderConfig:
    return ProviderConfig.from_dict({**ENTRY, **changes})


#: A stated SAML email match (owner ruling Q216a); the field-refusal cases each break one part of it.
_MATCH: dict[str, Any] = {
    "email_attribute": "email",
    "issuer_vouches_for_email": True,
    "allowed_domains": ["example.test"],
    "allowed_emails": [],
}


def _section(*providers: dict[str, Any]) -> dict[str, Any]:
    return {"description": "test", "providers": list(providers)}


# --- provider-1 / -5: declared fields --------------------------------------------------------------------


@pytest.mark.spec("req-tap-auth-saml-provider-1")
@pytest.mark.parametrize(
    "missing",
    [
        "idp_entity_id",
        "idp_metadata_url",
        "sp_entity_id",
        "want_message_signed",
        "subject_attribute",
        "email_attribute",
        "email_match",
        "auto_provision",
    ],
)
def test_every_required_field_is_stated(missing: str) -> None:
    with pytest.raises(AuthBootError):
        validate_auth_section(_section({k: v for k, v in ENTRY.items() if k != missing}))


@pytest.mark.spec("req-tap-auth-saml-provider-1")
@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"idp_metadata_url": "http://idp.example.test/metadata"}, id="http-metadata"),
        pytest.param({"auto_provision": True}, id="auto-provision-true"),
        pytest.param({"want_message_signed": "false"}, id="want-message-signed-string"),
        pytest.param({"allowed_domains": ["example.test"]}, id="oidc-field"),
        pytest.param({"secret": "x"}, id="secret"),
        pytest.param({"email_match": {**_MATCH, "issuer_vouches_for_email": False}}, id="email-match-no-vouch"),
        pytest.param({"email_match": {**_MATCH, "allowed_domains": []}}, id="email-match-no-domain"),
        pytest.param(
            {"email_match": {k: v for k, v in _MATCH.items() if k != "allowed_emails"}}, id="email-match-unstated"
        ),
        pytest.param({"email_match": {**_MATCH, "email_verified_claim": "x"}}, id="email-match-foreign-field"),
    ],
)
def test_the_schema_refuses_unusable_values(change: dict[str, Any]) -> None:
    with pytest.raises(AuthBootError):
        validate_auth_section(_section({**ENTRY, **change}))
    validate_auth_section(_section(dict(ENTRY)))


@pytest.mark.spec("req-tap-auth-saml-provider-1")
@pytest.mark.parametrize(
    "sp",
    [
        f"https://{HOST}.evil/auth/saml/teleport/metadata/",
        f"https://{HOST}@evil.example/auth/saml/teleport/metadata/",
        f"https://{HOST}:8443/auth/saml/teleport/metadata/",
        f"http://{HOST}/auth/saml/teleport/metadata/",
        "https://other.example.test/metadata/",
    ],
)
def test_the_sp_entity_id_must_be_on_the_canonical_origin(sp: str) -> None:
    results = {r.check: r for r in SamlProvider().validate_config(_config(sp_entity_id=sp))}
    assert results["sp_entity_id"].status is SelfTestStatus.FAIL
    ok = {r.check: r for r in SamlProvider().validate_config(_config())}
    assert ok["sp_entity_id"].status is SelfTestStatus.PASS


@pytest.mark.spec("req-tap-auth-saml-provider-5")
def test_group_roles_is_refused_for_saml() -> None:
    entry = {
        **ENTRY,
        "groups_attribute": ROLES_OID,
        "required_groups": ["admins"],
        "group_roles": {"admins": ["tap_admin"]},
    }
    with pytest.raises(AuthBootError):
        validate_auth_section(_section(entry))
    gated = {**ENTRY, "groups_attribute": ROLES_OID, "required_groups": ["admins"]}
    validate_auth_section(_section(gated))
    with pytest.raises(AuthBootError):
        validate_auth_section(_section({**ENTRY, "required_groups": ["admins"]}))  # no groups_attribute


# --- provider-2: settings stated --------------------------------------------------------------------------


@pytest.mark.spec("req-tap-auth-saml-provider-2")
def test_every_allauth_setting_is_stated() -> None:
    app = build_socialaccount_providers([dict(ENTRY)])["saml"]["APPS"][0]
    assert app["provider_id"] == app["client_id"] == "teleport"
    s = app["settings"]
    assert s["attribute_mapping"] == {"uid": UID_OID, "email": "email"}
    assert s["use_nameid_for_email"] is False
    assert s["sp"] == {"entity_id": ENTRY["sp_entity_id"]}
    assert s["advanced"] == advanced_block(False)
    assert s["advanced"]["want_assertion_signed"] is True and s["advanced"]["reject_idp_initiated_sso"] is True
    assert "metadata_url" not in s["idp"]  # allauth's own fetch never runs
    none = build_socialaccount_providers([{**ENTRY, "email_attribute": "none"}])["saml"]["APPS"][0]
    assert none["settings"]["attribute_mapping"] == {"uid": UID_OID}
    assert get_provider("saml").resolve_secrets(_config()) == {}


# --- provider-6: TAP's metadata fetch ---------------------------------------------------------------------


@pytest.mark.spec("req-tap-auth-saml-provider-6")
def test_metadata_is_fetched_without_redirects_bounded_and_cached(idp: _Idp, monkeypatch: pytest.MonkeyPatch) -> None:
    block = saml_metadata.fetch_idp(METADATA_URL, IDP_ENTITY)
    assert (block.entity_id, block.sso_url, block.x509cert) == (IDP_ENTITY, SSO_URL, idp.cert)
    assert idp.calls == [(METADATA_URL, {"timeout": 10, "allow_redirects": False, "stream": True})]
    saml_metadata.fetch_idp(METADATA_URL, IDP_ENTITY)
    assert len(idp.calls) == 1
    later = time.monotonic() + saml_metadata.METADATA_CACHE_SECONDS + 1
    monkeypatch.setattr(time, "monotonic", lambda: later)
    saml_metadata.fetch_idp(METADATA_URL, IDP_ENTITY)
    assert len(idp.calls) == 2


@pytest.mark.spec("req-tap-auth-saml-provider-6")
def test_a_fetch_that_outruns_the_deadline_is_refused(idp: _Idp, monkeypatch: pytest.MonkeyPatch) -> None:
    """The 10 s bound covers the whole download, not only each read (AI review, PR# 2014 - tap)."""
    idp.chunks = 2
    clock = iter([0.0, 6.0, 12.0])
    monkeypatch.setattr(time, "monotonic", lambda: next(clock))
    with pytest.raises(saml_metadata.SamlMetadataUnavailable, match="longer than 10 seconds"):
        saml_metadata._fetch_and_parse(METADATA_URL, IDP_ENTITY)
    # chunk_size=None would make urllib3 read a non-chunked body in one call, past the deadline check.
    assert idp.chunk_size_seen is not None


@pytest.mark.spec("req-tap-auth-saml-provider-6")
@pytest.mark.parametrize(
    ("setup", "url"),
    [
        pytest.param(lambda i: None, "http://idp.example.test/metadata", id="http-url"),
        pytest.param(lambda i: setattr(i, "status", 302), METADATA_URL, id="redirect"),
        pytest.param(lambda i: setattr(i, "status", 500), METADATA_URL, id="server-error"),
        pytest.param(
            lambda i: setattr(i, "document", _metadata(i.cert, prolog='<!DOCTYPE x [<!ENTITY e "y">]>')),
            METADATA_URL,
            id="dtd",
        ),
        pytest.param(
            lambda i: setattr(i, "document", _metadata(i.cert, sso="http://idp.example.test/sso")),
            METADATA_URL,
            id="http-sso",
        ),
        pytest.param(
            lambda i: setattr(i, "document", _metadata(i.cert, sso="https://[idp.example.test/sso")),
            METADATA_URL,
            id="unparseable-sso",
        ),
        pytest.param(
            lambda i: setattr(i, "document", _metadata(i.cert, entity="https://other/")),
            METADATA_URL,
            id="other-entity",
        ),
        pytest.param(lambda i: setattr(i, "document", _metadata("")), METADATA_URL, id="no-certificate"),
        pytest.param(lambda i: setattr(i, "document", _metadata("not*base64")), METADATA_URL, id="cert-not-base64"),
        pytest.param(
            lambda i: setattr(i, "document", _metadata(base64.b64encode(b"not a certificate").decode())),
            METADATA_URL,
            id="cert-not-x509",
        ),
    ],
)
def test_unacceptable_metadata_is_refused(idp: _Idp, setup: Any, url: str) -> None:
    setup(idp)
    with pytest.raises(saml_metadata.SamlMetadataUnavailable):
        saml_metadata.fetch_idp(url, IDP_ENTITY)
    if url.startswith("http://"):
        assert idp.calls == []  # refused before any request


@pytest.mark.spec("req-tap-auth-saml-provider-6")
def test_the_live_self_test_reports_the_entity_and_fingerprint(idp: _Idp) -> None:
    results = {r.check: r for r in SamlProvider().self_test(_config(), {}, live=True)}
    assert results["metadata"].status is SelfTestStatus.PASS
    assert IDP_ENTITY in results["metadata"].message and "sha256" in results["metadata"].message


# --- provider-3 / -7: the routes on the canonical origin --------------------------------------------------


class _SchemeClient(Client):
    """A test client whose requests are https unless told otherwise (``secure`` is a per-request argument)."""

    def __init__(self, *, secure: bool, **defaults: Any) -> None:
        super().__init__(**defaults)
        self._secure = secure

    def get(self, *args: Any, **kwargs: Any) -> Any:
        kwargs.setdefault("secure", self._secure)
        return super().get(*args, **kwargs)

    def post(self, *args: Any, **kwargs: Any) -> Any:
        kwargs.setdefault("secure", self._secure)
        return super().post(*args, **kwargs)


def _client(host: str = HOST, *, secure: bool = True) -> Client:
    return _SchemeClient(secure=secure, HTTP_HOST=host)


def _authn_request(location: str) -> str:
    query = parse_qs(urlsplit(location).query)
    return zlib.decompress(base64.b64decode(query["SAMLRequest"][0]), -15).decode()


@pytest.mark.spec("req-tap-auth-saml-provider-7")
def test_on_the_canonical_origin_the_request_and_metadata_name_the_canonical_acs(idp: _Idp) -> None:
    response = _client().post("/auth/saml/teleport/login/")
    assert response.status_code == 302, response.content[:300]
    assert response["Location"].startswith(SSO_URL + "?")
    request = _authn_request(response["Location"])
    assert f'AssertionConsumerServiceURL="{acs_url("teleport")}"' in request
    assert acs_url("teleport") == f"{ORIGIN}/auth/saml/teleport/acs/"
    metadata = _client().get("/auth/saml/teleport/metadata/")
    assert metadata.status_code == 200
    assert f'Location="{acs_url("teleport")}"' in metadata.content.decode()
    assert f'entityID="{ENTRY["sp_entity_id"]}"' in metadata.content.decode()


@pytest.mark.spec("req-tap-auth-saml-provider-7")
@pytest.mark.parametrize(
    ("host", "secure"),
    [
        pytest.param(f"{HOST}:8443", True, id="other-port"),
        pytest.param(f"{HOST}.evil", True, id="longer-name"),
        pytest.param("testserver", True, id="other-host"),
        pytest.param(HOST, False, id="not-https"),
    ],
)
@pytest.mark.parametrize("route", ["login/", "acs/", "acs/finish/", "metadata/"])
def test_a_saml_request_off_the_canonical_origin_is_refused(idp: _Idp, host: str, secure: bool, route: str) -> None:
    response = _client(host, secure=secure).post(f"/auth/saml/teleport/{route}")
    assert response.status_code == 400
    assert idp.calls == []


@pytest.mark.spec("req-tap-auth-saml-provider-7")
def test_a_userinfo_host_is_refused(idp: _Idp) -> None:
    from django.test import RequestFactory

    from tap_auth.saml_gate import SamlGateMiddleware

    request = RequestFactory().post("/auth/saml/teleport/login/", HTTP_HOST=f"{HOST}@evil.example", secure=True)
    response = SamlGateMiddleware(lambda r: pytest.fail("reached the view"))(request)
    assert response.status_code == 400


@pytest.mark.spec("req-tap-auth-saml-provider-7")
@pytest.mark.parametrize("bad_host", ["[::1", f"{HOST}:notaport"])
def test_an_unparseable_host_is_refused_not_an_error(idp: _Idp, bad_host: str) -> None:
    """A Host header urlsplit cannot parse is a 400, never a 500 (AI review, PR# 2014 - tap)."""
    from django.test import RequestFactory

    from tap_auth.saml_gate import SamlGateMiddleware

    request = RequestFactory().post("/auth/saml/teleport/login/", HTTP_HOST=bad_host, secure=True)
    response = SamlGateMiddleware(lambda r: pytest.fail("reached the view"))(request)
    assert response.status_code == 400


@pytest.mark.spec("req-tap-auth-saml-provider-4")
def test_without_a_saml_provider_the_gate_parses_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """No saml provider, no SAML app: an ACS-shaped POST falls through untouched (AI review, PR# 2014 - tap)."""
    from django.apps import apps
    from django.http import HttpResponse
    from django.test import RequestFactory

    from tap_auth import saml_gate
    from tap_auth.installed import SAML_APP

    real = apps.is_installed
    monkeypatch.setattr(apps, "is_installed", lambda name: False if name == SAML_APP else real(name))
    monkeypatch.setattr(saml_gate, "_algorithm_refusal", lambda *a: pytest.fail("parsed a Response"))
    request = RequestFactory().post(
        "/auth/saml/teleport/acs/", {"SAMLResponse": "PHI+"}, HTTP_HOST="elsewhere.example", secure=True
    )
    response = saml_gate.SamlGateMiddleware(lambda r: HttpResponse(status=404))(request)
    assert response.status_code == 404


@pytest.mark.spec("req-tap-auth-saml-provider-3")
def test_a_metadata_failure_is_the_sign_in_unavailable_page(idp: _Idp, caplog: Any) -> None:
    caplog.set_level(logging.WARNING, logger="tap_auth")
    idp.status = 500
    response = _client().post("/auth/saml/teleport/login/")
    assert response.status_code == 503
    assert "teleport" in caplog.text and "HTTP 500" in caplog.text


# --- provider-4: enumerated routes ------------------------------------------------------------------------


@pytest.mark.spec("req-tap-auth-saml-provider-4")
def test_only_the_named_saml_routes_serve_and_single_logout_is_closed(idp: _Idp) -> None:
    from django.urls import reverse

    from tap_auth.allauth_surface import CLOSED, SERVE, provider_dispositions

    rules = provider_dispositions()
    assert {
        name: rules[name].verdict for name in ("saml_login", "saml_acs", "saml_finish_acs", "saml_metadata", "saml_sls")
    } == {
        "saml_login": SERVE,
        "saml_acs": SERVE,
        "saml_finish_acs": SERVE,
        "saml_metadata": SERVE,
        "saml_sls": CLOSED,
    }
    assert _client().get(reverse("saml_sls", args=["teleport"])).status_code == 403


@pytest.mark.spec("req-tap-auth-saml-provider-4")
def test_the_saml_app_is_installed_only_where_a_saml_provider_is_named() -> None:
    from tap_auth.installed import saml_providers_needing_xmlsec

    assert saml_providers_needing_xmlsec([dict(ENTRY), {"id": "g", "type": "openid_connect"}]) == ["teleport"]
    assert saml_providers_needing_xmlsec([{"id": "g", "type": "openid_connect"}]) == []
    assert saml_providers_needing_xmlsec(None) == []


# --- dependency-4: fail loud where xmlsec cannot import ---------------------------------------------------


@pytest.mark.spec("req-tap-auth-saml-dependency-4")
def test_a_saml_provider_on_an_image_without_xmlsec_stops_naming_the_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    from django.core.exceptions import ImproperlyConfigured

    from tap_auth.installed import saml_providers_needing_xmlsec

    real = builtins.__import__

    def no_xmlsec(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "xmlsec":
            raise ImportError("no xmlsec")
        return real(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_xmlsec)
    with pytest.raises(ImproperlyConfigured, match=r"\['teleport'\].*ImportError"):
        saml_providers_needing_xmlsec([dict(ENTRY)])
    assert saml_providers_needing_xmlsec([{"id": "g", "type": "openid_connect"}]) == []
    check = {r.check: r for r in SamlProvider().self_test(_config(), {}, live=False)}["xmlsec"]
    assert check.status is SelfTestStatus.FAIL and "teleport" in check.message


# --- dependency-7: TAP's algorithm check runs before python3-saml -----------------------------------------


@pytest.mark.spec("req-tap-auth-saml-dependency-7")
def test_the_acs_refuses_a_weak_algorithm_before_python3_saml_runs(idp: _Idp, monkeypatch: pytest.MonkeyPatch) -> None:
    from allauth.socialaccount.providers.saml import views

    def never(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("python3-saml was reached")

    monkeypatch.setattr(views, "build_auth", never)
    ds = "http://www.w3.org/2000/09/xmldsig#"
    document = (
        f'<samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" xmlns:ds="{ds}" ID="_r">'
        f'<ds:Signature><ds:SignedInfo><ds:SignatureMethod Algorithm="{ds}rsa-sha1"/>'
        f'<ds:Reference URI="#_r"><ds:DigestMethod Algorithm="{ds}sha1"/></ds:Reference></ds:SignedInfo></ds:Signature>'
        "</samlp:Response>"
    ).encode()
    response = _client().post("/auth/saml/teleport/acs/", {"SAMLResponse": base64.b64encode(document).decode()})
    assert response.status_code == 400
    assert b"signature_algorithm_refused" in response.content
