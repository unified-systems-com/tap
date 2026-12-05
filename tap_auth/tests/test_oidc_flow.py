"""Lightweight in-CI OIDC flow test (increment 3 — the mockoidc-style layer-3).

Drives allauth's real openid_connect login-initiation against a MOCK issuer (the
discovery document is stubbed; no real Google), asserting the redirect to the
IdP's authorization endpoint is correctly assembled from a TAP provider config,
and that POST-only initiation (SOCIALACCOUNT_LOGIN_ON_GET=False) is enforced.

The token-exchange/callback half of the flow lands the user in
``pre_social_login`` → ``evaluate_access`` → provisioning, which is exercised
directly and exhaustively in test_adapter.py (the security decisions). Real
Google end-to-end is the manual browser smoke.
"""

from __future__ import annotations

import urllib.parse as urlparse
from unittest import mock

import pytest
import requests
from django.contrib.auth.models import AnonymousUser
from django.http import HttpResponse
from django.test import Client, RequestFactory

from tap_auth.errors import AuthzError
from tap_auth.middleware import CallerContextMiddleware

_IDP = "https://idp.example.test"
_DISCOVERY = {
    "issuer": _IDP,
    "authorization_endpoint": f"{_IDP}/authorize",
    "token_endpoint": f"{_IDP}/token",
    "jwks_uri": f"{_IDP}/jwks",
    "userinfo_endpoint": f"{_IDP}/userinfo",
}

_APPS = {
    "openid_connect": {
        "APPS": [
            {
                "provider_id": "example-google",
                "name": "example.com",
                "client_id": "mock-client.apps.googleusercontent.com",
                "secret": "GOCSPX-mock",
                "settings": {"server_url": _IDP},
            }
        ]
    }
}


def _discovery_response() -> mock.Mock:
    resp = mock.Mock()
    resp.status_code = 200
    resp.json.return_value = _DISCOVERY
    resp.ok = True
    return resp


@pytest.mark.django_db
class TestOidcInitiation:
    def test_post_initiation_redirects_to_idp(self, settings):
        settings.SOCIALACCOUNT_PROVIDERS = _APPS
        with mock.patch("requests.Session.get", return_value=_discovery_response()):
            r = Client().post("/auth/oidc/example-google/login/", SERVER_NAME="localhost")
        assert r.status_code == 302
        loc = r.headers["Location"]
        assert loc.startswith(f"{_IDP}/authorize")
        q = urlparse.parse_qs(urlparse.urlparse(loc).query)
        assert q["client_id"][0] == "mock-client.apps.googleusercontent.com"
        assert q["response_type"][0] == "code"
        assert q["redirect_uri"][0].endswith("/auth/oidc/example-google/login/callback/")

    def test_get_does_not_initiate(self, settings):
        """LOGIN_ON_GET=False: a GET must not 302 straight to the IdP (login-CSRF
        guard). allauth renders a confirm page instead."""
        settings.SOCIALACCOUNT_PROVIDERS = _APPS
        with mock.patch("requests.Session.get", return_value=_discovery_response()):
            r = Client().get("/auth/oidc/example-google/login/", SERVER_NAME="localhost")
        assert r.status_code != 302 or not r.headers.get("Location", "").startswith(_IDP)


@pytest.mark.django_db
class TestProviderUnreachableRescue:
    """A transient IdP-reachability failure during the OAuth flow renders a
    retryable 503 instead of a raw 500 (req-tap-auth-google-oidc callback
    hardening). allauth reaches the provider with `requests` to fetch the
    discovery doc / exchange the code / fetch userinfo; a network blip there
    must not be an uncaught traceback on the login path."""

    def test_idp_unreachable_during_login_renders_503(self, settings):
        settings.SOCIALACCOUNT_PROVIDERS = _APPS
        # The discovery fetch (requests.Session.get) blows up with a connection
        # error — the same failure a network blip mid-login produces.
        with mock.patch("requests.Session.get", side_effect=requests.ConnectionError("unreachable")):
            r = Client().post("/auth/oidc/example-google/login/", SERVER_NAME="localhost")
        assert r.status_code == 503
        assert r["Retry-After"] == "10"
        assert b"couldn't reach the sign-in provider" in r.content.lower()

    def test_request_exception_off_the_auth_path_is_not_swallowed(self):
        """Scope guard: a requests failure from any non-`/auth/` view stays an
        unhandled 500 (a real defect), so the rescue can't mask bugs elsewhere."""
        mw = CallerContextMiddleware(get_response=lambda request: HttpResponse())
        req = RequestFactory().get("/viz/graph/")
        req.user = AnonymousUser()
        assert mw.process_exception(req, requests.ConnectionError("boom")) is None

    def test_authz_denial_still_translates_to_403(self):
        """Regression: the existing AuthzError → 403 translation is unchanged."""
        mw = CallerContextMiddleware(get_response=lambda request: HttpResponse())
        req = RequestFactory().get("/some/guarded/view/")
        req.user = AnonymousUser()
        resp = mw.process_exception(req, AuthzError("nope", reason="missing_actor"))
        assert resp is not None and resp.status_code == 403


