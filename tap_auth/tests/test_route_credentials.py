"""Pluggable authentication: the mount registry, the credential middleware and ``Accepts`` (contract #2).

The contract is tap#1766 comment 7462514241 plus the AUD1-AUD6 amendment (George, Q8). The URLConf is
``tap_auth.tests.credential_api``, which mounts three routers the way tap_api will.
"""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.utils import timezone

from tap_auth import bearer_routes, route_credentials
from tap_auth.agent_tokens import SERVER_OFF_CHALLENGE
from tap_auth.audit import MESSAGE_CODE
from tap_auth.ninja_auth import Accepts
from tap_auth.signed_request import SignedRequestScheme, sign

pytestmark = pytest.mark.django_db

ORIGIN = "http://localhost:8090"
AUDIENCE = ORIGIN + "/api/"
AGENT = "/api/agentapp/"
SIGNED = "/api/signedapp/"
SIGNED_HEADER = "X-Test-Signature"
SIGNED_CHALLENGE = 'HMAC-SHA256 realm="signedapp", header="X-Test-Signature"'
_LEAK_CANARY = "tap-auth-leak-canary-0123456789abcdef"
_KEY_CANARY = "tap-auth-hmac-canary-key"
ACTOR_KEY = "tap_cares.receiver"


@pytest.fixture
def switches() -> dict[str, bool]:
    return {AGENT: True, SIGNED: True}


@pytest.fixture
def scheme() -> SignedRequestScheme:
    return SignedRequestScheme(
        header=SIGNED_HEADER,
        prefix="sha256=",
        challenge=SIGNED_CHALLENGE,
        key_secret="signedapp:hmac_key",
        key_kind="signedapp_hmac_key",
        key_field="hmac_key",
        max_body_bytes=64,
        actor=ACTOR_KEY,
    )


@pytest.fixture(autouse=True)
def wired(settings: Any, switches: dict[str, bool], scheme: SignedRequestScheme, tmp_path: Path) -> Iterator[None]:
    settings.ROOT_URLCONF = "tap_auth.tests.credential_api"
    settings.TAP_AGENT_OAUTH = {"enabled": True}
    settings.TAP_PASSKEY_ORIGIN = ORIGIN
    settings.TAP_SECRETS_ROOT = str(tmp_path)
    _write_key(tmp_path, kind="signedapp_hmac_key", value=_KEY_CANARY)
    saved = route_credentials._reset_for_tests()
    route_credentials.register_mount_credentials(
        AGENT, kinds=["session", "oauth_bearer"], is_serving=lambda: switches[AGENT], signed_request=None
    )
    route_credentials.register_mount_credentials(
        SIGNED, kinds=["signed_request"], is_serving=lambda: switches[SIGNED], signed_request=scheme
    )
    try:
        yield
    finally:
        route_credentials._restore_for_tests(saved)


def _write_key(root: Path, *, kind: str, value: str) -> None:
    doc = {
        "scope": "signedapp",
        "key": "hmac_key",
        "kind": kind,
        "description": "test HMAC key",
        "data": {"hmac_key": value},
    }
    (root / "hmac_key.secret.json").write_text(json.dumps(doc))


@pytest.fixture
def human(django_user_model: Any) -> Any:
    return django_user_model.objects.create_user(username="human", password="x")


@pytest.fixture
def agent_user(django_user_model: Any) -> Any:
    from django.contrib.auth.models import Group

    owner = django_user_model.objects.create_user(username="agent-owner", password="y")
    owner.groups.add(Group.objects.get(name="tap_agent_reader"))  # holds ai.delegate
    return owner


@pytest.fixture
def actor() -> Any:
    user_model = get_user_model()
    existing = user_model.objects.filter(tap_builtin_key=ACTOR_KEY).first()
    if existing is not None:
        return existing
    return user_model.objects.create_user(username="receiver-actor", tap_builtin_key=ACTOR_KEY)


def _token(user: Any, *, resources: list[str] | None = None, expires_in: int = 600, value: str = _LEAK_CANARY) -> Any:
    from allauth.idp.oidc.models import Client as OAuthClient
    from allauth.idp.oidc.models import Token

    client = OAuthClient.objects.create(name="test agent", type=OAuthClient.Type.PUBLIC)
    token = Token(
        client=client,
        user=user,
        type=Token.Type.ACCESS_TOKEN,
        expires_at=timezone.now() + timedelta(seconds=expires_in),
    )
    token.set_value(value)
    token.set_user_auth_hash()
    token.set_scopes(["grid.read"])
    token.set_resources([AUDIENCE] if resources is None else resources)
    token.save()
    return token


