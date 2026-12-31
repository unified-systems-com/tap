"""The ``idp_jwt`` credential kind: an upstream IdP's signed JWT, verified per request (req-tap-auth-idp-jwt).

First case: Teleport MCP access forwards its cluster-signed ID token as ``Authorization: Bearer``. Every key
here is generated at test time; the JWKS is served by a stub of ``requests.get``, so no network is used.
"""

from __future__ import annotations

import base64
import json
import logging
import secrets
import time
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client
from django.utils import timezone
from jwt.algorithms import RSAAlgorithm

from tap_auth import idp_jwt, route_credentials
from tap_auth.audit import MESSAGE_CODE
from tap_auth.boot import AuthBootError, check_idp_jwt, validate_auth_section
from tap_auth.models import ExternalIdentity, ExternalIdentityStatus

pytestmark = pytest.mark.django_db

ORIGIN = "http://localhost:8090"
AGENT = "/api/agentapp/"
JWT = "/api/jwtapp/"
ISSUER = "https://idp.example.test"
JWKS_URL = ISSUER + "/.well-known/jwks-oidc"
AUDIENCE = "mcp+https://localhost:443/api/mcp/"
SUBJECT = "subject-canary-7f3a"
KID = "k1"
SCOPES = ["grid.read", "health.read"]
_LEAK_CANARY = "idp-jwt-leak-canary"

ISSUER_ENTRY: dict[str, Any] = {
    "id": "teleport-test",
    "description": "test issuer",
    "issuer": ISSUER,
    "jwks_url": JWKS_URL,
    "audience": AUDIENCE,
    "user_claim": "sub",
    "scopes": SCOPES,
    "leeway_seconds": 0,
    "jwks_cache_seconds": 300,
    "email_match": None,
}

EMAIL_MATCH: dict[str, Any] = {
    "email_claim": "email",
    "email_verified_claim": "email_verified",
    "allowed_domains": ["example.test"],
    "allowed_emails": [],
}


def _rsa() -> Any:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class _Jwks:
    """A stub of ``requests.get`` serving one JWKS, counting fetches."""

    def __init__(self) -> None:
        self.keys: dict[str, Any] = {}
        self.status = 200
        self.fetches = 0
        self.redirect = False
        self.seen: list[tuple[str, dict[str, Any]]] = []

    def publish(self, kid: str, key: Any) -> None:
        self.keys[kid] = key

    def get(self, url: str, **kwargs: Any) -> Any:
        self.fetches += 1
        self.seen.append((url, kwargs))
        jwks = self

        class _Response:
            status_code = 302 if jwks.redirect else jwks.status

            @staticmethod
            def json() -> Any:
                docs = []
                for kid, key in jwks.keys.items():
                    doc = json.loads(RSAAlgorithm.to_jwk(key.public_key()))
                    docs.append({**doc, "kid": kid, "use": "sig", "alg": "RS256"})
                return {"keys": docs}

        return _Response()


@pytest.fixture
def signing_key() -> Any:
    return _rsa()


@pytest.fixture
def jwks(monkeypatch: pytest.MonkeyPatch, signing_key: Any) -> _Jwks:
    import requests

    stub = _Jwks()
    stub.publish(KID, signing_key)
    monkeypatch.setattr(requests, "get", stub.get)
    return stub


@pytest.fixture(autouse=True)
def wired(settings: Any) -> Iterator[None]:
    settings.ROOT_URLCONF = "tap_auth.tests.credential_api"
    settings.TAP_AGENT_OAUTH = {"enabled": True}
    settings.TAP_PASSKEY_ORIGIN = ORIGIN
    settings.TAP_IDP_JWT_ISSUERS = [dict(ISSUER_ENTRY)]
    idp_jwt._reset_jwks_for_tests()
    saved = route_credentials._reset_for_tests()
    route_credentials.register_mount_credentials(
        AGENT, kinds=["session", "oauth_bearer"], is_serving=lambda: True, signed_request=None
    )
    route_credentials.register_mount_credentials(
        JWT, kinds=["oauth_bearer", "idp_jwt"], is_serving=lambda: True, signed_request=None
    )
    try:
        yield
    finally:
        route_credentials._restore_for_tests(saved)
        idp_jwt._reset_jwks_for_tests()


@pytest.fixture(autouse=True)
def _capture(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="tap_auth")


@pytest.fixture
def alice(django_user_model: Any) -> Any:
    user = django_user_model.objects.create_user(username="alice-tap", password="x")
    user.groups.add(Group.objects.get(name="tap_agent_reader"))  # holds ai.delegate, grid.read
    ExternalIdentity.objects.create(
        provider_id=_link_id(), provider_type=idp_jwt.PROVIDER_TYPE, subject=SUBJECT, user=user
    )
    return user


def _link_id() -> str:
    return idp_jwt.link_provider_id(idp_jwt.issuers()[0])


def _claims(**overrides: Any) -> dict[str, Any]:
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": SUBJECT, "iat": now, "nbf": now, "exp": now + 300}
    claims.update(overrides)
    return {k: v for k, v in claims.items() if v is not None}


def _token(key: Any, *, kid: str | None = KID, alg: str = "RS256", **overrides: Any) -> str:
    headers = {"kid": kid} if kid is not None else {}
    return jwt.encode(_claims(**overrides), key, algorithm=alg, headers=headers)


def _post(token: str, path: str = "call", **extra: Any) -> Any:
    return Client().post(JWT + path, HTTP_AUTHORIZATION=f"Bearer {token}", **extra)


