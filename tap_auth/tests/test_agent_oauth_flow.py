"""The agent authorization server end to end: authorize, token, refresh, use (spec-tap-auth-agent-oauth-v0).

Contract #2 amendment AUD1-AUD6 (tap#1766; George, Q8): a client names the mount it discovered, and every
token it gets carries exactly the instance audience ``<origin>/api/``. mcp-build's condition on AUD6: a
refresh that re-sends ``resource=<origin>/api/mcp/``-style mounts is not refused.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
from django.test import Client

from tap_auth import route_credentials

pytestmark = pytest.mark.django_db

ORIGIN = "http://localhost:8090"
AUDIENCE = ORIGIN + "/api/"
MOUNT = "/api/agentapp/"
REDIRECT = "http://127.0.0.1:33418/callback"
SCOPE = "grid.read"


@pytest.fixture(scope="session")
def signing_pem() -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()


@pytest.fixture(autouse=True)
def server(settings: Any, tmp_path: Path, signing_pem: str) -> Iterator[dict[str, bool]]:
    from tap_auth.idp_adapter import _configured_private_keys

    (tmp_path / "agent-signing.secret.json").write_text(
        json.dumps(
            {
                "scope": "auth",
                "key": "agent-signing",
                "kind": "oidc_signing_key",
                "description": "test signing key",
                "data": {"private_key_pem": signing_pem},
            }
        )
    )
    settings.TAP_SECRETS_ROOT = str(tmp_path)
    settings.TAP_AGENT_OAUTH = {
        "enabled": True,
        "access_token_lifetime_seconds": 3600,
        "refresh_token_lifetime_seconds": 2592000,
        "signing_key_secret": "agent-signing",
    }
    settings.TAP_PASSKEY_ORIGIN = ORIGIN
    settings.ROOT_URLCONF = "tap_auth.tests.oauth_urls"
    _configured_private_keys.cache_clear()
    switches = {MOUNT: True}
    saved = route_credentials._reset_for_tests()
    route_credentials.register_mount_credentials(
        MOUNT, kinds=["oauth_bearer", "session"], is_serving=lambda: switches[MOUNT], signed_request=None
    )
    try:
        yield switches
    finally:
        route_credentials._restore_for_tests(saved)
        _configured_private_keys.cache_clear()


@pytest.fixture
def human(django_user_model: Any) -> Any:
    from django.contrib.auth.models import Group

    user = django_user_model.objects.create_user(username="operator", password="x")
    user.groups.add(Group.objects.get(name="tap_agent_reader"))  # holds ai.delegate
    return user


@pytest.fixture
def oauth_client() -> Any:
    from allauth.idp.oidc.models import Client as OAuthClient

    client = OAuthClient(name="test agent", type=OAuthClient.Type.PUBLIC, skip_consent=True)
    client.set_redirect_uris([REDIRECT])
    client.set_scopes([SCOPE])
    client.set_default_scopes([SCOPE])
    client.set_grant_types(["authorization_code", "refresh_token"])
    client.set_response_types(["code"])
    client.save()
    return client


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def _authorize(browser: Client, oauth_client: Any, challenge: str, resources: list[str]) -> Any:
    params: list[tuple[str, str]] = [
        ("response_type", "code"),
        ("client_id", oauth_client.id),
        ("redirect_uri", REDIRECT),
        ("scope", SCOPE),
        ("state", "s1"),
        ("code_challenge", challenge),
        ("code_challenge_method", "S256"),
        *[("resource", r) for r in resources],
    ]
    return browser.get("/identity/o/authorize?" + urlencode(params))


def _code(response: Any) -> str:
    assert response.status_code == 302, response.content[:500]
    location = urlparse(response["Location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == REDIRECT
    code: str = parse_qs(location.query)["code"][0]
    return code


def _token_request(data: dict[str, Any]) -> Any:
    return Client().post("/identity/o/api/token", data=data)


def _tokens_for(browser: Client, oauth_client: Any, resources: list[str]) -> dict[str, Any]:
    verifier, challenge = _pkce()
    code = _code(_authorize(browser, oauth_client, challenge, resources))
    data: dict[str, Any] = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": REDIRECT,
        "client_id": oauth_client.id,
        "code_verifier": verifier,
    }
    if resources:
        data["resource"] = resources
    response = _token_request(data)
    assert response.status_code == 200, response.content
    tokens: dict[str, Any] = response.json()
    return tokens


def _stored_resources(value: str) -> list[str]:
    from allauth.idp.oidc.models import Token

    token = Token.objects.by_value(value).get()
    resources: list[str] = token.get_resources()
    return resources


@pytest.fixture
def browser(human: Any) -> Client:
    client = Client()
    client.force_login(human)
    return client


def test_a_mount_resource_yields_an_instance_audience_token_that_works(browser: Client, oauth_client: Any) -> None:
    tokens = _tokens_for(browser, oauth_client, [ORIGIN + MOUNT])
    assert _stored_resources(tokens["access_token"]) == [AUDIENCE]
    assert _stored_resources(tokens["refresh_token"]) == [AUDIENCE]
    response = Client().get(MOUNT + "bearer", HTTP_AUTHORIZATION=f"Bearer {tokens['access_token']}")
    assert response.status_code == 200, response.content
    assert response.json() == {"user": "operator", "kind": "oauth_bearer"}


def test_no_resource_is_bound_to_the_instance_at_issue(browser: Client, oauth_client: Any) -> None:
    tokens = _tokens_for(browser, oauth_client, [])
    assert _stored_resources(tokens["access_token"]) == [AUDIENCE]


def test_refresh_that_resends_the_mount_succeeds_with_the_same_audience(browser: Client, oauth_client: Any) -> None:
    """mcp-build's AUD6 condition: Claude Code re-sends the mount resource on refresh."""
    tokens = _tokens_for(browser, oauth_client, [ORIGIN + MOUNT])
    response = _token_request(
        {
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": oauth_client.id,
            "resource": ORIGIN + MOUNT,
        }
    )
    assert response.status_code == 200, response.content
    fresh = response.json()
    assert _stored_resources(fresh["access_token"]) == [AUDIENCE]
    assert _stored_resources(fresh["refresh_token"]) == [AUDIENCE]
    ok = Client().get(MOUNT + "bearer", HTTP_AUTHORIZATION=f"Bearer {fresh['access_token']}")
    assert ok.status_code == 200


