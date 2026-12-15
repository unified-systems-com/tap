"""The sign-in ceremony routes are throttled per client (req-tap-auth-passkey-webauthn-17).

Each test states the rate it runs under through ``ACCOUNT_RATE_LIMITS`` so the threshold is the
test's own, not the shipped number; one test pins that every shipped action has a stated rate.
"""

from __future__ import annotations

import json

import pytest
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse
from django.test import Client, RequestFactory
from django.urls import ResolverMatch, reverse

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
def test_saml_sign_in_start_is_throttled_by_name_including_get(settings):
    """`saml_login` is not mounted yet; the throttle names it, so it applies the moment it is. Its
    sign-in start is a GET, which allauth's limiter exempts unless told otherwise."""
    _rates(settings, tap_saml_login="1/m/ip")
    middleware = throttle.CeremonyThrottleMiddleware(lambda r: HttpResponse())
    factory = RequestFactory()

    def request() -> HttpRequest:
        req = factory.get("/auth/saml/idp/login/")
        req.resolver_match = ResolverMatch(_view, (), {}, url_name="saml_login")
        return req

    assert _process(middleware, request()) is None
    response = _process(middleware, request())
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
        req = factory.get("/auth/saml/idp/login/")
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
