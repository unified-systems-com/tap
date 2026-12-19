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
from tap_auth.boot import AuthBootError, apply_saml_links, check_lockdown, providers_allowed_beside, serving_section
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
        "email_match": None,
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

            def __enter__(self) -> Any:
                return self

            def __exit__(self, *exc: object) -> None:
                return None

            def iter_content(self, chunk_size: int | None = 1) -> Any:  # streamed since PR# 2014 - tap
                yield synthetic.metadata()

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


# --- email auto-join (owner rulings Q184, Q216) ---------------------------------------------------------------

_MATCH: dict[str, Any] = {
    "email_attribute": "email",
    "issuer_vouches_for_email": True,
    "allowed_domains": ["example.test"],
    "allowed_emails": [],
}


def _with_match(settings: Any, idp: SyntheticIdp, **match: Any) -> None:
    _configure(settings, _entry(idp, email_match={**_MATCH, **match}))


@pytest.mark.spec("req-tap-auth-saml-identity-7")
def test_the_first_email_join_writes_an_audited_link_used_from_then_on(
    idp: SyntheticIdp, ada: Any, settings: Any, caplog: Any
) -> None:
    caplog.set_level(logging.WARNING, logger="tap_auth")
    _with_match(settings, idp)
    users = get_user_model().objects.count()
    client = https_client(HOST)
    assert _sign_in(client, idp, {UID_OID: ["ada-teleport"], "email": ["ADA@example.test"]}).status_code == 302
    assert _signed_in_as(client) == ada
    link = ExternalIdentity.objects.get(provider_id="teleport", subject="ada-teleport")
    assert link.user == ada and link.status == ExternalIdentityStatus.ACTIVE
    assert (link.provider_type, link.idp_entity_id, link.subject_attribute) == ("saml", idp.entity_id, UID_OID)
    assert "[e3a3]" in caplog.text and "reason='email_match'" in caplog.text
    assert get_user_model().objects.count() == users, "no user is ever created"
    # From now on the link alone: the email is not read again.
    ada.email = "ada@elsewhere.test"
    ada.save(update_fields=["email"])
    again = https_client(HOST)
    assert _sign_in(again, idp, {UID_OID: ["ada-teleport"], "email": ["other@nowhere.test"]}).status_code == 302
    assert _signed_in_as(again) == ada
    assert ExternalIdentity.objects.filter(subject="ada-teleport").count() == 1


@pytest.mark.spec("req-tap-auth-saml-identity-7")
@pytest.mark.parametrize(
    "attributes,match",
    [
        pytest.param({"email": ["ada@other.test"]}, {}, id="domain-outside"),
        pytest.param({"email": ["ada@example.test"]}, {"allowed_emails": ["bob@example.test"]}, id="email-outside"),
        pytest.param({}, {}, id="attribute-absent"),
        pytest.param({"email": ["ada@example.test", "bob@example.test"]}, {}, id="two-values"),
        pytest.param({"mail": ["ada@example.test"]}, {}, id="another-attribute"),
    ],
)
def test_an_email_outside_the_rule_joins_no_one(
    idp: SyntheticIdp, ada: Any, settings: Any, attributes: dict[str, list[str]], match: dict[str, Any]
) -> None:
    _with_match(settings, idp, **match)
    client = https_client(HOST)
    assert _sign_in(client, idp, {UID_OID: ["ada-teleport"], **attributes}).status_code == 403
    assert _signed_in_as(client) is None
    assert not ExternalIdentity.objects.filter(subject="ada-teleport").exists()


@pytest.mark.spec("req-tap-auth-saml-identity-7")
def test_a_shared_email_joins_no_one(idp: SyntheticIdp, ada: Any, settings: Any, django_user_model: Any) -> None:
    django_user_model.objects.create_user(username="ada2", email="ada@example.test", password="x")
    _with_match(settings, idp)
    assert (
        _sign_in(https_client(HOST), idp, {UID_OID: ["ada-teleport"], "email": ["ada@example.test"]}).status_code == 403
    )
    assert not ExternalIdentity.objects.filter(subject="ada-teleport").exists()


