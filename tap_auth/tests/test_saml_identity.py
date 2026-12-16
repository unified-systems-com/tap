"""SAML identity, session and lockdown (tap_auth/specs/spec-tap-auth-saml-v0.md).

``req-tap-auth-saml-identity``, ``-session`` and ``-lockdown``, driven through the real flow: a login POST,
the AuthnRequest's ID and RelayState, a Response signed by a synthetic IdP (``tap_auth.tests.saml_idp``),
the ACS, and allauth's finish step. No network: the IdP's metadata is served by a stub of ``requests.get``.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest
from allauth.socialaccount.models import SocialAccount
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group

from tap_auth import saml_metadata
from tap_auth.boot import AuthBootError, apply_saml_links, check_lockdown, providers_allowed_beside
from tap_auth.models import ExternalIdentity, ExternalIdentityStatus
from tap_auth.providers import build_socialaccount_providers
from tap_auth.providers.saml import acs_url
from tap_auth.tests.saml_idp import UID_OID, SyntheticIdp, authn_request, https_client

pytestmark = pytest.mark.django_db

ORIGIN = "https://tap.example.test"
HOST = "tap.example.test"
SP_ENTITY = f"{ORIGIN}/auth/saml/teleport/metadata/"


def _entry(idp: SyntheticIdp, **changes: Any) -> dict[str, Any]:
    return {
        "id": "teleport",
        "type": "saml",
        "display_name": "Teleport",
        "description": "test IdP",
        "auto_provision": False,
        "idp_entity_id": idp.entity_id,
        "idp_metadata_url": "https://idp.example.test/enterprise/saml-idp/metadata",
        "sp_entity_id": SP_ENTITY,
        "want_message_signed": False,
        "subject_attribute": UID_OID,
        "email_attribute": "email",
        **changes,
    }


@pytest.fixture
def idp(settings: Any, monkeypatch: pytest.MonkeyPatch) -> SyntheticIdp:
    return serve_idp(settings, monkeypatch)


def serve_idp(settings: Any, monkeypatch: pytest.MonkeyPatch) -> SyntheticIdp:
    """A synthetic IdP whose metadata ``requests.get`` serves, configured as the ``teleport`` provider."""
    import requests

    synthetic = SyntheticIdp()

    def get(url: str, **kwargs: Any) -> Any:
        class _Response:
            status_code = 200
            is_redirect = False
            content = synthetic.metadata()

        return _Response()

    monkeypatch.setattr(requests, "get", get)
    _configure(settings, _entry(synthetic))
    return synthetic


def _configure(settings: Any, entry: dict[str, Any]) -> None:
    settings.TAP_PASSKEY_ORIGIN = ORIGIN
    settings.ALLOWED_HOSTS = [HOST, "testserver"]
    settings.TAP_AUTH_PROVIDERS = [entry]
    settings.SOCIALACCOUNT_PROVIDERS = build_socialaccount_providers([entry])
    saml_metadata._reset_for_tests()


def _link(
    user: Any, subject: str, idp: SyntheticIdp, *, attribute: str = UID_OID, entity: str | None = None
) -> ExternalIdentity:
    return ExternalIdentity.objects.create(
        provider_id="teleport",
        provider_type="saml",
        subject=subject,
        user=user,
        idp_entity_id=entity if entity is not None else idp.entity_id,
        subject_attribute=attribute,
    )


def _sign_in(client: Any, idp: SyntheticIdp, attributes: dict[str, list[str]], **response_kwargs: Any) -> Any:
    """Login POST, a signed Response to the ACS, then allauth's finish step; returns the finish response."""
    start = client.post("/auth/saml/teleport/login/")
    assert start.status_code == 302, start.content[:300]
    request_id, relay = authn_request(start["Location"])
    posted = client.post(
        "/auth/saml/teleport/acs/",
        {
            "SAMLResponse": idp.response(
                in_response_to=request_id,
                acs_url=acs_url("teleport"),
                audience=SP_ENTITY,
                attributes=attributes,
                **response_kwargs,
            ),
            "RelayState": relay,
        },
    )
    if posted.status_code != 302 or "/acs/finish/" not in posted["Location"]:
        return posted
    return client.get(posted["Location"])