def _audits(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [r.__dict__["message_data"] for r in caplog.records if getattr(r, "message_code", None) == MESSAGE_CODE]


def _b64(data: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


# --- accepted ---------------------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-auth-idp-jwt-1")
def test_a_verified_token_for_a_linked_user_runs_as_that_user(jwks: _Jwks, signing_key: Any, alice: Any) -> None:
    response = _post(_token(signing_key))
    assert response.status_code == 200, response.content
    body = response.json()
    assert body == {"user": "alice-tap", "kind": "idp_jwt", "client_id": "teleport-test", "scopes": SCOPES}


@pytest.mark.spec("req-tap-auth-idp-jwt-1")
def test_a_list_audience_naming_ours_is_accepted(jwks: _Jwks, signing_key: Any, alice: Any) -> None:
    assert _post(_token(signing_key, aud=["other", AUDIENCE])).status_code == 200


@pytest.mark.spec("req-tap-auth-idp-jwt-5")
def test_the_configured_scopes_are_the_ceiling(jwks: _Jwks, signing_key: Any, alice: Any) -> None:
    """alice holds grid.discover through her role, but the issuer's scopes do not name it."""
    token = _token(signing_key)
    assert Client().get(JWT + "needs/grid.read", HTTP_AUTHORIZATION=f"Bearer {token}").status_code == 200
    denied = Client().get(JWT + "needs/grid.discover", HTTP_AUTHORIZATION=f"Bearer {token}")
    assert denied.status_code == 403
    assert 'error="insufficient_scope"' in denied["WWW-Authenticate"]


@pytest.mark.spec("req-tap-ai-tool-may-require-3")
def test_a_may_require_scope_the_issuer_omits_is_refused_with_no_step_up(
    jwks: _Jwks, signing_key: Any, alice: Any, settings: Any
) -> None:
    """The same refusal for an ``idp_jwt`` caller, with a signed token (tap#2241).

    alice holds ``grid.delete``; the issuer's scopes, fixed in the boot record, do not name it. The refusal
    names the scope and offers no re-authorization, because no client can ask for more. It lifts only when
    the operator changes the issuer's scopes, which is the last step here.
    """
    from tap_grid.models import Batch, Entity
    from tap_grid.tests.test_grift_agent_tools import _adds, _batch_entity_id, _deletes, _minimal_doc, _node_entity_id

    writes = ["grid.read", "grid.import_grift", "grid.write"]
    settings.TAP_IDP_JWT_ISSUERS = [dict(ISSUER_ENTRY, scopes=writes)]
    alice.groups.add(Group.objects.get(name="tap_admin"))  # holds every capability the tool may need
    node_id, removal_batch = _node_entity_id(), _batch_entity_id()
    removal = {"document": _minimal_doc([_deletes(node_id, removal_batch)]), "dangling_edge_mode": "strict"}

    def submit(arguments: dict[str, Any]) -> Any:
        return Client().post(
            JWT + "tool/grid.grift.submit",
            data=json.dumps(arguments),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {_token(signing_key)}",
        )

    def live() -> bool:
        return Entity.objects.filter(pk=node_id, deleted_at__isnull=True).exists()

    added = submit({"document": _minimal_doc([_adds(node_id=node_id)]), "dangling_edge_mode": "strict"})
    assert added.status_code == 200, added.content
    assert live()

    refused = submit(removal)
    assert refused.status_code == 403, refused.content
    assert refused["WWW-Authenticate"] == 'Bearer error="insufficient_scope", scope="grid.delete"'
    error = refused.json()["error"]
    assert error["code"] == "insufficient_scope"
    assert error["scopes"] == ["grid.delete"]
    message = error["message"].lower()
    assert "granted" not in message and "authoriz" not in message and "consent" not in message, message
    assert live(), "the refused call retired nothing"
    assert not Batch.objects.filter(entity_id=removal_batch).exists()

    # Only the operator can lift it: the issuer's scopes in the boot record.
    settings.TAP_IDP_JWT_ISSUERS = [dict(ISSUER_ENTRY, scopes=[*writes, "grid.delete"])]
    retried = submit(removal)
    assert retried.status_code == 200, retried.content
    assert not live()
    assert Batch.objects.get(entity_id=removal_batch).actor == alice


@pytest.mark.spec("req-tap-auth-idp-jwt-7")
def test_oauth_callers_are_unchanged_on_the_same_mount(alice: Any) -> None:
    """A non-JWT bearer value, and a JWT naming an issuer nobody configured, stay oauth_bearer."""
    _oauth_token(alice)
    response = _post(_LEAK_CANARY)
    assert response.status_code == 200
    assert response.json()["kind"] == "oauth_bearer"
    stranger = jwt.encode(_claims(iss="https://elsewhere.test"), _rsa(), algorithm="RS256", headers={"kid": KID})
    assert route_credentials.header_kind(_FakeRequest(stranger), None) == "oauth_bearer"


def _oauth_token(user: Any) -> None:
    from allauth.idp.oidc.models import Client as OAuthClient
    from allauth.idp.oidc.models import Token

    token = Token(
        client=OAuthClient.objects.create(name="test agent", type=OAuthClient.Type.PUBLIC),
        user=user,
        type=Token.Type.ACCESS_TOKEN,
        expires_at=timezone.now() + timedelta(seconds=600),
    )
    token.set_value(_LEAK_CANARY)
    token.set_user_auth_hash()
    token.set_scopes(["grid.read"])
    token.set_resources([ORIGIN + "/api/"])
    token.save()


class _FakeRequest:
    def __init__(self, token: str) -> None:
        self.META = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
        self.GET: dict[str, str] = {}


# --- routing ----------------------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-auth-idp-jwt-2")
def test_a_token_naming_a_configured_issuer_is_this_kind_even_unsigned(signing_key: Any) -> None:
    """The peek routes; it never decides. An unsigned token naming the issuer is routed here and refused."""
    unsigned = f"{_b64({'alg': 'none'})}.{_b64(_claims())}."
    assert route_credentials.header_kind(_FakeRequest(unsigned), None) == "idp_jwt"
    assert route_credentials.header_kind(_FakeRequest(_token(signing_key)), None) == "idp_jwt"


@pytest.mark.spec("req-tap-auth-idp-jwt-2")
def test_a_mount_that_does_not_accept_the_kind_refuses_it(jwks: _Jwks, signing_key: Any, caplog: Any) -> None:
    response = Client().get(AGENT + "bearer", HTTP_AUTHORIZATION=f"Bearer {_token(signing_key)}")
    assert response.status_code == 401
    assert _audits(caplog)[-1]["kind"] == "idp_jwt"
    assert _audits(caplog)[-1]["reason"] == "kind_not_accepted"
    assert jwks.fetches == 0


# --- refused, each audited once, nothing secret logged ----------------------------------------------------


def _refusal_cases() -> list[Any]:
    other = _rsa()
    return [
        pytest.param(lambda k: _token(k, aud="https://other.test/"), 401, "wrong_audience", id="wrong-audience"),
        pytest.param(lambda k: _token(k, exp=int(time.time()) - 10), 401, "expired", id="expired"),
        pytest.param(lambda k: _token(k, nbf=int(time.time()) + 120), 401, "not_yet_valid", id="not-yet-valid"),
        pytest.param(lambda k: _token(other), 401, "bad_signature", id="bad-signature"),
        pytest.param(lambda k: _token(k, kid="unknown"), 401, "unknown_key", id="unknown-kid"),
        pytest.param(lambda k: _token(k, kid=None), 401, "unknown_key", id="no-kid"),
        pytest.param(lambda k: _token(k, exp=None), 400, "malformed", id="no-exp"),
        pytest.param(lambda k: _token(k, aud=None), 400, "malformed", id="no-aud"),
        pytest.param(lambda k: _token(k, sub=None), 400, "malformed", id="no-user-claim"),
        pytest.param(
            lambda k: jwt.encode(_claims(), secrets.token_bytes(32), algorithm="HS256", headers={"kid": KID}),
            401,
            "bad_algorithm",
            id="hs256",
        ),
        pytest.param(
            lambda k: f"{_b64({'alg': 'none', 'kid': KID})}.{_b64(_claims())}.", 401, "bad_algorithm", id="none"
        ),
        pytest.param(
            lambda k: _token(k, sub="mallory"),
            401,
            "unknown_principal",
            id="unlinked-user",
        ),
    ]


@pytest.mark.spec("req-tap-auth-idp-jwt-3")
@pytest.mark.parametrize(("make", "status", "reason"), _refusal_cases())
def test_each_refusal_is_typed_and_audited_once(
    jwks: _Jwks, signing_key: Any, alice: Any, caplog: Any, make: Any, status: int, reason: str
) -> None:
    token = make(signing_key)
    response = _post(token)
    assert response.status_code == status
    if status == 401:
        assert response["WWW-Authenticate"] == idp_jwt.CHALLENGE
    audits = _audits(caplog)
    assert [(a["kind"], a["reason"], a["status"]) for a in audits] == [("idp_jwt", reason, status)]
    assert token not in caplog.text
    assert SUBJECT not in caplog.text


@pytest.mark.spec("req-tap-auth-idp-jwt-4")
def test_inactive_user_deactivated_link_and_no_delegation_are_refused(
    jwks: _Jwks, signing_key: Any, alice: Any, caplog: Any
) -> None:
    alice.groups.clear()
    assert _post(_token(signing_key)).status_code == 401
    assert _audits(caplog)[-1]["reason"] == "not_delegated"
    alice.groups.add(Group.objects.get(name="tap_agent_reader"))
    ExternalIdentity.objects.filter(user=alice).update(status=ExternalIdentityStatus.DEACTIVATED)
    assert _post(_token(signing_key)).status_code == 401
    assert _audits(caplog)[-1]["reason"] == "unknown_principal"
    ExternalIdentity.objects.filter(user=alice).update(status=ExternalIdentityStatus.ACTIVE)
    alice.is_active = False
    alice.save()
    assert _post(_token(signing_key)).status_code == 401
    assert _audits(caplog)[-1]["reason"] == "unknown_principal"


@pytest.mark.spec("req-tap-auth-idp-jwt-4")
def test_a_link_under_another_provider_type_does_not_count(jwks: _Jwks, signing_key: Any, alice: Any) -> None:
    ExternalIdentity.objects.filter(user=alice).update(provider_type="openid_connect")
    assert _post(_token(signing_key)).status_code == 401


@pytest.mark.spec("req-tap-auth-idp-jwt-3")
def test_a_token_in_the_query_is_refused(jwks: _Jwks, signing_key: Any, alice: Any, caplog: Any) -> None:
    response = Client().post(JWT + "call?access_token=x", HTTP_AUTHORIZATION=f"Bearer {_token(signing_key)}")
    assert response.status_code == 400
    assert _audits(caplog)[-1]["reason"] == "malformed"


# --- the key set ------------------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-auth-idp-jwt-6")
def test_jwks_is_fetched_only_from_the_configured_url_without_redirects(
    jwks: _Jwks, signing_key: Any, alice: Any
) -> None:
    assert _post(_token(signing_key)).status_code == 200
    assert [url for url, _ in jwks.seen] == [JWKS_URL]
    assert jwks.seen[0][1]["allow_redirects"] is False
    assert jwks.seen[0][1]["timeout"] == idp_jwt.JWKS_FETCH_TIMEOUT_SECONDS


@pytest.mark.spec("req-tap-auth-idp-jwt-6")
def test_jwks_is_cached_refetched_on_an_unknown_kid_and_after_its_lifetime(
    jwks: _Jwks, signing_key: Any, alice: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _post(_token(signing_key)).status_code == 200
    assert _post(_token(signing_key)).status_code == 200
    assert jwks.fetches == 1
    rotated = _rsa()
    jwks.publish("k2", rotated)
    assert _post(_token(rotated, kid="k2")).status_code == 200  # unknown kid: refetched at once
    assert jwks.fetches == 2
    # A second unknown kid in the same window is refused without a fetch (Q167c), even once published.
    jwks.publish("k3", rotated)
    assert _post(_token(rotated, kid="k3")).status_code == 401
    assert jwks.fetches == 2
    later = time.monotonic() + ISSUER_ENTRY["jwks_cache_seconds"] + 1
    monkeypatch.setattr(time, "monotonic", lambda: later)
    assert _post(_token(signing_key)).status_code == 200
    assert jwks.fetches == 3


@pytest.mark.spec("req-tap-auth-idp-jwt-6")
@pytest.mark.parametrize("failure", ["status", "redirect"])
def test_an_unreachable_or_redirecting_jwks_refuses_503(
    jwks: _Jwks, signing_key: Any, alice: Any, caplog: Any, failure: str
) -> None:
    if failure == "status":
        jwks.status = 500
    else:
        jwks.redirect = True
    assert _post(_token(signing_key)).status_code == 503
    assert _audits(caplog)[-1]["reason"] == "jwks_unavailable"


@pytest.mark.spec("req-tap-auth-idp-jwt-3")
def test_leeway_is_the_configured_value(jwks: _Jwks, signing_key: Any, alice: Any, settings: Any) -> None:
    settings.TAP_IDP_JWT_ISSUERS = [{**ISSUER_ENTRY, "leeway_seconds": 60}]
    assert _post(_token(signing_key, exp=int(time.time()) - 10)).status_code == 200
    assert _post(_token(signing_key, exp=int(time.time()) - 120)).status_code == 401


# --- boot ---------------------------------------------------------------------------------------------------


def _section(*issuers: dict[str, Any], providers: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    section: dict[str, Any] = {"description": "test", "idp_jwt": list(issuers)}
    if providers is not None:
        section["providers"] = providers
    return section


@pytest.mark.spec("req-tap-auth-idp-jwt-8")
@pytest.mark.parametrize("missing", idp_jwt.ISSUER_KEYS)
def test_every_issuer_field_is_required(missing: str) -> None:
    entry = {k: v for k, v in ISSUER_ENTRY.items() if k != missing}
    with pytest.raises(AuthBootError):
        validate_auth_section(_section(entry))


@pytest.mark.spec("req-tap-auth-idp-jwt-8")
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"issuer": "http://idp.example.test"}, "https"),
        ({"jwks_url": "http://idp.example.test/jwks"}, "https"),
        ({"scopes": []}, "empty"),
        ({"leeway_seconds": -1}, "negative"),
        ({"jwks_cache_seconds": 0}, "zero"),
    ],
)
def test_the_schema_refuses_unusable_values(change: dict[str, Any], reason: str) -> None:
    with pytest.raises(AuthBootError):
        validate_auth_section(_section({**ISSUER_ENTRY, **change}))