@pytest.mark.spec("req-tap-auth-saml-identity-8")
def test_an_unlinked_subject_is_never_re_joined_by_email(idp: SyntheticIdp, ada: Any, settings: Any) -> None:
    _with_match(settings, idp)
    link = _link(ada, "ada-teleport", idp)
    link.status = ExternalIdentityStatus.DEACTIVATED
    link.save(update_fields=["status"])
    client = https_client(HOST)
    assert _sign_in(client, idp, {UID_OID: ["ada-teleport"], "email": ["ada@example.test"]}).status_code == 403
    assert _signed_in_as(client) is None
    link.refresh_from_db()
    assert link.status == ExternalIdentityStatus.DEACTIVATED


@pytest.mark.spec("req-tap-auth-saml-identity-8")
def test_an_explicit_link_wins_over_a_matching_email(
    idp: SyntheticIdp, ada: Any, settings: Any, django_user_model: Any
) -> None:
    bob = django_user_model.objects.create_user(username="bob", email="bob@example.test", password="x")
    _with_match(settings, idp)
    _link(bob, "ada-teleport", idp)
    client = https_client(HOST)
    assert _sign_in(client, idp, {UID_OID: ["ada-teleport"], "email": ["ada@example.test"]}).status_code == 302
    assert _signed_in_as(client) == bob


@pytest.mark.spec("req-tap-auth-saml-identity-9")
def test_every_type_declares_a_link_contract_and_email_login_stays_off(settings: Any) -> None:
    import json
    from pathlib import Path

    from tap_auth.identity_links import CONTRACTS, LinkError, contract_for

    schema = json.loads((Path(__file__).resolve().parents[1] / "schemas" / "auth-boot-section.schema.json").read_text())
    provider_types = set(schema["properties"]["providers"]["items"]["properties"]["type"]["enum"])
    assert provider_types | {"idp_jwt"} == set(CONTRACTS)
    assert {kind for kind, c in CONTRACTS.items() if c.email_auto_join} == {"saml", "idp_jwt"}
    assert {CONTRACTS["openid_connect"].sign_up, CONTRACTS["github_oauth"].sign_up} == {"auto_provision"}
    with pytest.raises(LinkError, match="declares no link contract"):
        contract_for("ldap")
    assert settings.SOCIALACCOUNT_EMAIL_AUTHENTICATION is False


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


def _record(idp: SyntheticIdp, subject: str, email: str) -> dict[str, Any]:
    entry = _entry(idp, links=[{"subject": subject, "email": email, "roles": ["tap_admin"], "reason": "x"}])
    return {"providers": [entry]}


@pytest.mark.spec("req-tap-auth-saml-identity-2")
def test_a_record_link_whose_email_is_not_unique_fails_boot(idp: SyntheticIdp, django_user_model: Any) -> None:
    """Never the oldest of several (AI review, PR# 2016 - tap)."""
    django_user_model.objects.create_user(username="a1", email="dup@example.test", password="x")
    django_user_model.objects.create_user(username="a2", email="DUP@example.test", password="x")
    with pytest.raises(AuthBootError, match="not unique"):
        apply_saml_links(_record(idp, "dup-teleport", "dup@example.test"), echo=lambda _: None)
    assert not ExternalIdentity.objects.filter(subject="dup-teleport").exists()


@pytest.mark.spec("req-tap-auth-saml-identity-2")
def test_a_record_email_matching_nobody_does_not_keep_the_linked_user(idp: SyntheticIdp, ada: Any) -> None:
    """The record's roles never go to a user it does not name (AI review, PR# 2016 - tap)."""
    _link(ada, "ada-teleport", idp)
    with pytest.raises(AuthBootError, match="already linked"):
        apply_saml_links(_record(idp, "ada-teleport", "someone-new@example.test"), echo=lambda _: None)
    assert not ada.groups.filter(name="tap_admin").exists()


@pytest.mark.spec("req-tap-auth-saml-identity-2")
def test_a_record_link_to_an_inactive_user_fails_boot(idp: SyntheticIdp, ada: Any) -> None:
    """An inactive user is no admin path and gets no grants (AI review, PR# 2015 - tap)."""
    ada.is_active = False
    ada.save(update_fields=["is_active"])
    with pytest.raises(AuthBootError, match="inactive TAP user"):
        apply_saml_links(_record(idp, "ada-teleport", ada.email), echo=lambda _: None)
    assert not ada.groups.filter(name="tap_admin").exists()


