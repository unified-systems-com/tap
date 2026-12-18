"""The sign-in ceremony routes are throttled per client (req-tap-auth-passkey-webauthn-17).

Each test states the rate it runs under through ``ACCOUNT_RATE_LIMITS`` so the threshold is the
test's own, not the shipped number; one test pins that every shipped action has a stated rate.
"""

from __future__ import annotations

import json
import os
from unittest import mock

import pytest
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse
from django.test import Client, RequestFactory
from django.urls import ResolverMatch, reverse

from tap import serving
from tap_auth import throttle

LOGIN_OPTIONS = "/auth/passkey/login/options/"
LOGIN_VERIFY = "/auth/passkey/login/verify/"


@pytest.fixture(autouse=True)
def _fresh_buckets():
    cache.clear()
    yield
    cache.clear()


def _rates(settings, **overrides: str) -> None:
    settings.ACCOUNT_RATE_LIMITS = {**settings.ACCOUNT_RATE_LIMITS, **overrides}


def _post(client: Client, url: str, body: dict[str, str] | None = None):
    return client.post(url, data=json.dumps(body or {}), content_type="application/json")


@pytest.mark.spec("req-tap-auth-passkey-webauthn-17")
def test_every_throttled_action_has_a_stated_rate():
    assert throttle.undeclared_actions() == []


@pytest.mark.spec("req-tap-auth-passkey-webauthn-17")
def test_the_shipped_rates_are_the_approved_ones():
    """The owner approved allauth's own defaults (Q144a): sign-in 30/min, enrollment 20/min, SAML start 30/min."""
    from django.conf import settings

    assert {action: settings.ACCOUNT_RATE_LIMITS[action] for action in set(throttle.THROTTLED_ROUTES.values())} == {
        "tap_passkey_login": "30/m/ip",
        "tap_passkey_enroll": "20/m/ip",
        "tap_saml_login": "30/m/ip",
    }


@pytest.mark.spec("req-tap-auth-passkey-webauthn-17")
def test_allauths_own_limits_survive_ours():
    """allauth merges ACCOUNT_RATE_LIMITS over its defaults; adding TAP's actions must not drop the
    password door's limits (signup, login, login_failed, reset_password, ...)."""
    from allauth.account import app_settings

    resolved = app_settings.RATE_LIMITS
    for action in ("login", "login_failed", "signup", "reset_password", "reset_password_from_key"):
        assert resolved.get(action), action
    for action in set(throttle.THROTTLED_ROUTES.values()):
        assert resolved.get(action), action


@pytest.mark.spec("req-tap-auth-passkey-webauthn-17")
def test_every_throttled_route_names_its_counted_methods():
    assert set(throttle.COUNTED_METHODS) == set(throttle.THROTTLED_ROUTES)


@pytest.mark.spec("req-tap-auth-passkey-webauthn-17")
def test_the_passkey_routes_named_in_the_table_exist():
    for name in ("passkey_login_options", "passkey_login_verify"):
        assert name in throttle.THROTTLED_ROUTES
        reverse(name)
    for name in ("passkey_enroll_options", "passkey_enroll_verify"):
        assert name in throttle.THROTTLED_ROUTES
        reverse(name, kwargs={"public_id": "a" * 16})


@pytest.mark.spec("req-tap-auth-passkey-webauthn-17")
@pytest.mark.django_db
def test_login_options_over_the_rate_get_429(settings):
    _rates(settings, tap_passkey_login="2/m/ip")
    client = Client()
    assert _post(client, LOGIN_OPTIONS).status_code == 200
    assert _post(client, LOGIN_OPTIONS).status_code == 200
    assert _post(client, LOGIN_OPTIONS).status_code == 429


@pytest.mark.spec("req-tap-auth-passkey-webauthn-17")
@pytest.mark.django_db
def test_options_and_verify_share_one_budget(settings):
    _rates(settings, tap_passkey_login="2/m/ip")
    client = Client()
    assert _post(client, LOGIN_OPTIONS).status_code == 200
    assert _post(client, LOGIN_VERIFY).status_code == 400  # no credential: refused, but counted
    assert _post(client, LOGIN_VERIFY).status_code == 429


@pytest.mark.spec("req-tap-auth-passkey-webauthn-17")
@pytest.mark.django_db
def test_a_throttled_options_call_writes_no_session(settings):
    """The 429 is answered before the view, so the over-rate call leaves no session row."""
    from django.contrib.sessions.models import Session

    _rates(settings, tap_passkey_login="1/m/ip")
    _post(Client(), LOGIN_OPTIONS)
    rows = Session.objects.count()
    assert _post(Client(), LOGIN_OPTIONS).status_code == 429
    assert Session.objects.count() == rows