@pytest.mark.spec("req-tap-auth-idp-jwt-12")
def test_boot_accepts_an_issuer_whose_scopes_name_a_write_tools_capabilities() -> None:
    lines: list[str] = []
    check_idp_jwt(
        _section({**ISSUER_ENTRY, "scopes": ["grid.read", "grid.import_grift", "grid.delete"]}), echo=lines.append
    )
    assert any("grid.import_grift" in line for line in lines)


@pytest.mark.spec("req-tap-auth-idp-jwt-8")
def test_boot_refuses_a_scope_no_tool_declares_and_duplicate_or_colliding_ids() -> None:
    # grid.admin is a real capability that no registered agent tool declares, so it is in no vocabulary.
    with pytest.raises(AuthBootError, match="not capabilities a registered agent tool"):
        check_idp_jwt(_section({**ISSUER_ENTRY, "scopes": ["grid.admin"]}), echo=lambda _: None)
    with pytest.raises(AuthBootError, match="used twice"):
        check_idp_jwt(_section(ISSUER_ENTRY, {**ISSUER_ENTRY, "issuer": "https://b.test"}), echo=lambda _: None)
    with pytest.raises(AuthBootError, match="declared twice"):
        check_idp_jwt(_section(ISSUER_ENTRY, {**ISSUER_ENTRY, "id": "other"}), echo=lambda _: None)
    with pytest.raises(AuthBootError, match="used twice"):
        check_idp_jwt(_section(ISSUER_ENTRY, providers=[{"id": "teleport-test"}]), echo=lambda _: None)
    check_idp_jwt(_section(ISSUER_ENTRY), echo=lambda _: None)