@pytest.mark.spec("req-tap-auth-saml-identity-2")
def test_a_record_link_does_not_take_over_another_types_row(idp: SyntheticIdp, ada: Any) -> None:
    """A reused provider id's leftover row of another type is refused, never converted (AI review, PR# 2016 - tap)."""
    ExternalIdentity.objects.create(
        provider_id="teleport",
        provider_type="openid_connect",
        subject="ada-teleport",
        user=ada,
        status=ExternalIdentityStatus.DEACTIVATED,
    )
    with pytest.raises(AuthBootError, match="'openid_connect' identity"):
        apply_saml_links(_record(idp, "ada-teleport", ada.email), echo=lambda _: None)
    row = ExternalIdentity.objects.get(subject="ada-teleport")
    assert (row.provider_type, row.status) == ("openid_connect", ExternalIdentityStatus.DEACTIVATED)
    assert not ada.groups.filter(name="tap_admin").exists()


@pytest.mark.spec("req-tap-auth-saml-identity-6")
def test_a_record_link_does_not_rebind_an_active_link_under_another_idp(idp: SyntheticIdp, ada: Any) -> None:
    """Not replaced: the operator unlinks it, then relinks with the command (AI review, PR# 2016 - tap; Q234b)."""
    old = "https://old-idp.example.test/metadata"
    _link(ada, "ada-teleport", idp, entity=old)
    with pytest.raises(AuthBootError, match="another IdP entity ID"):
        apply_saml_links(_record(idp, "ada-teleport", ada.email), echo=lambda _: None)
    assert ExternalIdentity.objects.get(subject="ada-teleport").idp_entity_id == old
    ExternalIdentity.objects.filter(subject="ada-teleport").update(status=ExternalIdentityStatus.DEACTIVATED)
    apply_saml_links(_record(idp, "ada-teleport", ada.email), echo=lambda _: None)
    assert ExternalIdentity.objects.get(subject="ada-teleport").status == ExternalIdentityStatus.DEACTIVATED


@pytest.mark.spec("req-tap-auth-saml-identity-10")
def test_boot_never_relinks_a_subject_an_operator_unlinked(
    idp: SyntheticIdp, ada: Any, admin: Any, caplog: Any
) -> None:
    """Owner ruling Q234b: the record's link is skipped with a warning; only the command relinks."""
    from django.core.management import call_command

    apply_saml_links(_record(idp, "ada-teleport", ada.email), echo=lambda _: None)
    assert ada.groups.filter(name="tap_admin").exists()
    call_command(
        "unlink_external_identity", provider="teleport", subject="ada-teleport", as_user="root-admin", reason="left"
    )
    ada.groups.remove(Group.objects.get(name="tap_admin"))
    echoed: list[str] = []
    apply_saml_links(_record(idp, "ada-teleport", ada.email), echo=echoed.append)
    assert ExternalIdentity.objects.get(subject="ada-teleport").status == ExternalIdentityStatus.DEACTIVATED
    assert not ada.groups.filter(name="tap_admin").exists()
    assert any("not relinked" in line for line in echoed)
    assert "[996e]" in caplog.text
    assert _sign_in(https_client(HOST), idp, {UID_OID: ["ada-teleport"]}).status_code != 302
    call_command(
        "link_external_identity",
        provider="teleport",
        subject="ada-teleport",
        user_id=ada.pk,
        as_user="root-admin",
        reason="back",
    )
    assert ExternalIdentity.objects.get(subject="ada-teleport").status == ExternalIdentityStatus.ACTIVE


@pytest.mark.spec("req-tap-auth-saml-identity-11")
@pytest.mark.parametrize("subject", ["", " ", " ada-teleport", "ada-teleport ", "ada-teleport\n"])
def test_a_record_subject_must_be_exact(idp: SyntheticIdp, subject: str) -> None:
    """Owner ruling Q237b: the login path trims the asserted value, so a padded record subject never signs in."""
    from tap_auth.boot import validate_auth_section

    good = {"description": "t", "providers": [_entry(idp, links=[_record_link("ada-teleport")])]}
    validate_auth_section(good)
    bad = {"description": "t", "providers": [_entry(idp, links=[_record_link(subject)])]}
    with pytest.raises(AuthBootError, match="subject"):
        validate_auth_section(bad)