def _signed_in_as(client: Any) -> Any:
    from django.contrib.auth import SESSION_KEY

    pk = client.session.get(SESSION_KEY)
    return get_user_model().objects.filter(pk=pk).first() if pk else None


@pytest.fixture
def ada(django_user_model: Any) -> Any:
    return make_ada(django_user_model)


def make_ada(django_user_model: Any) -> Any:
    return django_user_model.objects.create_user(username="ada", email="ada@example.test", password="x")


# --- identity -----------------------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-auth-saml-identity-3")
def test_a_linked_subject_signs_in_as_the_linked_user(idp: SyntheticIdp, ada: Any) -> None:
    _link(ada, "ada-teleport", idp)
    client = https_client(HOST)
    finished = _sign_in(client, idp, {UID_OID: ["ada-teleport"], "email": ["ada@example.test"]})
    assert finished.status_code == 302, finished.content[:400]
    assert _signed_in_as(client) == ada
    assert SocialAccount.objects.get(provider="teleport", uid="ada-teleport").user == ada


@pytest.mark.spec("req-tap-auth-saml-identity-1")
def test_an_unlinked_subject_creates_nothing_and_is_refused(idp: SyntheticIdp, caplog: Any) -> None:
    caplog.set_level(logging.WARNING, logger="tap_auth")
    users = get_user_model().objects.count()
    finished = _sign_in(https_client(HOST), idp, {UID_OID: ["stranger"], "email": ["stranger@example.test"]})
    assert finished.status_code == 403
    assert b"identity_not_linked" in finished.content or "identity_not_linked" in caplog.text
    assert get_user_model().objects.count() == users
    assert not SocialAccount.objects.filter(uid="stranger").exists()
    assert "stranger" not in caplog.text  # the subject is logged redacted


@pytest.mark.spec("req-tap-auth-saml-identity-4")
def test_an_email_matching_an_existing_user_does_not_link(idp: SyntheticIdp, ada: Any) -> None:
    client = https_client(HOST)
    finished = _sign_in(client, idp, {UID_OID: ["new-subject"], "email": ["ada@example.test"]})
    assert finished.status_code == 403
    assert _signed_in_as(client) is None
    assert not ExternalIdentity.objects.filter(subject="new-subject").exists()


@pytest.mark.spec("req-tap-auth-saml-identity-5")
def test_no_nameid_fallback_when_the_subject_attribute_is_missing(idp: SyntheticIdp, ada: Any, caplog: Any) -> None:
    caplog.set_level(logging.WARNING, logger="tap_auth")
    _link(ada, "ada-teleport", idp)
    client = https_client(HOST)
    finished = _sign_in(client, idp, {"email": ["ada@example.test"]}, name_id="ada-teleport")
    assert finished.status_code == 403
    assert "subject_missing" in caplog.text
    assert _signed_in_as(client) is None


@pytest.mark.spec("req-tap-auth-saml-identity-6")
def test_links_are_bound_to_the_idp_and_the_attribute(idp: SyntheticIdp, ada: Any, settings: Any) -> None:
    link = _link(ada, "ada-teleport", idp, entity="https://old-idp.example.test/metadata")
    assert _sign_in(https_client(HOST), idp, {UID_OID: ["ada-teleport"]}).status_code == 403
    link.idp_entity_id, link.subject_attribute = idp.entity_id, "urn:oid:0.9.2342.19200300.100.1.3"
    link.save()
    assert _sign_in(https_client(HOST), idp, {UID_OID: ["ada-teleport"]}).status_code == 403
    link.subject_attribute = UID_OID
    link.save()
    # A new signing certificate under the same entity ID changes nothing about links.
    rotated = SyntheticIdp(entity_id=idp.entity_id, sso_url=idp.sso_url)
    idp.key, idp.cert_b64, idp.cert_pem = rotated.key, rotated.cert_b64, rotated.cert_pem
    saml_metadata._reset_for_tests()
    client = https_client(HOST)
    assert _sign_in(client, idp, {UID_OID: ["ada-teleport"]}).status_code == 302
    assert _signed_in_as(client) == ada