@pytest.mark.parametrize(
    "resource",
    [ORIGIN + "/api/notserving/", "https://elsewhere.example" + MOUNT, AUDIENCE],
)
def test_refresh_naming_anything_but_a_serving_mount_is_invalid_target(
    browser: Client, oauth_client: Any, resource: str
) -> None:
    tokens = _tokens_for(browser, oauth_client, [ORIGIN + MOUNT])
    response = _token_request(
        {
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": oauth_client.id,
            "resource": resource,
        }
    )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_target"


def test_a_switched_off_mount_cannot_be_requested(browser: Client, oauth_client: Any, server: dict[str, bool]) -> None:
    server[MOUNT] = False
    _verifier, challenge = _pkce()
    response = _authorize(browser, oauth_client, challenge, [ORIGIN + MOUNT])
    assert response.status_code == 400 and b"invalid_target" in response.content


def test_an_unknown_resource_at_authorize_gets_no_code(browser: Client, oauth_client: Any) -> None:
    _verifier, challenge = _pkce()
    response = _authorize(browser, oauth_client, challenge, ["https://elsewhere.example/api/"])
    assert response.status_code == 400 and b"invalid_target" in response.content


def test_discovery_advertises_only_what_is_served() -> None:
    response = Client().get("/.well-known/openid-configuration")
    assert response.status_code == 200
    doc = response.json()
    assert doc["issuer"] == ORIGIN
    assert doc["grant_types_supported"] == ["authorization_code", "refresh_token"]
    assert doc["response_types_supported"] == ["code"]
    assert doc["code_challenge_methods_supported"] == ["S256"]
    for gone in ("device_authorization_endpoint", "end_session_endpoint", "userinfo_endpoint", "registration_endpoint"):
        assert gone not in doc
    assert SCOPE in doc["scopes_supported"]


@pytest.mark.parametrize(
    "path", ["/identity/o/device", "/identity/o/logout", "/identity/o/api/device/code", "/identity/o/api/userinfo"]
)
def test_closed_idp_routes_answer_403_to_everyone(path: str, browser: Client) -> None:
    # A closed route answers 403 to every caller, signed in or not (tap_auth.allauth_surface).
    assert browser.get(path).status_code == 403
    assert browser.post(path).status_code == 403
    assert Client().get(path).status_code == 403