def _record_link(subject: str) -> dict[str, Any]:
    return {"subject": subject, "email": "ada@example.test", "roles": [], "reason": "x"}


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


@pytest.mark.spec("req-tap-auth-saml-session-2")
@pytest.mark.parametrize("target", ["//evil.example/", "/\\evil.example/"])
def test_a_protocol_relative_logout_url_is_not_followed(
    idp: SyntheticIdp, ada: Any, settings: Any, target: str
) -> None:
    """The env override skips the schema's pattern, so the adapter refuses it too (AI review, PR# 2016 - tap)."""
    _configure(settings, _entry(idp, logout_redirect_url=target))
    _link(ada, "ada-teleport", idp)
    client = https_client(HOST)
    _sign_in(client, idp, {UID_OID: ["ada-teleport"]})
    out = client.post("/auth/logout/")
    assert out.status_code == 302 and out["Location"] != target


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
    settings.TAP_AUTH_ONLY_PROVIDER = "teleport"
    settings.TAP_PASSKEYS_ENABLED = False
    settings.TAP_LOCAL_PASSWORD_ENABLED = True
    client = https_client(HOST)
    assert client.post("/auth/passkey/login/options/").status_code == 404
    assert client.post("/auth/passkey/login/verify/").status_code == 404
    # Enrollment's verify signs the person in: with passkeys off it is a closed door too (AI review, PR# 2016 - tap).
    assert client.get("/auth/enroll/0123456789abcdef/").status_code == 404
    assert client.post("/auth/enroll/0123456789abcdef/options/").status_code == 404
    assert client.post("/auth/enroll/0123456789abcdef/verify/").status_code == 404
    page = client.get("/auth/passkey/login/")
    assert page.status_code == 200, "the wall's page serves: it carries the one SAML button (Q183b)"
    html = page.content.decode()
    assert 'id="login-btn"' not in html and "navigator.credentials" not in html, "no passkey control"
    assert "/auth/login/" not in html, "no password link under only_provider, even with the password allowed"
    settings.TAP_AUTH_ONLY_PROVIDER = None
    settings.TAP_PASSKEYS_ENABLED = True
    assert 'id="login-btn"' in client.get("/auth/passkey/login/").content.decode()
    # Control: with passkeys on, the same enrollment requests reach the view (not the guard's 404).
    assert client.post("/auth/enroll/0123456789abcdef/options/").status_code != 404


@pytest.mark.spec("req-tap-auth-saml-lockdown-2")
def test_an_excluded_provider_links_nobody_and_is_no_admin_path(idp: SyntheticIdp) -> None:
    """Boot acts only on serving providers (AI review, PR# 2015 - tap)."""
    from tap_auth.boot import _declares_admin_path

    admin = [{"subject": "x-sub", "email": "x@example.test", "roles": ["tap_admin"], "reason": "x"}]
    excluded = {**_entry(idp, links=admin), "id": "other", "also_allowed": False}
    section = {"description": "t", "only_provider": "teleport", "providers": [_entry(idp), excluded]}
    serving = serving_section(section)
    assert [p["id"] for p in serving["providers"]] == ["teleport"]
    assert not _declares_admin_path(serving)
    apply_saml_links(serving, echo=lambda _: None)
    assert not ExternalIdentity.objects.filter(subject="x-sub").exists()