@pytest.mark.spec("req-tap-auth-idp-jwt-8")
def test_settings_reader_keeps_only_complete_issuers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tap_auth import boot

    incomplete = {k: v for k, v in ISSUER_ENTRY.items() if k != "audience"}
    nested = {
        **ISSUER_ENTRY,
        "id": "nested",
        "email_match": {k: v for k, v in EMAIL_MATCH.items() if k != "email_verified_claim"},
    }
    not_object = {**ISSUER_ENTRY, "id": "not-object", "email_match": "email"}
    monkeypatch.setattr(
        boot, "read_auth_section", lambda _profile: _section(ISSUER_ENTRY, incomplete, nested, not_object)
    )
    assert boot.idp_jwt_for_settings("any") == [ISSUER_ENTRY]


# --- linking --------------------------------------------------------------------------------------------------


@pytest.fixture
def admin(django_user_model: Any) -> Any:
    user = django_user_model.objects.create_user(username="root-admin", password="x")
    user.groups.add(Group.objects.get(name="tap_admin"))  # holds auth.manage_users
    return user


def _link_cmd(**options: Any) -> None:
    call_command("link_external_identity", **{"as_user": "root-admin", "reason": "test", **options})


@pytest.mark.spec("req-tap-auth-idp-jwt-4")
def test_link_command_links_refuses_and_unlinks(
    django_user_model: Any, jwks: _Jwks, signing_key: Any, admin: Any, caplog: Any
) -> None:
    caplog.set_level(logging.WARNING, logger="tap_auth")
    bob = django_user_model.objects.create_user(username="bob", password="x")
    bob.groups.add(Group.objects.get(name="tap_agent_reader"))
    carol = django_user_model.objects.create_user(username="carol", password="x")
    with pytest.raises(CommandError, match="neither an auth.idp_jwt issuer nor a saml provider"):
        _link_cmd(provider="nope", subject="bob-sub", user_id=bob.pk)
    with pytest.raises(CommandError, match="never creates"):
        _link_cmd(provider="teleport-test", subject="bob-sub", user_id=999999)
    _link_cmd(provider="teleport-test", subject="bob-sub", user_id=bob.pk)
    assert _post(_token(signing_key, sub="bob-sub")).json()["user"] == "bob"
    assert "identity linked: kind=idp_jwt provider=teleport-test" in caplog.text and "actor=root-admin" in caplog.text
    with pytest.raises(CommandError, match="another user"):
        _link_cmd(provider="teleport-test", subject="bob-sub", user_id=carol.pk)
    call_command("unlink_external_identity", provider="teleport-test", subject="bob-sub", as_user="root-admin", reason="t")
    assert _post(_token(signing_key, sub="bob-sub")).status_code == 401
    _link_cmd(provider="teleport-test", subject="bob-sub", user_id=carol.pk)
    assert ExternalIdentity.objects.get(subject="bob-sub").user.username == "carol"
    assert "bob-sub" not in caplog.text