def test_protected_resource_metadata_serves_only_a_serving_mount(server: dict[str, bool]) -> None:
    response = Client().get("/.well-known/oauth-protected-resource" + MOUNT)
    assert response.status_code == 200
    assert response.json() == {
        "resource": ORIGIN + MOUNT,
        "authorization_servers": [ORIGIN],
        "scopes_supported": response.json()["scopes_supported"],
        "bearer_methods_supported": ["header"],
    }
    assert SCOPE in response.json()["scopes_supported"]
    assert Client().get("/.well-known/oauth-protected-resource/api/unknown/").status_code == 404
    server[MOUNT] = False
    assert Client().get("/.well-known/oauth-protected-resource" + MOUNT).status_code == 404


def test_the_discovery_challenge_points_at_a_document_that_exists() -> None:
    challenge = Client().get(MOUNT + "bearer")["WWW-Authenticate"]
    url = challenge.split('resource_metadata="', 1)[1].split('"', 1)[0]
    assert Client().get(url.removeprefix(ORIGIN)).status_code == 200


def test_authorize_refuses_the_instance_audience_named_directly(browser: Client, oauth_client: Any) -> None:
    """PR #1796 review: authorize refuses what the token endpoint refuses."""
    _verifier, challenge = _pkce()
    response = _authorize(browser, oauth_client, challenge, [AUDIENCE])
    assert response.status_code == 400 and b"invalid_target" in response.content


def test_a_human_without_ai_delegate_cannot_authorize_an_agent(oauth_client: Any, django_user_model: Any) -> None:
    """req-tap-auth-oauth-delegated-actor-3: consent needs ai.delegate."""
    plain = django_user_model.objects.create_user(username="no-delegate", password="x")
    browser = Client()
    browser.force_login(plain)
    _verifier, challenge = _pkce()
    response = _authorize(browser, oauth_client, challenge, [ORIGIN + MOUNT])
    assert response.status_code == 403


def test_losing_ai_delegate_stops_refresh_and_code_exchange(browser: Client, oauth_client: Any, human: Any) -> None:
    """PR #1796 review (Grok): removing ai.delegate stops the grant at the token endpoint too."""
    from django.contrib.auth.models import Group

    tokens = _tokens_for(browser, oauth_client, [ORIGIN + MOUNT])
    verifier, challenge = _pkce()
    code = _code(_authorize(browser, oauth_client, challenge, [ORIGIN + MOUNT]))
    human.groups.remove(Group.objects.get(name="tap_agent_reader"))
    refresh = _token_request(
        {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": oauth_client.id}
    )
    assert refresh.status_code == 400 and refresh.json()["error"] == "invalid_grant"
    exchange = _token_request(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "client_id": oauth_client.id,
            "code_verifier": verifier,
        }
    )
    assert exchange.status_code == 400 and exchange.json()["error"] == "invalid_grant"


def test_machine_endpoints_answer_anonymous_callers_through_the_login_wall(oauth_client: Any) -> None:
    """PR #1796 review (Grok): through the real middleware stack, the login wall never redirects a machine call."""
    anonymous = Client()
    for path in (
        "/.well-known/openid-configuration",
        "/.well-known/jwks.json",
        "/.well-known/oauth-protected-resource" + MOUNT,
    ):
        response = anonymous.get(path)
        assert response.status_code == 200 and response["Content-Type"].startswith("application/json"), path
    token = anonymous.post(
        "/identity/o/api/token", {"grant_type": "authorization_code", "code": "nope", "client_id": oauth_client.id}
    )
    assert token.status_code == 400 and token["Content-Type"].startswith("application/json")
    revoke = anonymous.post("/identity/o/api/revoke", {"token": "nope", "client_id": oauth_client.id})
    assert revoke.status_code != 302