@pytest.mark.spec("req-tap-auth-saml-identity-6")
def test_boot_warns_of_links_made_under_another_idp(idp: SyntheticIdp, ada: Any, caplog: Any) -> None:
    caplog.set_level(logging.WARNING, logger="tap_auth")
    _link(ada, "ada-teleport", idp, entity="https://old-idp.example.test/metadata")
    echoed: list[str] = []
    apply_saml_links({"providers": [_entry(idp)]}, echo=echoed.append)
    assert "teleport: 1 link(s)" in caplog.text
    assert any("stale link" in line for line in echoed)


@pytest.mark.spec("req-tap-auth-saml-identity-2")
def test_the_record_links_its_first_operator_ready_from_boot(idp: SyntheticIdp) -> None:
    from tap_auth.boot import _declares_admin_path

    entry = _entry(
        idp,
        links=[
            {"subject": "op-teleport", "email": "op@example.test", "roles": ["tap_admin"], "reason": "first operator"}
        ],
    )
    section = {"description": "t", "providers": [entry]}
    assert _declares_admin_path(section)
    apply_saml_links(section, echo=lambda _: None)
    operator = get_user_model().objects.get(email="op@example.test")
    assert operator.groups.filter(name="tap_admin").exists()
    client = https_client(HOST)
    assert _sign_in(client, idp, {UID_OID: ["op-teleport"]}).status_code == 302
    assert _signed_in_as(client) == operator
    apply_saml_links(section, echo=lambda _: None)  # idempotent
    assert ExternalIdentity.objects.filter(subject="op-teleport").count() == 1


@pytest.mark.spec("req-tap-auth-saml-identity-2")
def test_a_record_link_to_a_subject_linked_elsewhere_fails_boot(
    idp: SyntheticIdp, ada: Any, django_user_model: Any
) -> None:
    other = django_user_model.objects.create_user(username="bo", email="bo@example.test", password="x")
    _link(other, "ada-teleport", idp)
    entry = _entry(idp, links=[{"subject": "ada-teleport", "email": "ada@example.test", "roles": [], "reason": "x"}])
    with pytest.raises(AuthBootError, match="already linked"):
        apply_saml_links({"providers": [entry]}, echo=lambda _: None)


# --- session --------------------------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-auth-saml-session-3")
def test_an_inactive_linked_user_is_refused(idp: SyntheticIdp, ada: Any) -> None:
    _link(ada, "ada-teleport", idp)
    ada.is_active = False
    ada.save()
    client = https_client(HOST)
    assert _sign_in(client, idp, {UID_OID: ["ada-teleport"]}).status_code == 403
    assert _signed_in_as(client) is None


@pytest.mark.spec("req-tap-auth-saml-session-1")
def test_a_saml_session_has_taps_own_lifetime(idp: SyntheticIdp, ada: Any, settings: Any) -> None:
    _link(ada, "ada-teleport", idp)
    client = https_client(HOST)
    _sign_in(client, idp, {UID_OID: ["ada-teleport"]})
    assert client.session.get_expiry_age() == settings.SESSION_COOKIE_AGE


@pytest.mark.spec("req-tap-auth-saml-session-2")
def test_logout_redirects_to_the_declared_url(idp: SyntheticIdp, ada: Any, settings: Any) -> None:
    _configure(settings, _entry(idp, logout_redirect_url="/teleport-logout"))
    _link(ada, "ada-teleport", idp)
    client = https_client(HOST)
    _sign_in(client, idp, {UID_OID: ["ada-teleport"]})
    out = client.post("/auth/logout/")
    assert out.status_code == 302 and out["Location"] == "/teleport-logout"
    assert _signed_in_as(client) is None


# --- lockdown -------------------------------------------------------------------------------------------------


def _locked(idp: SyntheticIdp, **section: Any) -> dict[str, Any]:
    google = {"id": "google", "type": "openid_connect", "display_name": "G", "description": "g"}
    return {"description": "t", "only_provider": "teleport", "providers": [_entry(idp), google], **section}


@pytest.mark.spec("req-tap-auth-saml-lockdown-1")
@pytest.mark.parametrize(
    "section",
    [
        pytest.param({"passkeys_enabled": False}, id="password-unstated"),
        pytest.param({"local_password_enabled": False}, id="passkeys-unstated"),
        pytest.param({"local_password_enabled": False, "passkeys_enabled": False}, id="also-allowed-unstated"),
    ],
)
def test_every_other_door_must_be_stated(idp: SyntheticIdp, section: dict[str, Any]) -> None:
    with pytest.raises(AuthBootError):
        check_lockdown(_locked(idp, **section))