@pytest.mark.spec("req-tap-auth-idp-jwt-4")
def test_linking_needs_an_administrator(django_user_model: Any, admin: Any) -> None:
    bob = django_user_model.objects.create_user(username="bob", password="x")
    with pytest.raises(CommandError, match="lacks auth.manage_users"):
        call_command(
            "link_external_identity", provider="teleport-test", subject="s", user_id=bob.pk, as_user="bob", reason="t"
        )


@pytest.mark.spec("req-tap-auth-idp-jwt-4")
@pytest.mark.parametrize(("flag", "replacement"), [("--issuer", "--provider"), ("--user", "--user-id"), ("--unlink", "unlink_external_identity")])
def test_the_v0_8_0_flags_are_gone_and_name_their_replacement(flag: str, replacement: str) -> None:
    from tap_auth.management.commands.link_external_identity import Command

    with pytest.raises(SystemExit, match=replacement):
        Command().run_from_argv(["manage.py", "link_external_identity", flag, "x"])


# --- matching by a verified email (owner ruling Q166b) ------------------------------------------------------


@pytest.fixture
def email_issuer(settings: Any) -> None:
    settings.TAP_IDP_JWT_ISSUERS = [{**ISSUER_ENTRY, "email_match": dict(EMAIL_MATCH)}]


@pytest.fixture
def dana(django_user_model: Any) -> Any:
    user = django_user_model.objects.create_user(username="dana-tap", email="Dana@Example.test", password="x")
    user.groups.add(Group.objects.get(name="tap_agent_reader"))
    return user


@pytest.mark.spec("req-tap-auth-idp-jwt-9")
def test_a_verified_email_matches_an_existing_user(
    jwks: _Jwks, signing_key: Any, email_issuer: None, dana: Any, caplog: Any
) -> None:
    response = _post(_token(signing_key, sub="dana-sub", email="dana@example.test", email_verified=True))
    assert response.status_code == 200, response.content
    assert response.json()["user"] == "dana-tap"
    assert get_user_model().objects.filter(username="dana-tap").count() == 1  # no user created


@pytest.mark.spec("req-tap-auth-idp-jwt-10")
def test_the_first_email_match_writes_the_link_and_later_calls_use_it(
    jwks: _Jwks, signing_key: Any, email_issuer: None, dana: Any, settings: Any, caplog: Any
) -> None:
    caplog.set_level(logging.WARNING, logger="tap_auth")
    first = _post(_token(signing_key, sub="dana-sub", email="dana@example.test", email_verified=True))
    assert first.status_code == 200 and first.json()["user"] == "dana-tap"
    (link,) = ExternalIdentity.objects.filter(subject="dana-sub")
    issuer = idp_jwt.issuers()[0]
    assert (link.provider_id, link.provider_type, link.user, link.status) == (
        idp_jwt.link_provider_id(issuer),
        "idp_jwt",
        dana,
        ExternalIdentityStatus.ACTIVE,
    )
    assert "[e3a3]" in caplog.text and "reason='email_match'" in caplog.text
    # Later calls take the link, even with the email changed and the issuer's email_match removed.
    dana.email = "dana@elsewhere.test"
    dana.save(update_fields=["email"])
    settings.TAP_IDP_JWT_ISSUERS = [dict(ISSUER_ENTRY)]
    later = _post(_token(signing_key, sub="dana-sub"))
    assert later.status_code == 200 and later.json()["user"] == "dana-tap"
    assert ExternalIdentity.objects.filter(subject="dana-sub").count() == 1


@pytest.mark.spec("req-tap-auth-idp-jwt-10")
def test_a_refused_email_match_writes_no_link(
    jwks: _Jwks, signing_key: Any, email_issuer: None, dana: Any, caplog: Any
) -> None:
    """A match refused as not_delegated writes no link (AI review, PR# 2016 - tap); a later admitted call does."""
    groups = list(dana.groups.all())
    dana.groups.clear()
    token = _token(signing_key, sub="dana-sub", email="dana@example.test", email_verified=True)
    assert _post(token).status_code == 401
    assert _audits(caplog)[-1]["reason"] == "not_delegated"
    assert not ExternalIdentity.objects.filter(subject="dana-sub").exists()
    dana.groups.add(*groups)
    assert _post(token).status_code == 200
    assert ExternalIdentity.objects.filter(subject="dana-sub").count() == 1


