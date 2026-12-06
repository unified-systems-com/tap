"""The receiver gate, the route, the login wall and CSRF (req-tap-cares-receiver-gate, -node, -protocol-3,
-limits-2, -authenticators, -actor).

Receivers are made to serve by ``receiver_kit.serving``, which activates them through the one writer,
``activate_receiver``, as an operator does.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.http import HttpRequest
from django.test import Client
from django.urls import resolve

from tap.pytest_harness import isolated_registry
from tap.pytest_harness import make_admin_user as _make_admin_user
from tap_auth import sync
from tap_cares.receivers import serving as serving_module
from tap_cares.receivers.registry import reconcile_receiver_nodes, receiver_registry
from tap_cares.receivers.serving import CURRENT_SNAPSHOT, ServingSnapshot
from tap_cares.tests import receiver_kit as kit
from tap_cares.tests.receiver_kit import (
    CALLS,
    GOOD_SENDER,
    SESSION_KEY,
    WRITE_KEY,
    SessionReceiver,
    WriteReceiver,
    capture,
    finished,
    post,
    records,
    serving,
)

pytestmark = pytest.mark.django_db

LIMIT = 1024


def make_admin_user(username: str) -> Any:
    """The harness's admin user, as the test client's ``force_login`` takes it."""
    return _make_admin_user(username)


@pytest.fixture
def rcv() -> Iterator[None]:
    sync.sync_auth()
    CALLS.clear()
    CALLS.update({"authenticate": 0, "handle": 0})
    WriteReceiver.behaviour = None
    SessionReceiver.behaviour = None
    with kit.registered():
        reconcile_receiver_nodes()
        yield
    WriteReceiver.behaviour = None
    SessionReceiver.behaviour = None


def _answer_ok(_receiver: Any, ctx: Any) -> None:
    ctx.operation("ingest")
    ctx.answer(200, b'{"ok": true}', content_type="application/json")


# ---------------------------------------------------------------------------
# Not serving: unmounted (req-tap-cares-receiver-gate-1, -node-5)
# ---------------------------------------------------------------------------


def _same(a: Any, b: Any) -> None:
    assert a.status_code == b.status_code
    assert a.get("Location") == b.get("Location")
    assert a.content == b.content


@pytest.mark.spec("req-tap-cares-receiver-gate-1")
@pytest.mark.spec("req-tap-cares-receiver-node-5")
def test_an_inactive_receiver_answers_as_if_none_were_registered(rcv: None, caplog: Any) -> None:
    capture(caplog)
    anonymous = Client().get("/rcv-test")
    signed_in = Client()
    signed_in.force_login(make_admin_user("rcv-admin"))
    as_user = signed_in.get("/rcv-test/below")
    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.force_login(get_user_model().objects.get(username="rcv-admin"))
    cookie_post = post(csrf_client, "/rcv-test")
    assert anonymous.status_code == 302
    assert cookie_post.status_code == 403
    assert CALLS == {"authenticate": 0, "handle": 0}
    outcomes = [r["outcome"] for r in finished(caplog)]
    assert outcomes == ["inactive", "inactive", "inactive"]
    assert all(r["reason"] == "inactive" for r in finished(caplog))

    with isolated_registry(receiver_registry):  # the same requests with no receiver registered
        _same(Client().get("/rcv-test"), anonymous)
        _same(signed_in.get("/rcv-test/below"), as_user)
        _same(post(csrf_client, "/rcv-test"), cookie_post)


@pytest.mark.spec("req-tap-cares-receiver-gate-1")
def test_nothing_of_an_inactive_request_is_read(rcv: None, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a: Any, **_k: Any) -> bytes:
        raise AssertionError("the gate read the body of an inactive receiver's request")

    monkeypatch.setattr("tap_cares.receivers.https.read_body", refuse)
    post(Client(), "/rcv-test", b'{"x": 1}')
    assert CALLS == {"authenticate": 0, "handle": 0}


@pytest.mark.spec("req-tap-cares-receiver-node-5")
def test_the_first_anonymous_request_to_a_serving_receiver_gets_its_own_answer(rcv: None) -> None:
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        response = post(Client(), "/rcv-test", sender=None)
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == 'TestSender realm="rcv"'
    assert "Location" not in response


@pytest.mark.spec("req-tap-cares-receiver-activation-1")
def test_a_receiver_not_activated_does_not_serve(rcv: None) -> None:
    """A receiver installs inactive: with no configuration, and with one seeded but never activated."""
    registration = receiver_registry.get(WRITE_KEY)
    snapshot = serving_module.resolve_serving(registration)
    assert (snapshot.serving, snapshot.reason) == (False, "inactive")
    config = kit.seed_configuration(WRITE_KEY, limits={"max_body_bytes": LIMIT})
    assert config.desired_state == "inactive"
    snapshot = serving_module.resolve_serving(registration)
    assert (snapshot.serving, snapshot.reason) == (False, "inactive")


# ---------------------------------------------------------------------------
# Order, methods and limits (req-tap-cares-receiver-gate-2, -protocol-3, -limits-2)
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-gate-2")
@pytest.mark.spec("req-tap-cares-receiver-limits-2")
def test_an_over_limit_request_reaches_neither(rcv: None, caplog: Any) -> None:
    capture(caplog)
    with serving(WRITE_KEY, max_body_bytes=8):
        response = post(Client(), "/rcv-test", b"0123456789")
    assert response.status_code == 413
    assert CALLS == {"authenticate": 0, "handle": 0}
    (record,) = finished(caplog)
    assert (record["outcome"], record["limit"]) == ("too_large", "max_body_bytes")


@pytest.mark.spec("req-tap-cares-receiver-limits-2")
def test_an_undeclared_over_limit_body_is_refused_too(rcv: None, caplog: Any) -> None:
    capture(caplog)
    extra = kit.body_extra(b"0123456789")
    extra["CONTENT_LENGTH"] = ""
    with serving(WRITE_KEY, max_body_bytes=8):
        response = Client().generic("POST", "/rcv-test", data=b"", HTTP_X_TEST_SENDER=GOOD_SENDER, **extra)
    assert response.status_code == 413
    assert CALLS["authenticate"] == 0
    assert finished(caplog)[0]["outcome"] == "too_large"


@pytest.mark.spec("req-tap-cares-receiver-gate-2")
def test_a_failed_authentication_never_reaches_the_handler(rcv: None, caplog: Any) -> None:
    capture(caplog)
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        response = post(Client(), "/rcv-test", sender="someone-else")
    assert response.status_code == 401
    assert CALLS == {"authenticate": 1, "handle": 0, "saw_cookie": 0}
    (record,) = finished(caplog)
    assert (record["outcome"], record["authn_verdict"], record["authn_reason"]) == (
        "unauthenticated",
        "failed",
        "bad_signature",
    )


@pytest.mark.spec("req-tap-cares-receiver-gate-2")
def test_every_request_writes_one_started_and_one_finished_record(rcv: None, caplog: Any) -> None:
    capture(caplog)
    WriteReceiver.behaviour = _answer_ok
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        client = Client()
        post(client, "/rcv-test")
        post(client, "/rcv-test", sender=None)
        post(client, "/rcv-test", b"x" * (LIMIT + 1))
        client.get("/rcv-test")
    started = [r for r in records(caplog) if r["record"] == "started"]
    done = finished(caplog)
    assert len(started) == len(done) == 4
    assert [r["correlation_id"] for r in started] == [r["correlation_id"] for r in done]
    assert [r["outcome"] for r in done] == ["ok", "unauthenticated", "too_large", "method_not_allowed"]


@pytest.mark.spec("req-tap-cares-receiver-protocol-3")
def test_a_method_outside_methods_gets_405_and_reaches_no_one(rcv: None, caplog: Any) -> None:
    capture(caplog)
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        response = Client().put("/rcv-test", data=b"{}", HTTP_X_TEST_SENDER=GOOD_SENDER)
    assert response.status_code == 405
    assert response["Allow"] == "POST"
    assert CALLS == {"authenticate": 0, "handle": 0}
    assert finished(caplog)[0]["outcome"] == "method_not_allowed"


@pytest.mark.spec("req-tap-cares-receiver-gate-5")
def test_a_failed_authentication_parses_nothing(rcv: None, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_request: HttpRequest) -> None:
        raise AssertionError("a form parser read the body of an unauthenticated request")

    monkeypatch.setattr(HttpRequest, "_load_post_and_files", refuse)
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        response = post(Client(), "/rcv-test", b'{"a": 1}', sender="someone-else")
    assert response.status_code == 401
    assert CALLS["handle"] == 0


# ---------------------------------------------------------------------------
# Cookies and CSRF (req-tap-cares-receiver-gate-3, -gate-4, -gate-12)
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-gate-3")
def test_a_session_cookie_alone_is_refused_and_the_session_store_is_not_read(
    rcv: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = Client()
    client.force_login(make_admin_user("rcv-cookie"))
    loads: list[str] = []
    real_load = SessionStore.load

    def counting_load(self: Any) -> Any:
        loads.append("load")
        return real_load(self)

    monkeypatch.setattr(SessionStore, "load", counting_load)
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        response = post(client, "/rcv-test", sender=None)
    assert response.status_code == 401
    assert loads == []
    assert CALLS["saw_cookie"] == 0  # the authenticator was never handed the Cookie header


@pytest.mark.spec("req-tap-cares-receiver-gate-4")
def test_no_csrf_on_a_non_session_receiver_and_unchanged_elsewhere(rcv: None) -> None:
    WriteReceiver.behaviour = _answer_ok
    client = Client(enforce_csrf_checks=True)
    client.force_login(make_admin_user("rcv-csrf"))
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        assert post(client, "/rcv-test").status_code == 200
    # Not serving: the CSRF decision the path gets with no receiver registered.
    inactive = post(client, "/rcv-test")
    with isolated_registry(receiver_registry):
        _same(post(client, "/rcv-test"), inactive)
    assert inactive.status_code == 403
    # Any other path behaves as before.
    assert post(client, "/viz/anything").status_code == 403


@pytest.mark.spec("req-tap-cares-receiver-gate-12")
def test_a_session_receiver_checks_csrf_and_the_login(rcv: None, caplog: Any) -> None:
    capture(caplog)
    SessionReceiver.behaviour = _answer_ok
    user = make_admin_user("rcv-session")
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)
    with serving(SESSION_KEY, max_body_bytes=LIMIT):
        refused = post(client, "/rcv-session")
        assert refused.status_code == 403
        assert CALLS["handle"] == 0
        token = _csrf_token(client)
        accepted = post(client, "/rcv-session", HTTP_X_CSRFTOKEN=token)
        assert accepted.status_code == 200
        anonymous = kit.get(Client(), "/rcv-session")
    with isolated_registry(receiver_registry):
        expected = Client().get("/rcv-session")
    assert anonymous.status_code == 302
    _same(anonymous, expected)
    outcomes = [r["outcome"] for r in finished(caplog)]
    assert outcomes == ["denied", "ok", "unauthenticated"]


@pytest.mark.spec("req-tap-cares-receiver-gate-12")
def test_a_session_receiver_reads_a_form_token_from_the_body_it_read(rcv: None, caplog: Any) -> None:
    """The gate drains wsgi.input itself; the standard form-field token still passes, and the handler gets the body."""
    capture(caplog)
    bodies: list[bytes] = []

    def keep_body(_r: Any, ctx: Any) -> None:
        bodies.append(ctx.body)
        ctx.answer(200, b"ok", content_type="text/plain")

    SessionReceiver.behaviour = keep_body
    client = Client(enforce_csrf_checks=True)
    client.force_login(make_admin_user("rcv-form-token"))
    with serving(SESSION_KEY, max_body_bytes=LIMIT):
        token = _csrf_token(client)
        form = f"csrfmiddlewaretoken={token}&value=1".encode()
        by_form = client.generic(
            "POST", "/rcv-session", data=form, content_type="application/x-www-form-urlencoded", **kit.body_extra(form)
        )
        by_header = post(client, "/rcv-session", HTTP_X_CSRFTOKEN=token)
        wrong = b"csrfmiddlewaretoken=not-the-token"
        refused = client.generic(
            "POST", "/rcv-session", data=wrong, content_type="application/x-www-form-urlencoded", **kit.body_extra(wrong)
        )
    assert (by_form.status_code, by_header.status_code, refused.status_code) == (200, 200, 403)
    assert bodies == [form, b"{}"]
    assert [r["outcome"] for r in finished(caplog)] == ["ok", "ok", "denied"]


def _csrf_token(client: Client) -> str:
    """A valid CSRF token on ``client``: Django's own, set as its cookie."""
    from django.conf import settings
    from django.middleware import csrf

    secret = str(csrf._get_new_csrf_string())
    client.cookies[settings.CSRF_COOKIE_NAME] = secret
    return str(getattr(csrf, "_mask_cipher_secret")(secret))