@pytest.mark.spec("req-tap-auth-passkey-webauthn-17")
@pytest.mark.django_db
def test_clients_are_counted_apart(settings):
    _rates(settings, tap_passkey_login="1/m/ip")
    assert _post(Client(REMOTE_ADDR="192.0.2.1"), LOGIN_OPTIONS).status_code == 200
    assert _post(Client(REMOTE_ADDR="192.0.2.2"), LOGIN_OPTIONS).status_code == 200
    assert _post(Client(REMOTE_ADDR="192.0.2.1"), LOGIN_OPTIONS).status_code == 429


@pytest.mark.spec("req-tap-auth-passkey-webauthn-17")
@pytest.mark.django_db
@pytest.mark.parametrize("method", ["get", "head", "options"])
def test_a_safe_method_on_a_post_only_route_spends_no_budget(settings, method):
    """Any page can make a browser send a GET or HEAD; on the POST-only passkey routes it must not
    drain the visitor's budget. The view answers 405 and the next POST still goes through."""
    _rates(settings, tap_passkey_login="1/m/ip")
    client = Client()
    for _ in range(3):
        assert getattr(client, method)(LOGIN_OPTIONS).status_code == 405
    assert _post(client, LOGIN_OPTIONS).status_code == 200


@pytest.mark.spec("req-tap-auth-passkey-webauthn-17")
@pytest.mark.django_db
def test_enrollment_is_throttled_on_its_own_budget(settings):
    _rates(settings, tap_passkey_login="1/m/ip", tap_passkey_enroll="1/m/ip")
    client = Client()
    url = reverse("passkey_enroll_options", kwargs={"public_id": "a" * 16})
    assert _post(client, url, {"secret": "wrong"}).status_code == 400
    assert _post(client, url, {"secret": "wrong"}).status_code == 429
    # The sign-in budget is untouched by enrollment calls.
    assert _post(client, LOGIN_OPTIONS).status_code == 200


def _view(request: HttpRequest) -> HttpResponse:
    return HttpResponse()


def _process(middleware: throttle.CeremonyThrottleMiddleware, request: HttpRequest) -> HttpResponse | None:
    return middleware.process_view(request, lambda r: HttpResponse(), (), {})


@pytest.mark.spec("req-tap-auth-passkey-webauthn-17")
@pytest.mark.spec("req-tap-auth-saml-lockdown-5")
def test_saml_sign_in_start_is_throttled_by_name_on_post_and_a_get_spends_nothing(settings):
    """The throttle names `saml_login`, so it applies wherever it is mounted. The start is a POST (Q183a);
    a GET only shows allauth's confirm page, and any page can make a browser send one, so it is free."""
    _rates(settings, tap_saml_login="1/m/ip")
    middleware = throttle.CeremonyThrottleMiddleware(lambda r: HttpResponse())
    factory = RequestFactory()

    def request(method: str) -> HttpRequest:
        req = factory.post("/auth/saml/idp/login/") if method == "post" else factory.get("/auth/saml/idp/login/")
        req.resolver_match = ResolverMatch(_view, (), {}, url_name="saml_login")
        return req

    for _ in range(3):
        assert _process(middleware, request("get")) is None
    assert _process(middleware, request("post")) is None
    response = _process(middleware, request("post"))
    assert response is not None and response.status_code == 429


@pytest.mark.spec("req-tap-auth-passkey-webauthn-17")
def test_unthrottled_routes_pass_through(settings):
    _rates(settings, tap_passkey_login="1/m/ip")
    middleware = throttle.CeremonyThrottleMiddleware(lambda r: HttpResponse())
    req = RequestFactory().post("/auth/passkey/login/")
    req.resolver_match = ResolverMatch(_view, (), {}, url_name="passkey_login")
    for _ in range(3):
        assert _process(middleware, req) is None


@pytest.mark.spec("req-tap-auth-passkey-webauthn-17")
def test_a_missing_rate_refuses_to_start(settings):
    """allauth reads a missing action as "no limit"; the middleware refuses that silence (Q85c)."""
    rates = dict(settings.ACCOUNT_RATE_LIMITS)
    del rates["tap_saml_login"]
    settings.ACCOUNT_RATE_LIMITS = rates
    with pytest.raises(ImproperlyConfigured, match="tap_saml_login"):
        throttle.CeremonyThrottleMiddleware(lambda r: HttpResponse())