@pytest.mark.spec("req-tap-auth-idp-jwt-10")
def test_an_unlinked_caller_is_never_re_joined_by_email(
    jwks: _Jwks, signing_key: Any, email_issuer: None, dana: Any, caplog: Any
) -> None:
    token = _token(signing_key, sub="dana-sub", email="dana@example.test", email_verified=True)
    assert _post(token).status_code == 200
    ExternalIdentity.objects.filter(subject="dana-sub").update(status=ExternalIdentityStatus.DEACTIVATED)
    assert _post(token).status_code == 401
    assert _audits(caplog)[-1]["credential_handle"].startswith("teleport-test:link:")
    assert ExternalIdentity.objects.get(subject="dana-sub").status == ExternalIdentityStatus.DEACTIVATED


@pytest.mark.spec("req-tap-auth-idp-jwt-9")
@pytest.mark.parametrize(
    "claims",
    [
        pytest.param({"email": "dana@example.test"}, id="no-verified-flag"),
        pytest.param({"email": "dana@example.test", "email_verified": False}, id="verified-false"),
        pytest.param({"email": "dana@example.test", "email_verified": "yes"}, id="verified-not-true"),
        pytest.param({"email_verified": True}, id="no-email"),
        pytest.param({"email": "dana@elsewhere.test", "email_verified": True}, id="domain-not-allowed"),
        pytest.param({"mail": "dana@example.test", "verified": True}, id="other-claim-names-not-guessed"),
    ],
)
def test_an_email_that_is_not_verified_or_not_allowed_is_refused(
    jwks: _Jwks, signing_key: Any, email_issuer: None, dana: Any, caplog: Any, claims: dict[str, Any]
) -> None:
    assert _post(_token(signing_key, sub="dana-sub", **claims)).status_code == 401
    audit = _audits(caplog)[-1]
    assert audit["reason"] == "unknown_principal"
    assert audit["credential_handle"].startswith("teleport-test:none:")
    assert "dana@" not in caplog.text.lower()


@pytest.mark.spec("req-tap-auth-idp-jwt-9")
def test_allowed_emails_narrows_within_the_domain(jwks: _Jwks, signing_key: Any, settings: Any, dana: Any) -> None:
    settings.TAP_IDP_JWT_ISSUERS = [
        {**ISSUER_ENTRY, "email_match": {**EMAIL_MATCH, "allowed_emails": ["someone-else@example.test"]}}
    ]
    assert _post(_token(signing_key, sub="d", email="dana@example.test", email_verified=True)).status_code == 401


@pytest.mark.spec("req-tap-auth-idp-jwt-9")
def test_email_match_off_means_links_only(jwks: _Jwks, signing_key: Any, dana: Any) -> None:
    assert _post(_token(signing_key, sub="d", email="dana@example.test", email_verified=True)).status_code == 401


@pytest.mark.spec("req-tap-auth-idp-jwt-9")
def test_an_email_shared_by_two_active_users_matches_neither(
    jwks: _Jwks, signing_key: Any, email_issuer: None, dana: Any, django_user_model: Any
) -> None:
    django_user_model.objects.create_user(username="dana-two", email="dana@example.test", password="x")
    assert _post(_token(signing_key, sub="d", email="dana@example.test", email_verified=True)).status_code == 401


@pytest.mark.spec("req-tap-auth-idp-jwt-9")
def test_a_link_wins_over_an_email_match_and_is_recorded(
    jwks: _Jwks, signing_key: Any, email_issuer: None, alice: Any, dana: Any, caplog: Any
) -> None:
    """alice is linked to SUBJECT; the token also carries dana's verified email. The link decides."""
    token = _token(signing_key, email="dana@example.test", email_verified=True)
    assert _post(token).json()["user"] == "alice-tap"
    alice.groups.clear()  # refused after matching, so the audit shows which path matched
    assert _post(token).status_code == 401
    assert _audits(caplog)[-1]["credential_handle"].startswith("teleport-test:link:")


@pytest.mark.spec("req-tap-auth-idp-jwt-9")
def test_a_deactivated_link_is_not_bypassed_by_the_email(
    jwks: _Jwks, signing_key: Any, email_issuer: None, alice: Any, dana: Any, caplog: Any
) -> None:
    ExternalIdentity.objects.filter(user=alice).update(status=ExternalIdentityStatus.DEACTIVATED)
    assert _post(_token(signing_key, email="dana@example.test", email_verified=True)).status_code == 401
    assert _audits(caplog)[-1]["credential_handle"].startswith("teleport-test:link:")


@pytest.mark.spec("req-tap-auth-idp-jwt-8")
@pytest.mark.parametrize(
    "email_match",
    [
        pytest.param({k: v for k, v in EMAIL_MATCH.items() if k != "email_verified_claim"}, id="no-verified-claim"),
        pytest.param({k: v for k, v in EMAIL_MATCH.items() if k != "email_claim"}, id="no-email-claim"),
        pytest.param({**EMAIL_MATCH, "allowed_domains": []}, id="empty-domains"),
        pytest.param({k: v for k, v in EMAIL_MATCH.items() if k != "allowed_emails"}, id="no-allowed-emails"),
    ],
)
def test_email_match_states_every_field(email_match: dict[str, Any]) -> None:
    with pytest.raises(AuthBootError):
        validate_auth_section(_section({**ISSUER_ENTRY, "email_match": email_match}))
    validate_auth_section(_section({**ISSUER_ENTRY, "email_match": dict(EMAIL_MATCH)}))


# --- PR #1991 review, round 1 -------------------------------------------------------------------------------


def _nested(depth: int) -> str:
    return base64.urlsafe_b64encode(("[" * depth + "]" * depth).encode()).rstrip(b"=").decode()