def _bearer(value: str = _LEAK_CANARY) -> dict[str, Any]:
    return {"HTTP_AUTHORIZATION": f"Bearer {value}"}


def _audits(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [r.__dict__["message_data"] for r in caplog.records if getattr(r, "message_code", None) == MESSAGE_CODE]


@pytest.fixture(autouse=True)
def _capture(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="tap_auth")


# --- the registry ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mount", "kinds", "error"),
    [
        ("/api/agentapp", ["oauth_bearer"], ValueError),
        ("/api/a/b/", ["oauth_bearer"], ValueError),
        ("/other/x/", ["oauth_bearer"], ValueError),
        ("/api/x/", ["api_key"], ValueError),
        ("/api/x/", ["session"], ValueError),
        ("/api/x/", [], ValueError),
        (AGENT, ["oauth_bearer"], ValueError),  # duplicate
    ],
)
def test_register_refuses(mount: str, kinds: list[str], error: type[Exception]) -> None:
    with pytest.raises(error):
        route_credentials.register_mount_credentials(mount, kinds=kinds, is_serving=lambda: True, signed_request=None)


def test_register_requires_the_scheme_exactly_with_signed_request(scheme: SignedRequestScheme) -> None:
    with pytest.raises(ValueError, match="signed_request scheme"):
        route_credentials.register_mount_credentials(
            "/api/x/", kinds=["signed_request"], is_serving=lambda: True, signed_request=None
        )
    with pytest.raises(ValueError, match="signed_request scheme"):
        route_credentials.register_mount_credentials(
            "/api/y/", kinds=["oauth_bearer"], is_serving=lambda: True, signed_request=scheme
        )


def test_bearer_mount_lands_in_the_bearer_registry(switches: dict[str, bool]) -> None:
    assert bearer_routes.is_serving_bearer_path(AGENT)
    assert not bearer_routes.is_serving_bearer_path(SIGNED)
    switches[AGENT] = False
    assert not bearer_routes.is_serving_bearer_path(AGENT)


def test_mount_for_path_is_the_longest_prefix() -> None:
    route_credentials.register_mount_credentials(
        "/api/agentapp_x/", kinds=["oauth_bearer"], is_serving=lambda: True, signed_request=None
    )
    found = route_credentials.mount_for_path("/api/agentapp_x/thing")
    assert found is not None and found.mount == "/api/agentapp_x/"
    found = route_credentials.mount_for_path("/api/agentapp/thing")
    assert found is not None and found.mount == AGENT
    assert route_credentials.mount_for_path("/api/plainapp/thing") is None


def test_accepts_refuses_unknown_empty_and_repeated_kinds() -> None:
    for kinds in [(), ("api_key",), ("session", "session")]:
        with pytest.raises(ValueError):
            Accepts(*kinds)
    assert Accepts("session", "oauth_bearer").credential_kinds == frozenset({"session", "oauth_bearer"})


# --- OAuth bearer ---------------------------------------------------------------------------------


def test_valid_bearer_serves_the_token_user(agent_user: Any) -> None:
    _token(agent_user)
    response = Client().get(AGENT + "bearer", **_bearer())
    assert response.status_code == 200, response.content
    assert response.json() == {"user": "agent-owner", "kind": "oauth_bearer"}