@pytest.mark.spec("req-tap-auth-passkey-webauthn-17")
def test_a_namespaced_route_is_still_throttled(settings):
    """Matched on url_name: a `saml_login` mounted under a namespace must not pass unthrottled."""
    _rates(settings, tap_saml_login="1/m/ip")
    middleware = throttle.CeremonyThrottleMiddleware(_view)
    factory = RequestFactory()

    def request() -> HttpRequest:
        req = factory.post("/auth/saml/idp/login/")
        req.resolver_match = ResolverMatch(_view, (), {}, url_name="saml_login", namespaces=["saml"])
        return req

    match = request().resolver_match
    assert match is not None and match.view_name == "saml:saml_login"
    assert _process(middleware, request()) is None
    response = _process(middleware, request())
    assert response is not None and response.status_code == 429


@pytest.mark.spec("req-tap-auth-passkey-webauthn-17")
@pytest.mark.django_db
def test_each_429_logs_one_coded_line_naming_the_route(settings, caplog):
    _rates(settings, tap_passkey_login="1/m/ip")
    client = Client(REMOTE_ADDR="192.0.2.9")
    _post(client, LOGIN_OPTIONS)
    with caplog.at_level("WARNING", logger="tap_auth.throttle"):
        assert _post(client, LOGIN_OPTIONS).status_code == 429
    lines = [r.getMessage() for r in caplog.records if r.name == "tap_auth.throttle"]
    assert lines == ["[c7e4] ceremony throttle refused route=passkey_login_options action=tap_passkey_login"]
    assert "192.0.2.9" not in lines[0]


# ---------------------------------------------------------------------------
# Behind the proxy (req-tap-auth-passkey-webauthn-19; Q144b, tap#706): allauth's `ip` key is TAP's
# client address, tap.proxy_trust.client_ip, read through TapAccountAdapter.get_client_ip.
# ---------------------------------------------------------------------------

NGINX = "172.18.0.7"


def _behind_proxy(settings, count: int = 1) -> None:
    env = {
        serving.TRUSTED_PROXY_HEADER_ENV: "HTTP_X_FORWARDED_PROTO,https",
        serving.TRUSTED_PROXY_IPS_ENV: "172.18.0.0/16",
    }
    with mock.patch.dict(os.environ, env):
        settings.TAP_TRUSTED_PROXY = serving.trusted_proxy()
    settings.TAP_TRUSTED_PROXY_COUNT = count


@pytest.mark.spec("req-tap-auth-passkey-webauthn-19")
def test_allauth_keys_on_taps_client_address(settings):
    from allauth.account.adapter import get_adapter

    _behind_proxy(settings)
    request = RequestFactory().post(LOGIN_OPTIONS, REMOTE_ADDR=NGINX, HTTP_X_FORWARDED_FOR="198.51.100.1")
    assert get_adapter(request).get_client_ip(request) == "198.51.100.1"


@pytest.mark.spec("req-tap-auth-passkey-webauthn-19")
@pytest.mark.django_db
def test_clients_behind_the_declared_proxy_are_counted_apart(settings):
    _rates(settings, tap_passkey_login="1/m/ip")
    _behind_proxy(settings)
    first = Client(REMOTE_ADDR=NGINX, HTTP_X_FORWARDED_FOR="198.51.100.1")
    second = Client(REMOTE_ADDR=NGINX, HTTP_X_FORWARDED_FOR="198.51.100.2")
    assert _post(first, LOGIN_OPTIONS).status_code == 200
    assert _post(second, LOGIN_OPTIONS).status_code == 200
    assert _post(first, LOGIN_OPTIONS).status_code == 429


@pytest.mark.spec("req-tap-auth-passkey-webauthn-19")
@pytest.mark.django_db
def test_a_forwarded_for_from_an_undeclared_peer_does_not_buy_a_new_budget(settings):
    _rates(settings, tap_passkey_login="1/m/ip")
    _behind_proxy(settings)
    first = Client(REMOTE_ADDR="203.0.113.9", HTTP_X_FORWARDED_FOR="198.51.100.1")
    forged = Client(REMOTE_ADDR="203.0.113.9", HTTP_X_FORWARDED_FOR="198.51.100.2")
    assert _post(first, LOGIN_OPTIONS).status_code == 200
    assert _post(forged, LOGIN_OPTIONS).status_code == 429


@pytest.mark.spec("req-tap-auth-passkey-webauthn-19")
@pytest.mark.django_db
def test_a_declared_proxy_that_names_no_client_is_refused_not_pooled(settings):
    """Keying on the proxy would pool every client in one bucket; client_ip refuses instead (403)."""
    _rates(settings, tap_passkey_login="1/m/ip")
    _behind_proxy(settings)
    assert _post(Client(REMOTE_ADDR=NGINX), LOGIN_OPTIONS).status_code == 403