# ---------------------------------------------------------------------------
# The route and the login wall read the snapshot (req-tap-cares-receiver-node-3, -gate-10)
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-node-3")
def test_paths_are_derived_reserved_always_routed_only_while_serving(rcv: None) -> None:
    from tap_web.reserved import get_reserved_url_prefixes

    assert {"/rcv-test", "/rcv-session"} <= set(get_reserved_url_prefixes())
    snapshot = ServingSnapshot(
        receiver_key=WRITE_KEY, serving=True, reason="", limits={"max_body_bytes": 1}, path="/rcv-test"
    )
    token = CURRENT_SNAPSHOT.set(snapshot)
    try:
        match = resolve("/rcv-test/x")
        assert match.url_name == "tap_cares_receiver"
        assert getattr(match.func, "csrf_exempt", False) is True
    finally:
        CURRENT_SNAPSHOT.reset(token)
    token = CURRENT_SNAPSHOT.set(
        ServingSnapshot(
            receiver_key=SESSION_KEY, serving=True, reason="", session_authenticator=True, path="/rcv-session"
        )
    )
    try:
        assert getattr(resolve("/rcv-session").func, "csrf_exempt", False) is False
    finally:
        CURRENT_SNAPSHOT.reset(token)
    token = CURRENT_SNAPSHOT.set(ServingSnapshot(receiver_key=WRITE_KEY, serving=False, reason="inactive"))
    try:
        assert resolve("/rcv-test/x").url_name != "tap_cares_receiver"
    finally:
        CURRENT_SNAPSHOT.reset(token)
    assert ServingSnapshot(receiver_key=WRITE_KEY, serving=True, reason="").login_exempt is True
    assert (
        ServingSnapshot(receiver_key=SESSION_KEY, serving=True, reason="", session_authenticator=True).login_exempt
        is False
    )