def test_bearer_wins_over_a_session_and_the_session_user_is_never_evaluated(
    agent_user: Any, human: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hard-things gap (j): an explicit credential means the session user is not even loaded."""
    _token(agent_user)
    client = Client()
    client.force_login(human)

    def _forbidden(request: Any) -> Any:
        raise AssertionError("the session user was evaluated on an explicit-credential request")

    monkeypatch.setattr("django.contrib.auth.middleware.get_user", _forbidden)
    response = client.get(AGENT + "bearer", **_bearer())
    assert response.status_code == 200, response.content
    assert response.json()["user"] == "agent-owner"


def test_bearer_post_needs_no_csrf_token_but_a_session_post_does(agent_user: Any, human: Any) -> None:
    _token(agent_user)
    client = Client(enforce_csrf_checks=True)
    client.force_login(human)
    assert client.post(AGENT + "bearer", **_bearer()).status_code == 200
    assert client.post(AGENT + "session").status_code == 403


@pytest.mark.parametrize(
    ("make", "header", "status", "reason", "error"),
    [
        ("expired", None, 401, "expired", "invalid_token"),
        ("wrong_audience", None, 401, "wrong_audience", "invalid_token"),
        ("none", None, 401, "revoked", "invalid_token"),
        ("ok", "Bearer not a token!", 400, "malformed", "invalid_request"),
    ],
)
def test_bearer_failures_are_answered_and_audited(
    agent_user: Any,
    caplog: pytest.LogCaptureFixture,
    make: str,
    header: str | None,
    status: int,
    reason: str,
    error: str,
) -> None:
    if make == "expired":
        _token(agent_user, expires_in=-1)
    elif make == "wrong_audience":
        _token(agent_user, resources=[ORIGIN + "/api/mcp/"])  # a per-mount audience is no longer accepted (AUD1)
    elif make == "ok":
        _token(agent_user)
    response = Client().get(AGENT + "bearer", HTTP_AUTHORIZATION=header or f"Bearer {_LEAK_CANARY}")
    assert response.status_code == status
    challenge = response["WWW-Authenticate"]
    assert challenge.startswith(f'Bearer resource_metadata="{ORIGIN}/.well-known/oauth-protected-resource{AGENT}"')
    assert f'error="{error}"' in challenge
    assert not response.cookies
    [audit] = _audits(caplog)
    assert audit["kind"] == "oauth_bearer" and audit["reason"] == reason and audit["status"] == status
    assert audit["mount"] == AGENT and audit["path"] == AGENT + "bearer"
    assert _LEAK_CANARY not in caplog.text and _LEAK_CANARY not in json.dumps(_audits(caplog))


def test_query_token_is_malformed(agent_user: Any) -> None:
    _token(agent_user)
    response = Client().get(AGENT + "bearer", {"access_token": _LEAK_CANARY})
    assert response.status_code == 400


def test_server_off_answers_the_server_off_challenge(settings: Any, agent_user: Any) -> None:
    _token(agent_user)
    settings.TAP_AGENT_OAUTH = {}
    response = Client().get(AGENT + "bearer", **_bearer())
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == SERVER_OFF_CHALLENGE


def test_anonymous_on_a_bearer_operation_gets_the_discovery_challenge(caplog: pytest.LogCaptureFixture) -> None:
    response = Client().get(AGENT + "bearer")
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == (
        f'Bearer resource_metadata="{ORIGIN}/.well-known/oauth-protected-resource{AGENT}"'
    )
    assert _audits(caplog) == []  # nothing was presented


def test_bearer_on_a_session_only_operation_is_refused_and_audited(
    agent_user: Any, human: Any, caplog: pytest.LogCaptureFixture
) -> None:
    _token(agent_user)
    client = Client()
    client.force_login(human)
    response = client.get(AGENT + "session", **_bearer())
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == 'Bearer error="invalid_token"'
    [audit] = _audits(caplog)
    assert audit["reason"] == "kind_not_accepted"


def test_bearer_on_an_unregistered_mount_is_never_ignored(
    agent_user: Any, human: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """A token sent to a session-only app is refused, not silently served from the session cookie."""
    _token(agent_user)
    client = Client()
    client.force_login(human)
    assert client.get("/api/plainapp/thing").json()["user"] == "human"
    response = client.get("/api/plainapp/thing", **_bearer())
    assert response.status_code == 401
    [audit] = _audits(caplog)
    assert audit["reason"] == "kind_not_accepted" and audit["mount"] == ""


def test_any_authorization_header_is_an_explicit_credential(human: Any) -> None:
    client = Client()
    client.force_login(human)
    response = client.get(AGENT + "mixed", HTTP_AUTHORIZATION="Basic aGk6dGhlcmU=")
    assert response.status_code == 401


def test_a_kind_the_mount_does_not_accept_is_refused_by_the_middleware(
    agent_user: Any, caplog: pytest.LogCaptureFixture
) -> None:
    _token(agent_user)
    response = Client().post(SIGNED + "hook", **_bearer())
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == 'Bearer error="invalid_token"'
    [audit] = _audits(caplog)
    assert audit["reason"] == "kind_not_accepted" and audit["mount"] == SIGNED


# --- a mount that is off --------------------------------------------------------------------------


def test_off_mount(switches: dict[str, bool], agent_user: Any, human: Any, caplog: pytest.LogCaptureFixture) -> None:
    _token(agent_user)
    switches[AGENT] = False
    anonymous = Client()
    session = Client()
    session.force_login(human)
    # A bearer-only operation is gone, for everyone.
    assert anonymous.get(AGENT + "bearer").status_code == 404
    assert anonymous.get(AGENT + "bearer", **_bearer()).status_code == 404
    # A logged-in human still reaches session and mixed operations.
    assert session.get(AGENT + "session").status_code == 200
    assert session.get(AGENT + "mixed").json() == {"user": "human", "kind": "session"}
    # A token on a mixed operation is a 404 with no audit; on a session-only one, a 401 with one (AM2).
    assert session.get(AGENT + "mixed", **_bearer()).status_code == 404
    assert _audits(caplog) == []
    assert session.get(AGENT + "session", **_bearer()).status_code == 401
    [audit] = _audits(caplog)
    assert audit["reason"] == "kind_not_accepted"


# --- signed requests ------------------------------------------------------------------------------


def _signed_post(body: bytes, signature: str | None, *, content_type: str = "application/json", **extra: Any) -> Any:
    headers: dict[str, Any] = {} if signature is None else {"HTTP_X_TEST_SIGNATURE": signature}
    return Client().post(SIGNED + "hook", data=body, content_type=content_type, **headers, **extra)


def test_valid_signature_runs_as_the_declared_actor(actor: Any) -> None:
    body = b'{"message": "hi"}'
    response = _signed_post(body, sign(_KEY_CANARY, body, prefix="sha256="))
    assert response.status_code == 200, response.content
    assert response.json() == {"user": actor.get_username(), "kind": "signed_request"}


def test_signed_post_needs_no_csrf_token(actor: Any, human: Any) -> None:
    body = b"{}"
    client = Client(enforce_csrf_checks=True)
    client.force_login(human)
    response = client.post(
        SIGNED + "hook",
        data=body,
        content_type="application/json",
        HTTP_X_TEST_SIGNATURE=sign(_KEY_CANARY, body, prefix="sha256="),
    )
    assert response.status_code == 200


def test_missing_signature_gets_the_scheme_challenge(caplog: pytest.LogCaptureFixture) -> None:
    response = _signed_post(b"{}", None)
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == SIGNED_CHALLENGE
    assert _audits(caplog) == []


@pytest.mark.parametrize(
    ("signature", "body", "status", "reason"),
    [
        ("sha256=" + "0" * 64, b"{}", 401, "bad_signature"),
        ("sha256=XYZ", b"{}", 401, "malformed"),
        ("md5=" + "0" * 64, b"{}", 401, "malformed"),
        ("sha256=" + "0" * 64, b"x" * 65, 413, "body_too_large"),
    ],
)
def test_signed_failures_are_answered_and_audited(
    actor: Any, caplog: pytest.LogCaptureFixture, signature: str, body: bytes, status: int, reason: str
) -> None:
    response = _signed_post(body, signature)
    assert response.status_code == status
    if status == 401:
        assert response["WWW-Authenticate"] == SIGNED_CHALLENGE
    [audit] = _audits(caplog)
    assert audit["kind"] == "signed_request" and audit["reason"] == reason
    assert audit["credential_handle"] == "signedapp:hmac_key"
    assert _KEY_CANARY not in caplog.text


def test_an_oversize_body_is_refused_before_it_is_read(actor: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from django.core.handlers.wsgi import WSGIRequest

    def _read(self: Any) -> bytes:
        raise AssertionError("the body was read before its length was checked")

    monkeypatch.setattr(WSGIRequest, "body", property(_read))
    assert _signed_post(b"x" * 65, "sha256=" + "0" * 64).status_code == 413


@pytest.mark.parametrize("kind", ["some_other_kind", None])
def test_an_unusable_key_is_a_sanitized_500(
    actor: Any, tmp_path: Path, caplog: pytest.LogCaptureFixture, kind: str | None
) -> None:
    if kind is None:
        _write_key(tmp_path, kind="signedapp_hmac_key", value="")  # an empty key anyone could sign with
    else:
        _write_key(tmp_path, kind=kind, value=_KEY_CANARY)
    body = b"{}"
    response = _signed_post(body, sign(_KEY_CANARY, body, prefix="sha256="))
    assert response.status_code == 500
    assert response.content == b""
    [audit] = _audits(caplog)
    assert audit["reason"] == "key_unavailable"


def test_a_missing_actor_is_a_sanitized_500(caplog: pytest.LogCaptureFixture) -> None:
    get_user_model().objects.filter(tap_builtin_key=ACTOR_KEY).update(is_active=False)
    body = b"{}"
    response = _signed_post(body, sign(_KEY_CANARY, body, prefix="sha256="))
    assert response.status_code == 500
    [audit] = _audits(caplog)
    assert audit["reason"] == "actor_unavailable"


def test_scheme_refuses_an_incomplete_or_dangerous_declaration(scheme: SignedRequestScheme) -> None:
    from dataclasses import replace

    changes: list[dict[str, Any]] = [
        {"header": "Authorization"},
        {"header": "bad header"},
        {"challenge": ""},
        {"key_secret": "nocolon"},
        {"key_kind": ""},
        {"key_field": ""},
        {"max_body_bytes": 0},
        {"max_body_bytes": True},
        {"actor": ""},
    ]
    for change in changes:
        with pytest.raises((ValueError, TypeError)):
            replace(scheme, **change)


# --- infrastructure faults ------------------------------------------------------------------------


def test_an_infrastructure_fault_is_a_sanitized_500(
    agent_user: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(_LEAK_CANARY)

    monkeypatch.setattr("tap_auth.agent_tokens.validate_access_token", _boom)
    response = Client().get(AGENT + "bearer", **_bearer())
    assert response.status_code == 500
    assert response.content == b""
    assert "RuntimeError" in caplog.text
    assert _LEAK_CANARY not in caplog.text


def test_refuse_explicit_credential_audits_and_returns_the_401(rf: Any, caplog: pytest.LogCaptureFixture) -> None:
    """The helper tap_api's /api/v1/ dispatch calls (contract #2 M7)."""
    from tap_auth.ninja_auth import INVALID_TOKEN_CHALLENGE, has_explicit_credential, refuse_explicit_credential

    request = rf.get("/api/v1/searches", HTTP_X_TEST_SIGNATURE="sha256=" + "0" * 64)
    assert has_explicit_credential(request)
    refused = refuse_explicit_credential(request, mount="/api/v1/")
    assert (refused.status, refused.challenge) == (401, INVALID_TOKEN_CHALLENGE)
    [audit] = _audits(caplog)
    assert audit == audit | {"kind": "signed_request", "reason": "kind_not_accepted", "mount": "/api/v1/"}
    assert not has_explicit_credential(rf.get("/api/v1/searches"))


class _CountingStream(io.BytesIO):
    """A request stream with no length limit of its own, as under ASGI or a chunked body."""

    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.taken = 0

    def read(self, size: int | None = -1) -> bytes:
        chunk = super().read(size)
        self.taken += len(chunk)
        return chunk


@pytest.mark.parametrize("declared", [None, "3"])
def test_the_read_is_bounded_without_or_despite_content_length(
    actor: Any, scheme: SignedRequestScheme, declared: str | None
) -> None:
    """Hard-things' condition on SR: a chunked body or an understated header never reads past cap + 1."""
    from django.http import HttpRequest

    from tap_auth.signed_request import verify

    body = b"y" * 500
    request = HttpRequest()
    request.method = "POST"
    stream = _CountingStream(body)
    request._stream = stream
    request.META = {"HTTP_X_TEST_SIGNATURE": sign(_KEY_CANARY, body, prefix="sha256=")}
    if declared is not None:
        request.META["CONTENT_LENGTH"] = declared
    verdict = verify(request, scheme)
    assert verdict.reason == "body_too_large" and verdict.status == 413
    assert stream.taken == scheme.max_body_bytes + 1


def test_a_body_within_the_cap_is_kept_for_the_view(actor: Any, scheme: SignedRequestScheme) -> None:
    from django.http import HttpRequest

    from tap_auth.signed_request import verify

    body = b'{"message": "hi"}'
    request = HttpRequest()
    request.method = "POST"
    request._stream = _CountingStream(body)
    request.META = {"HTTP_X_TEST_SIGNATURE": sign(_KEY_CANARY, body, prefix="sha256=")}
    assert verify(request, scheme).ok
    assert request.body == body


def test_an_empty_authorization_header_is_still_an_explicit_credential(human: Any) -> None:
    """Codex review, PR #1785: an empty header must not fall back to the session."""
    client = Client()
    client.force_login(human)
    assert client.get(AGENT + "mixed", HTTP_AUTHORIZATION="").status_code == 401
    assert client.get("/api/plainapp/thing", HTTP_AUTHORIZATION="").status_code == 401


def test_a_form_body_token_is_malformed_and_never_falls_back(
    agent_user: Any, human: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """Codex and Grok review, PR #1785: a token in a form body is refused, with or without a header."""
    _token(agent_user)
    client = Client()
    client.force_login(human)
    form: dict[str, Any] = {"data": f"access_token={_LEAK_CANARY}", "content_type": "application/x-www-form-urlencoded"}
    assert client.post(AGENT + "bearer", **form).status_code == 400
    assert client.post(AGENT + "bearer", **form, **_bearer()).status_code == 400
    # The mount accepts bearer, so the middleware refuses the body token before any operation runs.
    assert client.post(AGENT + "session", **form).status_code == 400
    assert _LEAK_CANARY not in caplog.text


def test_a_signed_mounts_form_body_is_never_parsed_before_its_bounded_read(
    actor: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex and Grok review round 2, PR #1785: the form-token check must not read a signed mount's body."""
    from django.core.handlers.wsgi import WSGIRequest

    def _parsed(self: Any) -> Any:
        raise AssertionError("the form body was parsed before the signed-request cap")

    monkeypatch.setattr(WSGIRequest, "POST", property(_parsed))
    body = b"access_token=" + b"x" * 80
    response = _signed_post(
        body, sign(_KEY_CANARY, body, prefix="sha256="), content_type="application/x-www-form-urlencoded"
    )
    assert response.status_code == 413


@pytest.mark.parametrize("method", ["put", "patch", "delete"])
def test_a_form_body_token_is_explicit_for_every_method(method: str, rf: Any) -> None:
    """Codex review round 2: not only POST."""
    from tap_auth.route_credentials import explicit_kind

    request = getattr(rf, method)(
        "/api/plainapp/thing", data=f"access_token={_LEAK_CANARY}", content_type="application/x-www-form-urlencoded"
    )
    assert explicit_kind(request, None) == "oauth_bearer"


def test_a_resolver_fault_is_audited(
    agent_user: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Codex review round 2: a presented credential the resolver could not judge still has its record."""

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("resolver down")

    monkeypatch.setattr("tap_auth.agent_tokens.validate_access_token", _boom)
    assert Client().get(AGENT + "bearer", **_bearer()).status_code == 500
    [audit] = _audits(caplog)
    assert audit["reason"] == "resolver_error" and audit["status"] == 500 and audit["mount"] == AGENT


def test_the_idp_app_is_accounted_because_its_routes_mount_only_through_the_surface(settings: Any) -> None:
    """P2 mounts allauth.idp.oidc's routes through IDP_SURFACE (tap_idp_urlpatterns), on or off."""
    from tap_auth.allauth_surface import assert_allauth_apps_accounted

    for block in ({}, {"enabled": True}):
        settings.TAP_AGENT_OAUTH = block
        assert_allauth_apps_accounted()


def test_accepts_never_parses_a_signed_mounts_form_body_without_a_signature(
    actor: Any, monkeypatch: pytest.MonkeyPatch, switches: dict[str, bool]
) -> None:
    """Codex review round 3, PR #1785: the operation-level check must not parse the body either."""
    from django.core.handlers.wsgi import WSGIRequest

    def _parsed(self: Any) -> Any:
        raise AssertionError("a signed-only mount's form body was parsed")

    monkeypatch.setattr(WSGIRequest, "POST", property(_parsed))
    form: dict[str, Any] = {"data": "access_token=" + "x" * 80, "content_type": "application/x-www-form-urlencoded"}
    assert Client().post(SIGNED + "hook", **form).status_code == 401
    switches[SIGNED] = False
    assert Client().post(SIGNED + "hook", **form).status_code == 404


def test_a_signing_key_belongs_to_one_mount(scheme: SignedRequestScheme) -> None:
    """Codex review round 3: the signature covers only the body, so a shared key is refused at registration."""
    with pytest.raises(ValueError, match="already belongs to"):
        route_credentials.register_mount_credentials(
            "/api/otherapp/", kinds=["signed_request"], is_serving=lambda: True, signed_request=scheme
        )


def test_an_oversize_body_with_a_known_credential_is_audited(settings: Any, caplog: pytest.LogCaptureFixture) -> None:
    """Codex review round 3: the 413 for an over-limit body still writes the audit when the header shows a token."""
    settings.DATA_UPLOAD_MAX_MEMORY_SIZE = 32
    form: dict[str, Any] = {"data": "access_token=" + "x" * 80, "content_type": "application/x-www-form-urlencoded"}
    assert Client().post(AGENT + "bearer", **form, **_bearer()).status_code == 413
    [audit] = _audits(caplog)
    assert audit["kind"] == "oauth_bearer" and audit["reason"] == "body_too_large" and audit["status"] == 413


def test_a_form_token_on_a_session_and_signed_mount_never_falls_back_to_the_cookie(
    human: Any, scheme: SignedRequestScheme, caplog: pytest.LogCaptureFixture
) -> None:
    """PR #1785 review round 4: a mount that takes the session must see a form-body token, bearer or not."""
    from dataclasses import replace

    route_credentials.register_mount_credentials(
        "/api/plainapp/",
        kinds=["session", "signed_request"],
        is_serving=lambda: True,
        signed_request=replace(scheme, key_secret="plainapp:hmac_key"),
    )
    client = Client()
    client.force_login(human)
    assert client.get("/api/plainapp/thing").json()["user"] == "human"
    response = client.generic(
        "GET",
        "/api/plainapp/thing",
        data=f"access_token={_LEAK_CANARY}",
        content_type="application/x-www-form-urlencoded",
    )
    assert response.status_code == 401
    [audit] = _audits(caplog)
    assert audit["kind"] == "oauth_bearer" and audit["reason"] == "kind_not_accepted"


def test_a_request_django_refuses_to_parse_is_400_not_500(settings: Any, caplog: pytest.LogCaptureFixture) -> None:
    """PR #1785 review of 464e798a, Codex 3: TooManyFieldsSent is the client's error, answered 400 and audited."""
    settings.DATA_UPLOAD_MAX_NUMBER_FIELDS = 2
    form: dict[str, Any] = {"data": "a=1&b=2&c=3&d=4", "content_type": "application/x-www-form-urlencoded"}
    response = Client().post(AGENT + "bearer", **form, **_bearer())
    assert response.status_code == 400
    [audit] = _audits(caplog)
    assert audit["reason"] == "malformed" and audit["status"] == 400


@pytest.fixture
def writer(django_user_model: Any) -> Any:
    """A human who may write the grid and delegate (tap_admin holds every capability)."""
    from django.contrib.auth.models import Group

    user = django_user_model.objects.create_user(username="batch-writer", password="w")
    user.groups.add(Group.objects.get(name="tap_admin"))
    return user


def _write_token(user: Any) -> Any:
    token = _token(user)
    token.set_scopes(["grid.read", "grid.write"])  # creating a batch needs grid.write under the ceiling
    token.save()
    return token


@pytest.mark.spec("req-grid-service-batch-request-provenance-2")
def test_a_credentialed_requests_batches_carry_its_provenance(writer: Any) -> None:
    """Owner ruling Q13a: every batch a bearer request creates records which credential made it."""
    token = _write_token(writer)
    response = Client().post(AGENT + "batch", **_bearer())
    assert response.status_code == 200, response.content
    stamp = response.json()["metadata"]["tap_auth.credential"]
    assert stamp["kind"] == "oauth_bearer" and stamp["mount"] == AGENT
    assert stamp["client_id"] == str(token.client.id) and stamp["credential_handle"] == str(token.pk)
    assert stamp["request_id"] and _LEAK_CANARY not in str(stamp)
    session = Client()
    session.force_login(writer)
    assert "tap_auth.credential" not in session.post(AGENT + "batch").json()["metadata"]


@pytest.mark.spec("req-grid-service-batch-request-provenance-3")
def test_a_credentialed_request_may_not_join_a_batch_it_did_not_create(writer: Any) -> None:
    """Owner ruling Q13b: refused, never left unstamped."""
    from tap_grid.batch import create_batch
    from tap_grid.batch_provenance import ForeignBatchJoinError

    _write_token(writer)
    elsewhere = create_batch(source="test", name="elsewhere", description="d")
    with pytest.raises(ForeignBatchJoinError):
        Client(raise_request_exception=True).post(f"{AGENT}batch?join={elsewhere.entity_id}", **_bearer())