@pytest.mark.spec("req-tap-auth-saml-lockdown-1")
def test_only_provider_must_name_a_saml_provider(idp: SyntheticIdp) -> None:
    section = _locked(idp, local_password_enabled=False, passkeys_enabled=False)
    section["providers"][1]["also_allowed"] = False
    check_lockdown(section)
    with pytest.raises(AuthBootError, match="must name a saml provider"):
        check_lockdown({**section, "only_provider": "google"})


@pytest.mark.spec("req-tap-auth-saml-lockdown-2")
def test_other_doors_are_closed(idp: SyntheticIdp, settings: Any) -> None:
    google = {"id": "google", "type": "openid_connect", "also_allowed": False}
    kept = {"id": "kept", "type": "openid_connect", "also_allowed": True}
    allowed = providers_allowed_beside([_entry(idp), google, kept], "teleport")
    assert [p["id"] for p in allowed] == ["teleport", "kept"]
    settings.TAP_PASSKEYS_ENABLED = False
    client = https_client(HOST)
    assert client.get("/auth/passkey/login/").status_code == 404
    assert client.post("/auth/passkey/login/options/").status_code == 404
    assert client.post("/auth/passkey/login/verify/").status_code == 404
    settings.TAP_PASSKEYS_ENABLED = True
    assert client.get("/auth/passkey/login/").status_code == 200


@pytest.mark.spec("req-tap-auth-saml-lockdown-3")
def test_the_login_wall_goes_straight_to_the_idp(idp: SyntheticIdp, settings: Any) -> None:
    settings.LOGIN_URL = "/auth/saml/teleport/login/"
    settings.SOCIALACCOUNT_LOGIN_ON_GET = True
    client = https_client(HOST)
    wall = client.get("/")
    assert wall.status_code == 302 and wall["Location"].startswith("/auth/saml/teleport/login/")
    start = client.get(wall["Location"])
    assert start.status_code == 302 and start["Location"].startswith(idp.sso_url + "?")


# --- the one link command (owner ruling Q181c) ----------------------------------------------------------------


@pytest.fixture
def admin(django_user_model: Any) -> Any:
    user = django_user_model.objects.create_user(username="root-admin", password="x")
    user.groups.add(Group.objects.get(name="tap_admin"))
    return user


@pytest.mark.spec("req-tap-auth-saml-identity-3")
def test_the_command_links_a_saml_subject_with_an_audit_record(
    idp: SyntheticIdp, ada: Any, admin: Any, caplog: Any
) -> None:
    from django.core.management import call_command

    caplog.set_level(logging.WARNING, logger="tap_auth")
    call_command(
        "link_external_identity",
        provider="teleport",
        subject="ada-teleport",
        user_id=ada.pk,
        as_user="root-admin",
        reason="ada joined the team",
    )
    link = ExternalIdentity.objects.get(subject="ada-teleport")
    assert (link.provider_type, link.idp_entity_id, link.subject_attribute) == ("saml", idp.entity_id, UID_OID)
    assert "identity linked: kind=saml provider=teleport" in caplog.text
    assert "actor=root-admin" in caplog.text and "ada joined the team" in caplog.text
    client = https_client(HOST)
    assert _sign_in(client, idp, {UID_OID: ["ada-teleport"]}).status_code == 302
    assert _signed_in_as(client) == ada


@pytest.mark.spec("req-tap-auth-saml-session-2")
def test_unlinking_a_saml_subject_ends_its_sessions(idp: SyntheticIdp, ada: Any, admin: Any) -> None:
    from django.core.management import call_command

    _link(ada, "ada-teleport", idp)
    client = https_client(HOST)
    _sign_in(client, idp, {UID_OID: ["ada-teleport"]})
    assert _signed_in_as(client) == ada
    call_command(
        "unlink_external_identity", provider="teleport", subject="ada-teleport", as_user="root-admin", reason="left"
    )
    assert _signed_in_as(client) is None
    assert ExternalIdentity.objects.get(subject="ada-teleport").status == ExternalIdentityStatus.DEACTIVATED
    assert _sign_in(https_client(HOST), idp, {UID_OID: ["ada-teleport"]}).status_code == 403