@pytest.mark.spec("req-tap-auth-idp-jwt-2")
def test_a_payload_nested_too_deep_is_not_routed_and_never_a_500(jwks: _Jwks, caplog: Any) -> None:
    token = f"{_b64({'alg': 'RS256', 'kid': KID})}.{_nested(200_000)}.sig"
    assert route_credentials.header_kind(_FakeRequest(token), None) == "oauth_bearer"
    assert _post(token).status_code == 401
    assert _audits(caplog)[-1]["kind"] == "oauth_bearer"


@pytest.mark.spec("req-tap-auth-idp-jwt-3")
def test_a_header_nested_too_deep_is_malformed_not_a_500(jwks: _Jwks, caplog: Any) -> None:
    token = f"{_nested(200_000)}.{_b64(_claims())}.sig"
    assert _post(token).status_code == 400
    assert _audits(caplog)[-1]["reason"] == "malformed"


@pytest.mark.spec("req-tap-auth-idp-jwt-4")
def test_links_do_not_carry_over_when_an_id_is_pointed_at_another_issuer(
    jwks: _Jwks, alice: Any, settings: Any
) -> None:
    other_issuer = "https://other-idp.example.test"
    settings.TAP_IDP_JWT_ISSUERS = [{**ISSUER_ENTRY, "issuer": other_issuer}]
    other_key = _rsa()
    jwks.publish(KID, other_key)
    token = jwt.encode(_claims(iss=other_issuer), other_key, algorithm="RS256", headers={"kid": KID})
    assert _post(token).status_code == 401  # alice's link was made under the first issuer


@pytest.mark.spec("req-tap-auth-idp-jwt-4")
def test_unlink_never_touches_a_row_of_another_provider_type(alice: Any, admin: Any) -> None:
    ExternalIdentity.objects.filter(user=alice).update(provider_type="openid_connect")
    with pytest.raises(CommandError, match="not linked"):
        call_command("unlink_external_identity", provider="teleport-test", subject=SUBJECT, as_user="root-admin", reason="t")
    assert ExternalIdentity.objects.get(user=alice).status == ExternalIdentityStatus.ACTIVE


@pytest.mark.spec("req-tap-auth-idp-jwt-6")
def test_a_slow_jwks_for_one_issuer_never_delays_another_issuers_warm_key(
    monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    import threading

    import requests

    slow_url = "https://slow.example.test/jwks"
    key = _rsa()
    released = threading.Event()
    fast = _Jwks()
    fast.publish(KID, key)

    def get(url: str, **kwargs: Any) -> Any:
        if url == slow_url:
            released.wait(timeout=10)
        return fast.get(url, **kwargs)

    monkeypatch.setattr(requests, "get", get)
    settings.TAP_IDP_JWT_ISSUERS = [
        dict(ISSUER_ENTRY),
        {**ISSUER_ENTRY, "id": "slow", "issuer": "https://slow.example.test", "jwks_url": slow_url},
    ]
    warm, slow = idp_jwt.issuers()
    assert idp_jwt._signing_key(warm, KID) is not None  # warm the first issuer
    blocked = threading.Thread(target=idp_jwt._signing_key, args=(slow, KID))
    blocked.start()
    try:
        started = time.monotonic()
        assert idp_jwt._signing_key(warm, KID) is not None
        assert time.monotonic() - started < 1
        assert blocked.is_alive()  # the slow issuer's fetch is still waiting
    finally:
        released.set()
        blocked.join(timeout=10)


@pytest.mark.spec("req-tap-auth-idp-jwt-6")
def test_a_failed_unknown_kid_refetch_still_counts_against_the_window(
    jwks: _Jwks, signing_key: Any, alice: Any
) -> None:
    assert _post(_token(signing_key)).status_code == 200  # warm
    jwks.status = 500
    assert _post(_token(signing_key, kid="k-missing")).status_code == 503
    assert jwks.fetches == 2
    assert _post(_token(signing_key, kid="k-other")).status_code == 401  # within the window: no fetch
    assert jwks.fetches == 2
    assert _post(_token(signing_key)).status_code == 200  # the warm key still serves


@pytest.mark.spec("req-tap-auth-idp-jwt-4")
def test_links_do_not_carry_over_when_the_user_claim_changes(
    jwks: _Jwks, signing_key: Any, alice: Any, settings: Any
) -> None:
    settings.TAP_IDP_JWT_ISSUERS = [{**ISSUER_ENTRY, "user_claim": "preferred_username"}]
    assert _post(_token(signing_key, preferred_username=SUBJECT)).status_code == 401


@pytest.mark.spec("req-tap-auth-idp-jwt-6")
@pytest.mark.parametrize(
    ("key_ops", "usable"),
    [
        (None, True),
        (["verify"], True),
        (["sign", "verify"], True),
        (["encrypt"], False),
        ([], False),
        ("verify", False),
    ],
)
def test_published_key_ops_restrict_the_key(key_ops: Any, usable: bool) -> None:
    jwk = {**json.loads(RSAAlgorithm.to_jwk(_rsa().public_key())), "kid": KID}
    if key_ops is not None:
        jwk["key_ops"] = key_ops
    assert (idp_jwt._rsa_signing_key(jwk) is not None) is usable


# --- review-mop-up tap#1998 -----------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-auth-idp-jwt-6")
def test_a_key_set_nested_too_deep_is_jwks_unavailable(
    jwks: _Jwks, signing_key: Any, alice: Any, caplog: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import requests

    class _Deep:
        status_code = 200

        @staticmethod
        def json() -> Any:
            raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(requests, "get", lambda url, **kwargs: _Deep())
    assert _post(_token(signing_key)).status_code == 503
    assert [a["reason"] for a in _audits(caplog)] == ["jwks_unavailable"]


@pytest.mark.spec("req-tap-auth-idp-jwt-8")
@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"scopes": None}, id="scopes-null"),
        pytest.param({"leeway_seconds": "0"}, id="leeway-string"),
        pytest.param({"issuer": 7}, id="issuer-int"),
        pytest.param({"email_match": {**EMAIL_MATCH, "allowed_domains": "example.test"}}, id="domains-string"),
    ],
)
def test_settings_reader_drops_an_ill_typed_issuer(monkeypatch: pytest.MonkeyPatch, change: dict[str, Any]) -> None:
    from tap_auth import boot

    bad = {**ISSUER_ENTRY, "id": "bad", **change}
    monkeypatch.setattr(boot, "read_auth_section", lambda _profile: _section(ISSUER_ENTRY, bad))
    assert boot.idp_jwt_for_settings("any") == [ISSUER_ENTRY]