@pytest.mark.spec("req-tap-cares-receiver-node-3")
def test_no_receiver_path_is_written_by_hand() -> None:
    root = Path(__file__).resolve().parents[2]
    for relative in ("tap/urls.py", "tap/settings.py", "tap_cares/apps.py"):
        text = (root / relative).read_text()
        assert "/rcv-" not in text and '"rcv-' not in text, relative


@pytest.mark.spec("req-tap-cares-receiver-gate-10")
def test_one_snapshot_per_request(rcv: None, caplog: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    capture(caplog)
    asked: list[str] = []
    real = serving_module.resolve_serving

    def counting(registration: Any) -> ServingSnapshot:
        asked.append(registration.key)
        return real(registration)

    def deactivate_mid_request(_receiver: Any, ctx: Any) -> None:
        kit.deactivate(WRITE_KEY)  # deactivated by the operator after step 1: this request is unchanged
        ctx.answer(200, b"ok", content_type="text/plain")

    kit.activate(WRITE_KEY, max_body_bytes=LIMIT)
    WriteReceiver.behaviour = deactivate_mid_request
    monkeypatch.setattr("tap_cares.receivers.gate.resolve_serving", counting)
    first = post(Client(), "/rcv-test")
    second = post(Client(), "/rcv-test")
    assert first.status_code == 200
    assert second.status_code == 302  # unmounted now: the login redirect
    assert asked == [WRITE_KEY, WRITE_KEY]  # one decision per request
    assert [r["outcome"] for r in finished(caplog)] == ["ok", "inactive"]


@pytest.mark.spec("req-tap-cares-receiver-gate-10")
def test_the_route_resolves_from_the_snapshot_never_the_registry(rcv: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """A registry change after step 1 (receiver gone, or its authenticator changed) does not reach routing."""
    snapshot = serving_module.resolve_serving(receiver_registry.get(SESSION_KEY))
    snapshot = ServingSnapshot(
        receiver_key=snapshot.receiver_key,
        serving=True,
        reason="",
        session_authenticator=snapshot.session_authenticator,
        path=snapshot.path,
    )
    token = CURRENT_SNAPSHOT.set(snapshot)
    try:
        with isolated_registry(receiver_registry):  # mid-request: the receiver is no longer registered
            match = resolve("/rcv-session/x")
            assert match.url_name == "tap_cares_receiver"
            assert getattr(match.func, "csrf_exempt", False) is False  # still the session branch
        # Mid-request: no longer a session receiver.
        monkeypatch.setattr(SessionReceiver, "AUTHENTICATOR", kit.HeaderAuthenticator)
        assert getattr(resolve("/rcv-session").func, "csrf_exempt", False) is False
    finally:
        CURRENT_SNAPSHOT.reset(token)


# ---------------------------------------------------------------------------
# Authenticators (req-tap-cares-receiver-authenticators-1, -3, -4)
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-receiver-authenticators-1")
@pytest.mark.parametrize("sender", ["say-nothing", "say-both"])
def test_no_verdict_or_both_is_no_verdict(rcv: None, caplog: Any, sender: str) -> None:
    capture(caplog)
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        response = post(Client(), "/rcv-test", sender=sender)
    assert response.status_code == 401
    assert CALLS["handle"] == 0
    (record,) = finished(caplog)
    assert (record["authn_verdict"], record["authn_reason"]) == ("failed", "no_verdict")


@pytest.mark.spec("req-tap-cares-receiver-authenticators-1")
@pytest.mark.spec("req-tap-cares-receiver-authenticators-3")
def test_the_authenticator_is_called_once_and_its_verdict_recorded(rcv: None, caplog: Any) -> None:
    capture(caplog)
    WriteReceiver.behaviour = _answer_ok
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        post(Client(), "/rcv-test")
    assert CALLS["authenticate"] == 1
    (record,) = finished(caplog)
    assert (record["authn_verdict"], record["principal_kind"], record["external_principal"]) == (
        "authenticated",
        "external",
        GOOD_SENDER,
    )
    assert record["credential_handle"] == "key-1"


@pytest.mark.spec("req-tap-cares-receiver-authenticators-4")
@pytest.mark.spec("req-tap-cares-receiver-record-2")
def test_no_credential_or_content_in_any_record(rcv: None, caplog: Any) -> None:
    caplog.set_level("DEBUG")
    marker = "zq-canary-7f3a"
    WriteReceiver.behaviour = _answer_ok
    body = json.dumps({"value": marker}).encode()
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        Client().generic(
            "POST",
            f"/rcv-test?q={marker}",
            data=body,
            content_type="application/json",
            HTTP_X_TEST_SENDER=GOOD_SENDER,
            HTTP_AUTHORIZATION=f"Bearer {marker}",
            **kit.body_extra(body),
        )
    import hashlib

    digest = hashlib.sha256(body).hexdigest()
    for record in caplog.records:
        text = record.getMessage() + json.dumps(getattr(record, "message_data", {}), default=str)
        assert marker not in text
        assert digest not in text


@pytest.mark.spec("req-tap-cares-receiver-authenticators-4")
@pytest.mark.spec("req-tap-cares-receiver-record-2")
def test_a_raising_authenticator_leaves_no_credential_anywhere(rcv: None, caplog: Any) -> None:
    """An authenticator that raises with the Authorization value (and the request) in its exception."""
    caplog.set_level("DEBUG")
    marker = "zq-canary-auth-91c4"

    class RaisingAuthenticator(kit.HeaderAuthenticator):
        def authenticate(self, request: Any, ctx: Any) -> None:
            raise ValueError(f"cannot parse {request.headers['authorization']}", request)

    WriteReceiver.behaviour = _answer_ok
    # The authenticator is set before activation: it is served code, so a swap after it would stale.
    WriteReceiver.AUTHENTICATOR = RaisingAuthenticator
    try:
        with serving(WRITE_KEY, max_body_bytes=LIMIT):
            response = post(Client(), "/rcv-test", HTTP_AUTHORIZATION=f"Bearer {marker}")
    finally:
        WriteReceiver.AUTHENTICATOR = kit.HeaderAuthenticator
    assert response.status_code == 500
    assert marker.encode() not in response.content
    assert CALLS["handle"] == 0
    (record,) = finished(caplog)
    assert record["outcome"] == "error"
    assert marker not in caplog.text  # formatted messages and any traceback
    for logged in caplog.records:
        assert logged.exc_info is None or marker not in repr(logged.exc_info)
        assert marker not in json.dumps(getattr(logged, "message_data", {}), default=str)
    failures = [r for r in caplog.records if "[d6a1]" in r.getMessage()]
    assert failures and "ValueError" in failures[0].getMessage() and WRITE_KEY in failures[0].getMessage()


@pytest.mark.spec("req-tap-cares-receiver-record-15")
@pytest.mark.spec("req-tap-cares-receiver-record-1")
@pytest.mark.parametrize("failure", ["raises", "wrong_key"])
def test_a_resolver_failure_still_gets_a_sanitized_500_and_its_finished_record(
    rcv: None, caplog: Any, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """Step 1 runs under the gate's sanitized-500 handler, so the worker that survives writes its finished record."""
    caplog.set_level("DEBUG")
    marker = "zq-canary-resolver-5be2"

    def resolver(registration: Any) -> ServingSnapshot:
        if failure == "raises":
            raise ValueError(f"the resolver broke on {marker}")
        # resolve_serving's own validation raises on an answer for another receiver.
        return ServingSnapshot(receiver_key=f"{registration.key}-{marker}", serving=False, reason="inactive")

    # A fault injected into the serving decision's read, not a seam: production has no other path.
    monkeypatch.setattr(serving_module, "serving_state", resolver)
    response = post(Client(), "/rcv-test")
    assert response.status_code == 500
    assert marker.encode() not in response.content
    assert CALLS == {"authenticate": 0, "handle": 0}
    started = [r for r in records(caplog) if r["record"] == "started"]
    (done,) = finished(caplog)
    assert len(started) == 1 and done["correlation_id"] == started[0]["correlation_id"]
    assert (done["outcome"], done["status"]) == ("error", 500)
    assert marker not in caplog.text
    assert CURRENT_SNAPSHOT.get() is None


_SECURITY_HEADERS = ("X-Frame-Options", "X-Content-Type-Options", "Referrer-Policy", "Cross-Origin-Opener-Policy")


def _security_headers(response: Any) -> dict[str, str | None]:
    return {name: response.get(name) for name in _SECURITY_HEADERS}


@pytest.mark.spec("req-tap-cares-receiver-gate-14")
def test_every_gate_answer_carries_the_sites_frame_protection(rcv: None) -> None:
    """The gate answers before XFrameOptionsMiddleware runs; it applies that middleware itself (#1741 review, round 2)."""
    from django.conf import settings
    from django.test import override_settings

    site = _security_headers(Client().get(settings.LOGIN_URL))
    assert site["X-Frame-Options"]  # the site sets it, so the comparison is never of two absences

    def raising(_r: Any, _ctx: Any) -> None:
        raise RuntimeError("handler failure")

    session = Client(enforce_csrf_checks=True)
    session.force_login(make_admin_user("rcv-frame"))
    answers: dict[str, Any] = {}
    with serving(WRITE_KEY, SESSION_KEY, max_body_bytes=LIMIT):
        WriteReceiver.behaviour = _answer_ok
        answers["ok"] = post(Client(), "/rcv-test")
        answers["401"] = post(Client(), "/rcv-test", sender="someone-else")
        answers["405"] = Client().put("/rcv-test", data=b"{}", HTTP_X_TEST_SENDER=GOOD_SENDER)
        answers["login"] = kit.get(Client(), "/rcv-session")
        answers["csrf"] = post(session, "/rcv-session")
        WriteReceiver.behaviour = raising
        answers["500"] = post(Client(), "/rcv-test")
        with override_settings(X_FRAME_OPTIONS="SAMEORIGIN"):
            WriteReceiver.behaviour = _answer_ok
            other_value = post(Client(), "/rcv-test")
    assert {k: r.status_code for k, r in answers.items()} == {
        "ok": 200,
        "401": 401,
        "405": 405,
        "login": 302,
        "csrf": 403,
        "500": 500,
    }
    for name, response in answers.items():
        assert _security_headers(response) == site, name
    assert other_value["X-Frame-Options"] == "SAMEORIGIN"


def test_an_inbound_request_repr_shows_no_header_value_or_body() -> None:
    from tap_cares.receivers.base import InboundRequest

    request = InboundRequest(
        method="POST",
        path="/rcv-test",
        headers={"authorization": "Bearer zq-canary-repr"},
        body=b"zq-canary-body",
        config=None,
    )
    text = repr(request)
    assert "zq-canary" not in text
    assert "authorization" in text


@pytest.mark.spec("req-tap-cares-receiver-actor-4")
def test_scopes_go_on_the_record_and_the_batches(rcv: None, caplog: Any) -> None:
    from tap_grid.models import Batch

    capture(caplog)

    class ScopedAuthenticator(kit.HeaderAuthenticator):
        def authenticate(self, request: Any, ctx: Any) -> None:
            ctx.authenticated("external", GOOD_SENDER, scopes=["grid.read", "ingest"])

    def write(_r: Any, ctx: Any) -> None:
        ctx.submit_grift(kit.node_document("scoped"))
        ctx.answer(201, b"", content_type="text/plain")

    WriteReceiver.behaviour = write
    # Each authenticator is set before its activation: it is served code, so a swap after it would stale.
    WriteReceiver.AUTHENTICATOR = ScopedAuthenticator
    try:
        with serving(WRITE_KEY, max_body_bytes=LIMIT):
            assert post(Client(), "/rcv-test").status_code == 201
    finally:
        WriteReceiver.AUTHENTICATOR = kit.HeaderAuthenticator
    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        post(Client(), "/rcv-test")  # the header authenticator reports no scopes
    scoped, unscoped = finished(caplog)
    assert scoped["scopes"] == ["grid.read", "ingest"]
    assert unscoped["scopes"] is None
    from tap_cares.models import ReceptionJob

    job = ReceptionJob.objects.get(entity_id=scoped["reception_job_id"])
    (batch_id,) = job.batches_committed
    reception = Batch.objects.get(entity_id=batch_id).metadata["reception"]
    assert reception["scopes"] == ["grid.read", "ingest"]
    assert reception["receiver_actor"] == "tap_cares.receiver"


# ---------------------------------------------------------------------------
# Who it runs as (req-tap-cares-receiver-actor-4, -14, -15, -16)
# ---------------------------------------------------------------------------


def _who(seen: list[Any]) -> Any:
    def behaviour(_receiver: Any, ctx: Any) -> None:
        from tap_grid.caller_context import get_caller_context

        bound = get_caller_context()
        assert bound is not None and bound.user is not None
        seen.append(bound.user.username)
        ctx.answer(200, b"ok", content_type="text/plain")

    return behaviour


@pytest.mark.spec("req-tap-cares-receiver-actor-14")
def test_a_no_user_sender_runs_as_the_receiver_actor_only_after_authentication(
    rcv: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tap_auth import actors
    from tap_grid.caller_context import get_caller_context, set_caller_context

    seen: list[Any] = []
    WriteReceiver.behaviour = _who(seen)
    bound: list[str] = []
    real = actors.acting_as

    def watching(actor: Any, **kwargs: Any) -> Any:
        bound.append(actor.username)
        return real(actor, **kwargs)

    with serving(WRITE_KEY, max_body_bytes=LIMIT):
        # Watched from here: the operator's activation above is not the request's.
        monkeypatch.setattr(actors, "acting_as", watching)
        set_caller_context(None)
        post(Client(), "/rcv-test", sender="someone-else")
        assert bound == [] and seen == []  # nothing ran as anyone
        post(Client(), "/rcv-test")
    assert seen == ["tap_cares.receiver"]
    assert get_caller_context() is None  # no binding from the request survives


@pytest.mark.spec("req-tap-cares-receiver-actor-15")
def test_a_session_receiver_runs_as_the_user(rcv: None) -> None:
    seen: list[Any] = []
    SessionReceiver.behaviour = _who(seen)
    client = Client()
    client.force_login(make_admin_user("rcv-as-user"))
    with serving(SESSION_KEY, max_body_bytes=LIMIT):
        assert kit.get(client, "/rcv-session").status_code == 200
        assert kit.get(Client(), "/rcv-session").status_code == 302
    assert seen == ["rcv-as-user"]


@pytest.mark.spec("req-tap-cares-receiver-actor-16")
def test_a_user_lacking_grid_read_is_refused_that_read(rcv: None, caplog: Any) -> None:
    from tap_auth.errors import AuthzError
    from tap_cares.models import Receiver
    from tap_grid.services import get_node

    capture(caplog)
    node_id = str(Receiver.objects.get(receiver_registry=WRITE_KEY).entity_id)
    outcomes: list[str] = []

    def read(_receiver: Any, ctx: Any) -> None:
        ctx.operation("read_node")
        try:
            get_node(node_id)
        except AuthzError:
            outcomes.append("denied")
            raise
        outcomes.append("read")
        ctx.answer(200, b"ok", content_type="text/plain")

    SessionReceiver.behaviour = read
    plain = Client()
    plain.force_login(get_user_model().objects.create_user(username="rcv-no-read", password="x"))
    admin = Client()
    admin.force_login(make_admin_user("rcv-reader"))
    with serving(SESSION_KEY, max_body_bytes=LIMIT):
        assert kit.get(plain, "/rcv-session").status_code == 403
        assert kit.get(admin, "/rcv-session").status_code == 200
    assert outcomes == ["denied", "read"]
    assert [r["outcome"] for r in finished(caplog)] == ["denied", "ok"]
    assert finished(caplog)[0]["receiver_actor"] == "rcv-no-read"


@pytest.mark.spec("req-tap-cares-receiver-actor-4")
def test_who_ran_it_is_recorded(rcv: None, caplog: Any) -> None:
    capture(caplog)
    WriteReceiver.behaviour = _answer_ok
    SessionReceiver.behaviour = _answer_ok
    client = Client()
    client.force_login(make_admin_user("rcv-recorded"))
    with serving(WRITE_KEY, SESSION_KEY, max_body_bytes=LIMIT):
        post(Client(), "/rcv-test")
        kit.get(client, "/rcv-session")
    external, user = finished(caplog)
    assert (external["receiver"], external["receiver_actor"], external["caller_actor"]) == (
        WRITE_KEY,
        "tap_cares.receiver",
        None,
    )
    assert external["external_principal"] == GOOD_SENDER
    assert (user["receiver"], user["receiver_actor"], user["caller_actor"]) == (SESSION_KEY, "rcv-recorded", "rcv-recorded")
    assert "delegator" in user and "client" in user