@pytest.mark.spec("req-tap-auth-saml-lockdown-2")
def test_the_gate_passes_an_excluded_providers_acs_through_unparsed(
    idp: SyntheticIdp, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its routes are unmounted, so it 404s; the gate never parses for it (AI review, PR# 2015 - tap)."""
    from django.http import HttpResponse
    from django.test import RequestFactory

    from tap_auth import saml_gate

    settings.TAP_AUTH_PROVIDERS = [_entry(idp)]  # "other" was dropped by providers_allowed_beside
    monkeypatch.setattr(saml_gate, "_algorithm_refusal", lambda *a: pytest.fail("parsed a Response"))
    request = RequestFactory().post(
        "/auth/saml/other/acs/", {"SAMLResponse": "PHI+"}, HTTP_HOST="x.example", secure=True
    )
    assert saml_gate.SamlGateMiddleware(lambda r: HttpResponse(status=404))(request).status_code == 404


@pytest.mark.spec("req-tap-auth-saml-lockdown-1")
def test_a_saml_only_lockdown_does_not_count_email_grants_as_an_admin_path(idp: SyntheticIdp) -> None:
    """No serving method applies them there (AI review, PR# 2017 - tap); elsewhere they still count."""
    from tap_auth.boot import _declares_admin_path

    locked = {
        "description": "t",
        "only_provider": "teleport",
        "local_password_enabled": False,
        "passkeys_enabled": False,
        "initial_admins": ["op@example.test"],
        "providers": [_entry(idp)],
    }
    assert not _declares_admin_path(serving_section(locked))
    assert _declares_admin_path(serving_section({**locked, "local_password_enabled": True}))
    admin_link = [{"subject": "op", "email": "op@example.test", "roles": ["tap_admin"], "reason": "x"}]
    assert _declares_admin_path(serving_section({**locked, "providers": [_entry(idp, links=admin_link)]}))


@pytest.mark.spec("req-tap-auth-saml-identity-10")
def test_a_skipped_record_link_is_no_admin_path(idp: SyntheticIdp) -> None:
    """Boot declined to relink it (Q234b), so it is no way in (AI review, PR# 2017 - tap, round 4)."""
    from tap_auth.boot import apply_auth_boot_section

    link = [{"subject": "op-teleport", "email": "op@example.test", "roles": ["tap_admin"], "reason": "first operator"}]
    locked = {
        "description": "t",
        "only_provider": "teleport",
        "local_password_enabled": False,
        "passkeys_enabled": False,
        "providers": [_entry(idp, links=link)],
    }
    apply_auth_boot_section(locked, deploy=False, echo=lambda _: None)  # control: the link is the admin path
    operator = get_user_model().objects.get(email="op@example.test")
    ExternalIdentity.objects.filter(subject="op-teleport").update(status=ExternalIdentityStatus.DEACTIVATED)
    operator.groups.remove(Group.objects.get(name="tap_admin"))
    with pytest.raises(AuthBootError, match="tap_admin"):
        apply_auth_boot_section(locked, deploy=False, echo=lambda _: None)


@pytest.mark.spec("req-tap-auth-saml-lockdown-1")
def test_unstated_doors_read_closed_under_only_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """The settings readers fail closed even without boot's refusal (AI review, PR# 2017 - tap)."""
    from tap_auth import boot

    monkeypatch.setattr(boot, "read_auth_section", lambda _p: {"only_provider": "teleport"})
    assert boot.lockdown_for_settings("x")["passkeys_enabled"] is False
    assert boot.local_password_enabled_from_profile("x") is False
    monkeypatch.setattr(boot, "read_auth_section", lambda _p: {})
    assert boot.lockdown_for_settings("x")["passkeys_enabled"] is True
    assert boot.local_password_enabled_from_profile("x") is True


def _forms(html: str) -> list[dict[str, Any]]:
    """Each POST form on the page: its action and its hidden inputs."""
    from html.parser import HTMLParser

    class _Parser(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.forms: list[dict[str, Any]] = []

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            fields = dict(attrs)
            if tag == "form":
                self.forms.append({"method": fields.get("method"), "action": fields.get("action"), "inputs": {}})
            elif tag == "input" and self.forms and fields.get("type") == "hidden":
                self.forms[-1]["inputs"][fields.get("name")] = fields.get("value")

    parser = _Parser()
    parser.feed(html)
    return parser.forms


@pytest.mark.spec("req-tap-auth-saml-lockdown-3")
def test_the_login_wall_reaches_the_idp_through_one_button(idp: SyntheticIdp, settings: Any) -> None:
    settings.TAP_AUTH_ONLY_PROVIDER = "teleport"
    settings.TAP_PASSKEYS_ENABLED = False
    client = https_client(HOST)
    wall = client.get("/")
    assert wall.status_code == 302 and wall["Location"].startswith("/auth/passkey/login/?next=")
    page = client.get(wall["Location"])
    (form,) = _forms(page.content.decode())
    assert form["method"] == "post" and form["action"] == "/auth/saml/teleport/login/"
    assert form["inputs"]["next"] == "/" and form["inputs"]["csrfmiddlewaretoken"]
    start = client.post(form["action"], form["inputs"])
    assert start.status_code == 302 and start["Location"].startswith(idp.sso_url + "?")


@pytest.mark.spec("req-tap-auth-saml-lockdown-3")
def test_under_only_provider_an_also_allowed_saml_provider_gets_no_button(idp: SyntheticIdp, settings: Any) -> None:
    other = _entry(idp, id="okta", display_name="Okta", also_allowed=True)
    settings.TAP_AUTH_PROVIDERS = [_entry(idp), other]
    settings.TAP_AUTH_ONLY_PROVIDER = "teleport"
    forms = _forms(https_client(HOST).get("/auth/passkey/login/").content.decode())
    assert [f["action"] for f in forms] == ["/auth/saml/teleport/login/"]


@pytest.mark.spec("req-tap-auth-saml-lockdown-4")
def test_the_login_page_shows_one_post_button_per_saml_provider(idp: SyntheticIdp, settings: Any) -> None:
    other = _entry(idp, id="okta", display_name="Okta")
    settings.TAP_AUTH_PROVIDERS = [
        _entry(idp),
        other,
        {"id": "google", "type": "openid_connect", "display_name": "Google"},
    ]
    settings.SOCIALACCOUNT_PROVIDERS = build_socialaccount_providers([_entry(idp), other])
    settings.TAP_AUTH_ONLY_PROVIDER = None
    settings.TAP_PASSKEYS_ENABLED = True
    client = https_client(HOST)
    page = client.get("/auth/passkey/login/?next=/graph/")
    html = page.content.decode()
    forms = _forms(html)
    assert [(f["method"], f["action"]) for f in forms] == [
        ("post", "/auth/saml/teleport/login/"),
        ("post", "/auth/saml/okta/login/"),
    ]
    assert all(f["inputs"]["next"] == "/graph/" and f["inputs"]["csrfmiddlewaretoken"] for f in forms)
    assert "Sign in with Teleport" in html and "Sign in with Okta" in html
    assert 'id="login-btn"' in html, "the passkey control stays beside the buttons"
    start = client.post(forms[0]["action"], forms[0]["inputs"])
    assert start.status_code == 302 and start["Location"].startswith(idp.sso_url + "?")


@pytest.mark.spec("req-tap-auth-saml-lockdown-5")
def test_a_get_never_starts_a_saml_sign_in(idp: SyntheticIdp, settings: Any) -> None:
    settings.TAP_AUTH_ONLY_PROVIDER = "teleport"
    assert settings.SOCIALACCOUNT_LOGIN_ON_GET is False
    response = https_client(HOST).get("/auth/saml/teleport/login/")
    assert response.status_code == 200, "allauth's confirm page, not a redirect to the IdP"
    assert idp.sso_url not in response.get("Location", "")


@pytest.mark.spec("req-tap-auth-saml-lockdown-5")
def test_settings_never_turn_on_a_get_start() -> None:
    """Pinned at the source: every assignment of SOCIALACCOUNT_LOGIN_ON_GET in tap/settings.py is False,
    under every branch, so no record (only_provider included) can turn it on (Q183a)."""
    import ast
    from pathlib import Path

    import tap.settings

    tree = ast.parse(Path(tap.settings.__file__).read_text())
    values = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "SOCIALACCOUNT_LOGIN_ON_GET" for t in node.targets)
    ]
    assert values and all(isinstance(v, ast.Constant) and v.value is False for v in values)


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


def _unlink_ada() -> None:
    from django.core.management import call_command

    call_command(
        "unlink_external_identity", provider="teleport", subject="ada-teleport", as_user="root-admin", reason="left"
    )


@pytest.mark.spec("req-tap-auth-saml-session-4")
def test_a_first_sign_in_racing_the_unlink_never_keeps_its_session(
    idp: SyntheticIdp, ada: Any, admin: Any, monkeypatch: Any
) -> None:
    """The unlink commits after the sign-in passed its link check, just before allauth's SocialLogin.save().

    That save is a full ``user.save()`` of an instance read before the rotation. The save guard keeps it from
    writing the old salt back, so the session this sign-in saves fails its next request (tap#2049).
    """
    from allauth.socialaccount.models import SocialLogin

    _link(ada, "ada-teleport", idp)
    real_save = SocialLogin.save

    def save_after_an_unlink(self: Any, request: Any, connect: bool = False) -> None:
        _unlink_ada()
        real_save(self, request, connect=connect)

    monkeypatch.setattr(SocialLogin, "save", save_after_an_unlink)
    client = https_client(HOST)
    _sign_in(client, idp, {UID_OID: ["ada-teleport"]})
    assert SocialAccount.objects.filter(uid="ada-teleport").exists(), "the first-sign-in save must have run"
    rotated = get_user_model().objects.get(pk=ada.pk).session_auth_salt
    assert rotated, "the unlink rotated the salt and the sign-in's full save did not write it back"
    # The interrupted sign-in did save an authenticated session (AI review, PR# 2057 - tap): only its hash is stale.
    from django.contrib.auth import HASH_SESSION_KEY

    assert _signed_in_as(client) == ada and client.session.get(HASH_SESSION_KEY)
    client.get("/")
    assert _signed_in_as(client) is None


@pytest.mark.spec("req-tap-auth-saml-session-4")
def test_a_full_save_of_a_stale_user_keeps_the_rotated_salt(ada: Any) -> None:
    from tap_auth.models import rotate_session_auth_salt

    stale = get_user_model().objects.get(pk=ada.pk)
    rotate_session_auth_salt(ada.pk)
    rotated = get_user_model().objects.get(pk=ada.pk).session_auth_salt
    stale.first_name = "Ada"
    stale.save()
    fresh = get_user_model().objects.get(pk=ada.pk)
    assert (fresh.first_name, fresh.session_auth_salt) == ("Ada", rotated)
    # An instance built in memory with an existing pk is "adding", yet its save updates that row: the guard reads
    # whether the row exists rather than trusting _state.adding (AI review, PR# 2057 - tap).
    built = get_user_model()(**{f.attname: getattr(fresh, f.attname) for f in fresh._meta.concrete_fields})
    built.session_auth_salt = ""
    built.last_name = "Lovelace"
    assert built._state.adding
    built.save()
    fresh = get_user_model().objects.get(pk=ada.pk)
    assert (fresh.last_name, fresh.session_auth_salt) == ("Lovelace", rotated)
    # Only an update_fields that names the salt writes it.
    stale.save(update_fields=["session_auth_salt"])
    assert get_user_model().objects.get(pk=ada.pk).session_auth_salt == ""


@pytest.mark.spec("req-tap-auth-saml-session-4")
def test_an_empty_salt_keeps_djangos_own_session_hash(ada: Any) -> None:
    """The upgrade signs nobody out: until a rotation, the hash is Django's own."""
    from django.utils.crypto import salted_hmac

    from tap_auth.models import rotate_session_auth_salt

    assert ada.session_auth_salt == ""
    # Django's AbstractBaseUser._get_session_auth_hash, written out, so the check does not call the code it checks.
    django_hash = salted_hmac(
        "django.contrib.auth.models.AbstractBaseUser.get_session_auth_hash", ada.password, algorithm="sha256"
    ).hexdigest()
    assert ada.get_session_auth_hash() == django_hash
    rotate_session_auth_salt(ada.pk)
    assert get_user_model().objects.get(pk=ada.pk).get_session_auth_hash() != django_hash


@pytest.mark.spec("req-tap-auth-saml-session-4")
def test_unlinking_ends_every_session_of_the_user_and_a_relink_revives_none(
    idp: SyntheticIdp, ada: Any, admin: Any
) -> None:
    """Per-user scope: a session from another sign-in method ends too (tap#2049)."""
    from django.core.management import call_command

    _link(ada, "ada-teleport", idp)
    saml_client = https_client(HOST)
    _sign_in(saml_client, idp, {UID_OID: ["ada-teleport"]})
    other_client = https_client(HOST)
    other_client.force_login(get_user_model().objects.get(pk=ada.pk))
    _unlink_ada()
    call_command(
        "link_external_identity",
        provider="teleport",
        subject="ada-teleport",
        user_id=ada.pk,
        as_user="root-admin",
        reason="back",
    )
    assert ExternalIdentity.objects.get(subject="ada-teleport").status == ExternalIdentityStatus.ACTIVE
    for client in (saml_client, other_client):
        client.get("/")
        assert _signed_in_as(client) is None
    # A fresh sign-in after the relink works.
    fresh = https_client(HOST)
    _sign_in(fresh, idp, {UID_OID: ["ada-teleport"]})
    fresh.get("/")
    assert _signed_in_as(fresh) == ada


@pytest.mark.spec("req-tap-auth-saml-session-4")
def test_the_upgrade_ends_only_sessions_the_removed_middleware_would_have(idp: SyntheticIdp, ada: Any) -> None:
    """Migration 0007's one-time step: a session bound to a link that is no longer active for its user ends."""
    import importlib

    from django.apps import apps
    from django.contrib.sessions.backends.db import SessionStore
    from django.contrib.sessions.models import Session

    migration = importlib.import_module("tap_auth.migrations.0007_end_sessions_of_unlinked_saml_links")
    step = migration.end_sessions_of_unlinked_saml_links
    live = _link(ada, "ada-teleport", idp)
    dead = _link(ada, "ada-old", idp)
    ExternalIdentity.objects.filter(pk=dead.pk).update(status=ExternalIdentityStatus.DEACTIVATED)
    keys = {}
    for name, extra in (("live", {"tap_saml_link": live.pk}), ("dead", {"tap_saml_link": dead.pk}), ("plain", {})):
        store = SessionStore()
        store.update({"_auth_user_id": str(ada.pk), **extra})
        store.create()
        keys[name] = store.session_key
    step(apps, None)
    assert set(Session.objects.filter(session_key__in=keys.values()).values_list("session_key", flat=True)) == {
        keys["live"],
        keys["plain"],
    }


@pytest.mark.spec("req-tap-auth-saml-session-4")
def test_a_rollback_never_revives_a_session_an_unlink_revoked(django_user_model: Any, ada: Any) -> None:
    """0007's reverse runs before 0006's drops the salt (AI review, PR# 2057 - tap)."""
    import importlib

    from django.apps import apps
    from django.contrib.sessions.backends.db import SessionStore
    from django.contrib.sessions.models import Session

    from tap_auth.models import rotate_session_auth_salt

    migration = importlib.import_module("tap_auth.migrations.0007_end_sessions_of_unlinked_saml_links")
    bob = django_user_model.objects.create_user(username="bob", password="x")
    rotate_session_auth_salt(ada.pk)
    keys = {}
    for user in (ada, bob):
        store = SessionStore()
        store.update({"_auth_user_id": str(user.pk)})
        store.create()
        keys[user.username] = store.session_key
    migration.end_sessions_of_rotated_users(apps, None)
    remaining = set(Session.objects.filter(session_key__in=keys.values()).values_list("session_key", flat=True))
    assert remaining == {keys["bob"]}


@pytest.mark.spec("req-tap-auth-saml-identity-6")
def test_the_command_does_not_rebind_an_active_link_under_another_idp(idp: SyntheticIdp, ada: Any, admin: Any) -> None:
    """Unlink first, then link (AI review, PR# 2017 - tap)."""
    from django.core.management import call_command
    from django.core.management.base import CommandError

    old = "https://old-idp.example.test/metadata"
    _link(ada, "ada-teleport", idp, entity=old)
    args = {
        "provider": "teleport",
        "subject": "ada-teleport",
        "user_id": ada.pk,
        "as_user": "root-admin",
        "reason": "x",
    }
    with pytest.raises((CommandError, Exception), match="another IdP entity ID"):
        call_command("link_external_identity", **args)
    assert ExternalIdentity.objects.get(subject="ada-teleport").idp_entity_id == old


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
    client.get("/")
    assert _signed_in_as(client) is None
    assert ExternalIdentity.objects.get(subject="ada-teleport").status == ExternalIdentityStatus.DEACTIVATED
    assert _sign_in(https_client(HOST), idp, {UID_OID: ["ada-teleport"]}).status_code == 403