@pytest.mark.spec("req-tap-auth-idp-jwt-6")
def test_an_explicit_null_key_ops_is_a_restriction_not_an_omission() -> None:
    jwk = {**json.loads(RSAAlgorithm.to_jwk(_rsa().public_key())), "kid": KID, "key_ops": None}
    assert idp_jwt._rsa_signing_key(jwk) is None


# --- the issuer vouches for the email (owner ruling Q178a) ------------------------------------------------------

VOUCHED_MATCH: dict[str, Any] = {
    "email_claim": "email",
    "issuer_vouches_for_email": True,
    "allowed_domains": ["example.test"],
    "allowed_emails": [],
}


@pytest.fixture
def vouching_issuer(settings: Any) -> None:
    settings.TAP_IDP_JWT_ISSUERS = [{**ISSUER_ENTRY, "email_match": dict(VOUCHED_MATCH)}]


@pytest.mark.spec("req-tap-auth-idp-jwt-11")
def test_a_vouching_issuer_matches_an_email_without_a_verified_flag(
    jwks: _Jwks, signing_key: Any, vouching_issuer: None, dana: Any
) -> None:
    response = _post(_token(signing_key, sub="dana-sub", email="dana@example.test"))
    assert response.status_code == 200, response.content
    assert response.json()["user"] == "dana-tap"
    # The first match writes the link (req-tap-auth-idp-jwt-10), with or without a verified flag.
    assert ExternalIdentity.objects.filter(subject="dana-sub", user=dana, status=ExternalIdentityStatus.ACTIVE).count() == 1


@pytest.mark.spec("req-tap-auth-idp-jwt-11")
@pytest.mark.parametrize(
    "email",
    [
        pytest.param("dana@elsewhere.test", id="domain-not-allowed"),
        pytest.param(None, id="no-email"),
    ],
)
def test_a_vouching_issuer_keeps_every_other_email_rule(
    jwks: _Jwks,
    signing_key: Any,
    vouching_issuer: None,
    dana: Any,
    django_user_model: Any,
    settings: Any,
    caplog: Any,
    email: str | None,
) -> None:
    # An eligible user really holds the out-of-domain address, so a 401 is the allow-list refusing,
    # not a missing user (PR #2009 review, round 2).
    outsider = django_user_model.objects.create_user(username="erin-tap", email="dana@elsewhere.test", password="x")
    outsider.groups.add(Group.objects.get(name="tap_agent_reader"))
    response = _post(_token(signing_key, sub="d", email=email))
    assert response.status_code == 401, response.content
    assert _audits(caplog)[-1]["reason"] == "unknown_principal"
    assert not ExternalIdentity.objects.filter(subject="d").exists()
    if email is not None:
        # Control: the same token matches once the allow-list takes the domain.
        settings.TAP_IDP_JWT_ISSUERS = [
            {**ISSUER_ENTRY, "email_match": {**VOUCHED_MATCH, "allowed_domains": ["example.test", "elsewhere.test"]}}
        ]
        allowed = _post(_token(signing_key, sub="d", email=email))
        assert allowed.status_code == 200, allowed.content
        assert allowed.json()["user"] == "erin-tap"


@pytest.mark.spec("req-tap-auth-idp-jwt-11")
def test_a_vouching_issuer_refuses_a_shared_email(
    jwks: _Jwks, signing_key: Any, vouching_issuer: None, dana: Any, django_user_model: Any
) -> None:
    django_user_model.objects.create_user(username="dana-two", email="dana@example.test", password="x")
    assert _post(_token(signing_key, sub="d", email="dana@example.test")).status_code == 401


@pytest.mark.spec("req-tap-auth-idp-jwt-11")
def test_with_a_vouching_issuer_a_link_still_wins_and_a_deactivated_link_still_stops(
    jwks: _Jwks, signing_key: Any, vouching_issuer: None, alice: Any, dana: Any
) -> None:
    token = _token(signing_key, email="dana@example.test")
    assert _post(token).json()["user"] == "alice-tap"
    ExternalIdentity.objects.filter(user=alice).update(status=ExternalIdentityStatus.DEACTIVATED)
    assert _post(token).status_code == 401


@pytest.mark.spec("req-tap-auth-idp-jwt-11")
@pytest.mark.parametrize(
    "email_match",
    [
        pytest.param({**VOUCHED_MATCH, "email_verified_claim": "email_verified"}, id="both"),
        pytest.param({k: v for k, v in VOUCHED_MATCH.items() if k != "issuer_vouches_for_email"}, id="neither"),
        pytest.param({**VOUCHED_MATCH, "issuer_vouches_for_email": False}, id="vouch-false"),
        pytest.param({**VOUCHED_MATCH, "issuer_vouches_for_email": "true"}, id="vouch-string"),
    ],
)
def test_exactly_one_way_of_verifying_the_email_is_stated(email_match: dict[str, Any]) -> None:
    with pytest.raises(AuthBootError):
        validate_auth_section(_section({**ISSUER_ENTRY, "email_match": email_match}))
    validate_auth_section(_section({**ISSUER_ENTRY, "email_match": dict(VOUCHED_MATCH)}))