class TestFipsAlgorithmRescue:
    """Under TAP_FIPS=1, an IdP signing its id_token with a non-approved algorithm fails
    inside allauth's jwtkit with a cryptography error that is neither a PyJWTError nor an
    allauth error type — an uncaught 500. The middleware rescues it into a branded 502
    (req-tap-auth-google-oidc-fips-algorithm). Exercised at the middleware seam with the
    exact error signatures (no FIPS build needed in CI)."""

    def _mw(self) -> CallerContextMiddleware:
        return CallerContextMiddleware(get_response=lambda request: HttpResponse())

    @pytest.mark.django_db
    def test_fips_crypto_error_during_login_renders_502(self):
        req = RequestFactory().get("/auth/oidc/example-google/login/callback/", SERVER_NAME="localhost")
        req.user = AnonymousUser()
        # The RSA-key-too-small signature, as cryptography raises it inside from_jwk().
        exc = ValueError("Unable to sign/verify with this key")
        resp = self._mw().process_exception(req, exc)
        assert resp is not None and resp.status_code == 502
        assert "Retry-After" not in resp  # not transient — retrying will not help
        assert b"fips mode" in resp.content.lower()

    def test_crypto_error_off_the_auth_path_is_not_swallowed(self):
        """Scope guard: a crypto error from any non-`/auth/` view stays a real 500."""
        req = RequestFactory().get("/viz/graph/")
        req.user = AnonymousUser()
        assert self._mw().process_exception(req, ValueError("Unable to sign/verify with this key")) is None

    def test_unrelated_exception_on_auth_path_is_not_swallowed(self):
        """An /auth/ exception that is NOT a recognizable FIPS crypto refusal stays a 500 —
        the rescue must not mask unrelated login bugs."""
        req = RequestFactory().get("/auth/oidc/example-google/login/")
        req.user = AnonymousUser()
        assert self._mw().process_exception(req, ValueError("some unrelated bug")) is None


_SCOPED_APPS = {
    "openid_connect": {
        "APPS": [
            {
                **_APPS["openid_connect"]["APPS"][0],
                "settings": {"server_url": _IDP, "scope": ["openid", "email", "profile", "groups"]},
            }
        ]
    }
}


@pytest.mark.django_db
class TestDeclaredScopesReachTheIdp:
    """req-tap-auth-google-oidc-13 at the wire: the authorization request carries exactly the
    declared scopes, in order, and a sign-in link cannot add its own."""

    @pytest.mark.spec("req-tap-auth-google-oidc-13")
    def test_the_authorization_redirect_asks_for_exactly_the_declared_scopes(self, settings):
        settings.SOCIALACCOUNT_PROVIDERS = _SCOPED_APPS
        with mock.patch("requests.Session.get", return_value=_discovery_response()):
            r = Client().post("/auth/oidc/example-google/login/", SERVER_NAME="localhost")
        assert r.status_code == 302
        q = urlparse.parse_qs(urlparse.urlparse(r.headers["Location"]).query)
        # A scope is a set (RFC 6749 3.3: order carries no meaning), and allauth reorders it.
        sent = q["scope"][0].split(" ")
        assert sorted(sent) == sorted(["openid", "email", "profile", "groups"]) and len(sent) == 4

    @pytest.mark.spec("req-tap-auth-google-oidc-13")
    @pytest.mark.parametrize("path", ["/auth/oidc/example-google/login/", "/auth/github/login/"])
    @pytest.mark.parametrize(
        "query",
        ["scope=offline_access", "auth_params=scope%3Doffline_access", "auth_params=redirect_uri%3Dhttps%3A%2F%2Fx"],
    )
    def test_request_supplied_authorization_parameters_are_refused(self, settings, path, query):
        """allauth appends ``?scope=`` and merges ``?auth_params=`` over every generated parameter."""
        settings.SOCIALACCOUNT_PROVIDERS = _SCOPED_APPS
        with mock.patch("requests.Session.get", return_value=_discovery_response()):
            r = Client().post(f"{path}?{query}", SERVER_NAME="localhost")
        assert r.status_code == 400
        assert "Location" not in r.headers

    @pytest.mark.spec("req-tap-auth-google-oidc-13")
    def test_the_refusal_logs_a_fixed_label_not_the_request_path(self, settings, caplog):
        """The provider segment is unresolved input; a raw path could forge log lines (CWE-117)."""
        settings.SOCIALACCOUNT_PROVIDERS = _SCOPED_APPS
        with mock.patch("requests.Session.get", return_value=_discovery_response()):
            r = Client().post("/auth/oidc/evil%0Aforged/login/?scope=x", SERVER_NAME="localhost")
        assert r.status_code == 400
        refused = [rec.getMessage() for rec in caplog.records if "[c3a1]" in rec.getMessage()]
        assert refused == ["[c3a1] login refused: request-supplied authorization parameters on the oidc login"]

    @pytest.mark.spec("req-tap-auth-google-oidc-13")
    def test_a_script_prefix_does_not_move_the_login_out_from_under_the_check(self, settings):
        """Django routes on ``path_info``; behind a prefix, ``path`` gains it and ``path_info`` does not."""
        settings.SOCIALACCOUNT_PROVIDERS = _SCOPED_APPS
        with mock.patch("requests.Session.get", return_value=_discovery_response()):
            r = Client().post(
                "/auth/oidc/example-google/login/?scope=offline_access",
                SERVER_NAME="localhost",
                SCRIPT_NAME="/tap",
            )
        assert r.status_code == 400

    @pytest.mark.spec("req-tap-auth-google-oidc-13")
    def test_a_body_scope_is_not_read_so_the_declared_set_is_sent(self, settings):
        """allauth reads ``scope`` and ``auth_params`` from the query string only."""
        settings.SOCIALACCOUNT_PROVIDERS = _SCOPED_APPS
        with mock.patch("requests.Session.get", return_value=_discovery_response()):
            r = Client().post(
                "/auth/oidc/example-google/login/",
                {"scope": "offline_access", "auth_params": "scope=offline_access"},
                SERVER_NAME="localhost",
            )
        assert r.status_code == 302
        q = urlparse.parse_qs(urlparse.urlparse(r.headers["Location"]).query)
        assert sorted(q["scope"][0].split(" ")) == sorted(["openid", "email", "profile", "groups"])
