"""SAML assertion checks (tap_auth/specs/spec-tap-auth-saml-v0.md, req-tap-auth-saml-assertion).

Two layers. ``checked_request_id`` is driven directly with Responses the synthetic IdP shapes, so each refusal
code is pinned to the one failure it names. The flow tests then post signed Responses through the real login,
ACS and finish routes, so what python3-saml refuses and what TAP refuses after it are both covered end to end.
"""

from __future__ import annotations

import base64
import hashlib
import inspect
import logging
from typing import Any

import pytest
from django.contrib.sessions.models import Session

from tap_auth.models import OutstandingSamlRequest
from tap_auth.providers.saml import acs_url
from tap_auth.saml_assertion import SamlRefused, checked_request_id, consume_request, record_request
from tap_auth.tests.saml_idp import BEARER, UID_OID, SyntheticIdp, authn_request, https_client, instant
from tap_auth.tests.test_saml_identity import (  # the same IdP, provider and client as the identity tests
    HOST,
    SP_ENTITY,
    _configure,
    _entry,
    _link,
    _signed_in_as,
    make_ada,
    serve_idp,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def idp(settings: Any, monkeypatch: pytest.MonkeyPatch) -> SyntheticIdp:
    return serve_idp(settings, monkeypatch)


@pytest.fixture
def ada(django_user_model: Any) -> Any:
    return make_ada(django_user_model)


ACS = "https://tap.example.test/auth/saml/teleport/acs/"
REQUEST = "_req0123456789"


def _xml(idp: SyntheticIdp, **kwargs: Any) -> bytes:
    kwargs.setdefault("audience", SP_ENTITY)
    kwargs.setdefault("attributes", {UID_OID: ["ada"]})
    return base64.b64decode(idp.response(in_response_to=REQUEST, acs_url=ACS, **kwargs))


def _check(xml: bytes) -> str:
    return checked_request_id(xml, sp_entity_id=SP_ENTITY, acs_url=ACS)


def _refusal(xml: bytes) -> str:
    with pytest.raises(SamlRefused) as raised:
        _check(xml)
    return raised.value.code


def _confirmation(**changes: str | None) -> dict[str, str | None]:
    return {"Method": BEARER, "NotOnOrAfter": instant(300), "Recipient": ACS, "InResponseTo": REQUEST, **changes}


# --- one code per failure (tap#1957 must-fix 2) ---------------------------------------------------------------


@pytest.mark.spec("req-tap-auth-saml-assertion-11")
def test_a_well_formed_assertion_yields_its_signed_request_id(idp: SyntheticIdp) -> None:
    assert _check(_xml(idp)) == REQUEST


@pytest.mark.spec("req-tap-auth-saml-assertion-2")
def test_an_assertion_with_no_audience_is_refused(idp: SyntheticIdp) -> None:
    """tap#1957 must-fix 1: python3-saml 1.16 checks the audience only when one is present."""
    assert _refusal(_xml(idp, audience=None)) == "audience_missing"
    assert _refusal(_xml(idp, audience="https://other.example.test/sp")) == "audience_missing"


@pytest.mark.spec("req-tap-auth-saml-assertion-11")
def test_every_audience_restriction_must_name_this_sp(idp: SyntheticIdp) -> None:
    """Alternatives within one restriction, every restriction required (AI review, PR# 2017 - tap)."""
    other = "<saml:AudienceRestriction><saml:Audience>https://other.example.test/sp</saml:Audience></saml:AudienceRestriction>"
    both = f"<saml:AudienceRestriction><saml:Audience>{SP_ENTITY}</saml:Audience></saml:AudienceRestriction>"
    base = _xml(idp).decode()
    anchor = "</saml:AudienceRestriction>"
    assert base.count(anchor) == 1
    assert _refusal(base.replace(anchor, anchor + other).encode()) == "audience_missing"
    assert _check(base.replace(anchor, anchor + both).encode()) == REQUEST


@pytest.mark.spec("req-tap-auth-saml-assertion-11")
def test_a_zoneless_confirmation_time_is_a_refusal_not_an_error(idp: SyntheticIdp) -> None:
    """A naive timestamp never reaches an aware comparison (AI review, PR# 2017 - tap)."""
    naive = instant(300).rstrip("Z")
    assert _refusal(_xml(idp, confirmations=[_confirmation(NotOnOrAfter=naive)])) == "confirmation_expired"


@pytest.mark.spec("req-tap-auth-saml-assertion-11")
@pytest.mark.parametrize(
    "confirmation",
    [
        pytest.param(_confirmation(Method=None), id="no-method"),
        pytest.param(_confirmation(Method="urn:oasis:names:tc:SAML:2.0:cm:holder-of-key"), id="not-bearer"),
        pytest.param(_confirmation(Recipient=ACS + "extra"), id="recipient-contains-acs"),
        pytest.param(_confirmation(Recipient=None), id="no-recipient"),
    ],
)
def test_a_confirmation_without_bearer_and_the_exact_recipient_is_refused(
    idp: SyntheticIdp, confirmation: dict[str, str | None]
) -> None:
    assert _refusal(_xml(idp, confirmations=[confirmation])) == "subject_confirmation_invalid"


@pytest.mark.spec("req-tap-auth-saml-assertion-11")
def test_evidence_split_across_two_confirmations_is_refused(idp: SyntheticIdp) -> None:
    split = [
        _confirmation(Recipient="https://elsewhere.example.test/acs/"),  # the right InResponseTo only
        _confirmation(InResponseTo=None),  # the right Recipient and NotOnOrAfter only
    ]
    assert _refusal(_xml(idp, confirmations=split)) == "in_response_to_mismatch"
    split_time = [
        _confirmation(Recipient="https://elsewhere.example.test/acs/"),  # in time, wrong recipient
        _confirmation(NotOnOrAfter=instant(-1000)),  # right recipient, expired
    ]
    assert _refusal(_xml(idp, confirmations=split_time)) == "confirmation_expired"


@pytest.mark.spec("req-tap-auth-saml-assertion-4")
def test_an_expired_confirmation_is_refused_after_the_skew(idp: SyntheticIdp) -> None:
    assert _refusal(_xml(idp, confirmations=[_confirmation(NotOnOrAfter=instant(-301))])) == "confirmation_expired"
    assert _refusal(_xml(idp, confirmations=[_confirmation(NotOnOrAfter=None)])) == "confirmation_expired"
    assert _check(_xml(idp, confirmations=[_confirmation(NotOnOrAfter=instant(-200))])) == REQUEST  # within 300 s


@pytest.mark.spec("req-tap-auth-saml-assertion-4")
def test_a_confirmation_not_yet_valid_is_refused_after_the_skew(idp: SyntheticIdp) -> None:
    assert _refusal(_xml(idp, confirmations=[_confirmation(NotBefore=instant(400))])) == "confirmation_not_yet_valid"
    assert _check(_xml(idp, confirmations=[_confirmation(NotBefore=instant(200))])) == REQUEST  # within 300 s


@pytest.mark.spec("req-tap-auth-saml-assertion-8")
def test_the_signed_in_response_to_must_be_present_and_match_the_outer_one(idp: SyntheticIdp) -> None:
    assert _refusal(_xml(idp, confirmations=[_confirmation(InResponseTo=None)])) == "in_response_to_mismatch"
    assert _refusal(_xml(idp, outer_in_response_to="_some_other_request")) == "in_response_to_mismatch"
    assert _refusal(_xml(idp, outer_in_response_to=None)) == "in_response_to_mismatch"  # IdP-initiated


# --- single use (S6) --------------------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-auth-saml-assertion-6")
def test_an_outstanding_request_is_consumed_once() -> None:
    record_request(REQUEST, "teleport", "session-a")
    assert consume_request(REQUEST, "teleport", "session-a") is True
    assert consume_request(REQUEST, "teleport", "session-a") is False


@pytest.mark.spec("req-tap-auth-saml-assertion-10")
def test_a_request_is_consumed_only_by_its_provider_and_session() -> None:
    record_request(REQUEST, "teleport", "session-a")
    assert consume_request(REQUEST, "other", "session-a") is False
    assert consume_request(REQUEST, "teleport", "session-b") is False
    assert consume_request(REQUEST, "teleport", "session-a") is True


@pytest.mark.spec("req-tap-auth-saml-assertion-3")
def test_an_expired_request_counts_as_absent_and_is_swept() -> None:
    import datetime

    from django.utils import timezone

    record_request(REQUEST, "teleport", "session-a")
    OutstandingSamlRequest.objects.update(created_at=timezone.now() - datetime.timedelta(seconds=601))
    assert consume_request(REQUEST, "teleport", "session-a") is False
    record_request("_another", "teleport", "session-a")
    assert list(OutstandingSamlRequest.objects.values_list("request_id", flat=True)) == ["_another"]


def test_only_a_hash_of_the_session_key_is_stored() -> None:
    record_request(REQUEST, "teleport", "the-session-key")
    row = OutstandingSamlRequest.objects.get()
    assert row.session_key_hash == hashlib.sha256(b"the-session-key").hexdigest()
    assert "the-session-key" not in str(row.__dict__)


# --- the real flow ---------------------------------------------------------------------------------------------


def _start(client: Any) -> tuple[str, str]:
    start = client.post("/auth/saml/teleport/login/")
    assert start.status_code == 302, start.content[:300]
    return authn_request(start["Location"])


def _post(client: Any, saml_response: str, relay: str, *, acs: str = "/auth/saml/teleport/acs/") -> Any:
    posted = client.post(acs, {"SAMLResponse": saml_response, "RelayState": relay})
    if posted.status_code != 302 or "/acs/finish/" not in posted["Location"]:
        return posted
    return client.get(posted["Location"])


def _signed(idp: SyntheticIdp, request_id: str, **kwargs: Any) -> str:
    kwargs.setdefault("audience", SP_ENTITY)
    kwargs.setdefault("attributes", {UID_OID: ["ada"]})
    return idp.response(in_response_to=request_id, acs_url=acs_url("teleport"), **kwargs)


@pytest.mark.spec("req-tap-auth-saml-assertion-3")
def test_starting_a_login_records_the_request(idp: SyntheticIdp) -> None:
    client = https_client(HOST)
    request_id, _ = _start(client)
    row = OutstandingSamlRequest.objects.get(request_id=request_id)
    assert row.provider_id == "teleport"
    assert row.session_key_hash == hashlib.sha256(client.session.session_key.encode()).hexdigest()


@pytest.mark.spec("req-tap-auth-saml-assertion-1")
@pytest.mark.parametrize(
    "shape",
    [
        pytest.param({"sign_assertion": False}, id="unsigned"),
        pytest.param({"sign_assertion": False, "sign_response": True}, id="signed-response-around-unsigned-assertion"),
    ],
)
def test_an_unsigned_or_wrapped_assertion_is_refused(idp: SyntheticIdp, ada: Any, shape: dict[str, bool]) -> None:
    _link(ada, "ada", idp)
    client = https_client(HOST)
    request_id, relay = _start(client)
    _post(client, _signed(idp, request_id, **shape), relay)
    assert _signed_in_as(client) is None


@pytest.mark.spec("req-tap-auth-saml-assertion-1")
def test_an_assertion_signed_by_a_key_not_in_the_metadata_is_refused(idp: SyntheticIdp, ada: Any) -> None:
    _link(ada, "ada", idp)
    impostor = SyntheticIdp(entity_id=idp.entity_id, sso_url=idp.sso_url)  # same names, its own key
    client = https_client(HOST)
    request_id, relay = _start(client)
    _post(client, _signed(impostor, request_id), relay)
    assert _signed_in_as(client) is None


@pytest.mark.spec("req-tap-auth-saml-assertion-2")
def test_a_missing_audience_is_refused_through_the_flow(idp: SyntheticIdp, ada: Any, caplog: Any) -> None:
    _link(ada, "ada", idp)
    client = https_client(HOST)
    request_id, relay = _start(client)
    with caplog.at_level(logging.WARNING, logger="tap_auth.saml_finish"):
        _post(client, _signed(idp, request_id, audience=None), relay)
    assert _signed_in_as(client) is None
    assert "reason=audience_missing" in caplog.text
    assert OutstandingSamlRequest.objects.filter(request_id=request_id).exists()  # refused before the consume


@pytest.mark.spec("req-tap-auth-saml-assertion-3")
@pytest.mark.spec("req-tap-auth-saml-assertion-9")
def test_a_response_replayed_after_login_is_refused_even_after_a_stale_session_save(
    idp: SyntheticIdp, ada: Any, caplog: Any
) -> None:
    _link(ada, "ada", idp)
    client = https_client(HOST)
    request_id, relay = _start(client)
    stale = dict(client.session.items())  # what a concurrent request loaded before the login consumed the request
    saml_response = _signed(idp, request_id)
    _post(client, saml_response, relay)
    assert _signed_in_as(client) == ada
    client.logout()
    session = client.session
    session.update(stale)  # the stale save writes the old stashed allauth state back
    session.save()
    client.cookies["sessionid"] = session.session_key
    with caplog.at_level(logging.WARNING, logger="tap_auth.saml_finish"):
        _post(client, saml_response, relay)
    assert _signed_in_as(client) is None
    assert "reason=request_state_consumed" in caplog.text


@pytest.mark.spec("req-tap-auth-saml-assertion-3")
def test_a_response_posted_into_another_browser_session_is_refused(idp: SyntheticIdp, ada: Any, caplog: Any) -> None:
    _link(ada, "ada", idp)
    victim = https_client(HOST)
    request_id, relay = _start(victim)
    attacker = https_client(HOST)
    _start(attacker)  # the attacker has a session of their own
    with caplog.at_level(logging.WARNING):
        _post(attacker, _signed(idp, request_id), relay)
    assert _signed_in_as(attacker) is None
    assert OutstandingSamlRequest.objects.filter(request_id=request_id).exists()  # the victim's is untouched


@pytest.mark.spec("req-tap-auth-saml-assertion-3")
def test_an_idp_initiated_response_is_refused(idp: SyntheticIdp, ada: Any) -> None:
    _link(ada, "ada", idp)
    client = https_client(HOST)
    _start(client)
    unsolicited = _signed(
        idp,
        "",
        outer_in_response_to=None,
        confirmations=[_confirmation(InResponseTo=None, Recipient=acs_url("teleport"))],
    )
    _post(client, unsolicited, "")
    assert _signed_in_as(client) is None


@pytest.mark.spec("req-tap-auth-saml-assertion-10")
def test_a_response_for_one_provider_posted_to_anothers_acs_is_refused(
    idp: SyntheticIdp, ada: Any, settings: Any
) -> None:
    second = _entry(idp, id="teleport2", sp_entity_id="https://tap.example.test/auth/saml/teleport2/metadata/")
    first = _entry(idp)
    _configure(settings, first)
    settings.TAP_AUTH_PROVIDERS = [first, second]
    from tap_auth.providers import build_socialaccount_providers

    settings.SOCIALACCOUNT_PROVIDERS = build_socialaccount_providers([first, second])
    _link(ada, "ada", idp)
    client = https_client(HOST)
    request_id, relay = _start(client)
    _post(client, _signed(idp, request_id), relay, acs="/auth/saml/teleport2/acs/")
    assert _signed_in_as(client) is None
    assert OutstandingSamlRequest.objects.filter(request_id=request_id, provider_id="teleport").exists()


@pytest.mark.spec("req-tap-auth-saml-assertion-5")
def test_the_group_gate_refuses_an_assertion_naming_none_of_the_required_groups(
    idp: SyntheticIdp, ada: Any, settings: Any
) -> None:
    roles = "urn:oid:1.3.6.1.4.1.5923.1.1.1.1"
    _configure(settings, _entry(idp, groups_attribute=roles, required_groups=["tap-users"]))
    _link(ada, "ada", idp)
    refused = https_client(HOST)
    request_id, relay = _start(refused)
    _post(refused, _signed(idp, request_id, attributes={UID_OID: ["ada"], roles: ["auditor"]}), relay)
    assert _signed_in_as(refused) is None
    admitted = https_client(HOST)
    request_id, relay = _start(admitted)
    _post(admitted, _signed(idp, request_id, attributes={UID_OID: ["ada"], roles: ["tap-users"]}), relay)
    assert _signed_in_as(admitted) == ada


@pytest.mark.spec("req-tap-auth-saml-assertion-7")
def test_no_raw_response_or_attribute_value_outlives_the_finish(idp: SyntheticIdp, ada: Any, caplog: Any) -> None:
    _link(ada, "ada", idp)
    marker = "attribute-value-canary"
    for audience in (SP_ENTITY, None):  # one login that succeeds, one that is refused
        client = https_client(HOST)
        request_id, relay = _start(client)
        with caplog.at_level(logging.DEBUG):
            _post(
                client,
                _signed(idp, request_id, audience=audience, attributes={UID_OID: ["ada"], "dept": [marker]}),
                relay,
            )
    for session in Session.objects.all():
        decoded = str(session.get_decoded())
        assert "SAMLResponse" not in decoded
        assert marker not in decoded
    assert marker not in caplog.text


@pytest.mark.spec("req-tap-auth-saml-assertion-7")
def test_a_metadata_failure_at_finish_leaves_no_raw_response(
    idp: SyntheticIdp, ada: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ACS session is deleted before the provider lookup, which can fail (AI review, PR# 2017 - tap)."""
    from tap_auth import saml_finish
    from tap_auth.saml_metadata import SamlMetadataUnavailable

    _link(ada, "ada", idp)
    client = https_client(HOST)
    request_id, relay = _start(client)
    posted = client.post(
        "/auth/saml/teleport/acs/",
        {"SAMLResponse": _signed(idp, request_id, attributes={UID_OID: ["ada"]}), "RelayState": relay},
    )
    assert posted.status_code == 302 and "/acs/finish/" in posted["Location"]

    def unavailable(*args: Any, **kwargs: Any) -> Any:
        raise SamlMetadataUnavailable("HTTP 500")

    monkeypatch.setattr(saml_finish.TapFinishACSView, "get_provider", unavailable)
    assert client.get(posted["Location"]).status_code == 503
    for session in Session.objects.all():
        assert "SAMLResponse" not in str(session.get_decoded())


# --- the copy of allauth's finish step stays reviewed -----------------------------------------------------------

#: SHA-256 of allauth's ``FinishACSView.dispatch`` source that ``tap_auth.saml_finish`` copies. An allauth
#: upgrade that changes it fails here; review TAP's copy against the new one, then update the hash.
ALLAUTH_FINISH_DISPATCH_SHA256 = "d2f90e25ed9bdec056b13896d90abdccf9914fd9d2d52c287a6d17c1272ec6cf"


def test_allauths_finish_step_is_the_one_tap_copied() -> None:
    from allauth.socialaccount.providers.saml.views import FinishACSView

    source = inspect.getsource(FinishACSView.dispatch)
    assert hashlib.sha256(source.encode()).hexdigest() == ALLAUTH_FINISH_DISPATCH_SHA256


def test_tap_mounts_its_own_finish_step() -> None:
    from django.urls import resolve

    from tap_auth.saml_finish import TapFinishACSView

    assert getattr(resolve("/auth/saml/teleport/acs/finish/").func, "view_class", None) is TapFinishACSView