def test_a_refused_delegation_is_indistinguishable_from_a_bad_grant(
    browser: Client, oauth_client: Any, human: Any
) -> None:
    """PR #1796 review (Codex): the refusal says nothing about the grant's holder."""
    from django.contrib.auth.models import Group

    tokens = _tokens_for(browser, oauth_client, [ORIGIN + MOUNT])
    bogus = _token_request(
        {"grant_type": "refresh_token", "refresh_token": "not-a-token", "client_id": oauth_client.id}
    )
    human.groups.remove(Group.objects.get(name="tap_agent_reader"))
    denied = _token_request(
        {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": oauth_client.id}
    )
    assert (denied.status_code, denied.json()) == (bogus.status_code, bogus.json())


# --- an MCP client's discovery, in its own order (X2 local proof, 2026-12-07) ----------------------------


@pytest.mark.spec("req-tap-auth-oauth-server-6")
def test_an_mcp_client_discovers_the_server_in_sdk_order_and_gets_an_instance_token(
    browser: Client, oauth_client: Any
) -> None:
    """401 challenge → RFC 9728 document → RFC 8414 metadata (tried before OIDC discovery) → authorize and
    token, each naming the mount as RFC 8707 ``resource`` → a token whose audience is the instance's."""
    challenge = Client().get(MOUNT + "bearer")
    assert challenge.status_code == 401
    prm_url = challenge["WWW-Authenticate"].split('resource_metadata="', 1)[1].split('"', 1)[0]
    prm = Client().get(prm_url.removeprefix(ORIGIN))
    assert prm.status_code == 200 and prm["Content-Type"] == "application/json"
    resource = prm.json()["resource"]
    issuer = prm.json()["authorization_servers"][0]
    assert (resource, issuer) == (ORIGIN + MOUNT, ORIGIN)

    metadata = Client().get("/.well-known/oauth-authorization-server")
    assert metadata.status_code == 200, metadata.content[:300]
    assert metadata["Content-Type"] == "application/json"
    doc = metadata.json()
    # RFC 8414 §3.3: the issuer is the URL the metadata was fetched under, and the required members are there.
    assert doc["issuer"] == issuer
    for required in ("authorization_endpoint", "token_endpoint", "response_types_supported"):
        assert doc[required], required
    assert doc["code_challenge_methods_supported"] == ["S256"]
    assert doc == Client().get("/.well-known/openid-configuration").json(), "one document, two discovery URLs"

    tokens = _tokens_for(browser, oauth_client, [resource])  # resource on authorize AND token
    assert _stored_resources(tokens["access_token"]) == [AUDIENCE]
    assert _stored_resources(tokens["refresh_token"]) == [AUDIENCE]
    assert Client().get(MOUNT + "bearer", HTTP_AUTHORIZATION=f"Bearer {tokens['access_token']}").status_code == 200


@pytest.mark.spec("req-tap-auth-oauth-server-7")
@pytest.mark.parametrize(
    "path",
    [
        "/.well-known/oauth-authorization-server/api/agentapp/",
        "/.well-known/something-else",
        "/.well-known/",
    ],
)
def test_an_unknown_well_known_path_is_a_json_404_not_a_sign_in_redirect(path: str) -> None:
    response = Client().get(path)
    assert response.status_code == 404, (response.status_code, response.get("Location"))
    assert response["Content-Type"] == "application/json"
    assert Client().post(path).status_code == 405, "only GET and HEAD read a well-known document"


@pytest.mark.spec("req-tap-auth-oauth-server-7")
@pytest.mark.parametrize("path", ["/.well-known/oauth-authorization-server", "/.well-known/openid-configuration"])
def test_with_the_server_off_well_known_still_answers_404(settings: Any, path: str) -> None:
    """Production's own assembly with the server off: no idp route, and /.well-known/ answers 404, never a
    redirect to sign in, over HTTP (PR #1838 review)."""
    import types

    from django.urls import clear_url_caches, include
    from django.urls import path as url_path

    from tap_auth import root_urls

    settings.TAP_AGENT_OAUTH = {}
    off = types.ModuleType("tap_auth_tests_off_urls")
    off.urlpatterns = [*root_urls._patterns(), url_path("", include("tap_web.urls"))]  # type: ignore[attr-defined]
    assert [p.name for p in off.urlpatterns[:-1]] == ["well_known_unknown"]
    settings.ROOT_URLCONF = off
    clear_url_caches()
    try:
        response = Client().get(path)
        assert response.status_code == 404, (response.status_code, response.get("Location"))
        assert response["Content-Type"] == "application/json"
    finally:
        clear_url_caches()
