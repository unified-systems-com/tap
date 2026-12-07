"""tap_api's mount rules: router hook, reserved labels, declared credentials, the route switch (spec-tap-api-v0).

Fixture apps are mounted through tap_api's own code by ``tap_api.tests.fixture_api``; the real URLconf is
used where the behaviour is the installed apps' (tap_grid's routes, ``/api/docs``).
"""

from __future__ import annotations

import ast
import hashlib
import hmac
import json
import logging
from collections.abc import Iterator
from datetime import timedelta
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.core.management import CommandError, call_command
from django.test import Client
from django.utils import timezone
from ninja import Router

from tap_api import mounts as mounts_module
from tap_api.models import ApiRoute
from tap_api.mounts import RESERVED_LABELS, operation_kinds, resolve_mounts
from tap_api.tests import fixture_api
from tap_auth import route_credentials
from tap_auth.audit import MESSAGE_CODE
from tap_auth.ninja_auth import SESSION, Accepts

pytestmark = pytest.mark.django_db

ORIGIN = "http://localhost:8090"
AUDIENCE = ORIGIN + "/api/"
_LEAK_CANARY = "tap-api-leak-canary-0123456789abcdef"
_KEY_CANARY = "tap-api-hmac-canary-key"
REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def fixture_urls(settings: Any, tmp_path: Path) -> Iterator[None]:
    """The fixture URLconf, with its switched mounts registered and the OAuth server on."""
    settings.ROOT_URLCONF = "tap_api.tests.fixture_api"
    settings.TAP_AGENT_OAUTH = {"enabled": True}
    settings.TAP_PASSKEY_ORIGIN = ORIGIN
    settings.TAP_SECRETS_ROOT = str(tmp_path)
    doc = {
        "scope": "signedfix",
        "key": "hmac_key",
        "kind": "signedfix_hmac_key",
        "description": "test HMAC key",
        "data": {"hmac_key": _KEY_CANARY},
    }
    (tmp_path / "hmac_key.secret.json").write_text(json.dumps(doc))
    saved = route_credentials._reset_for_tests()
    fixture_api.register()
    fixture_api.CALLS.clear()
    fixture_api.PREFLIGHT_PROBLEMS.clear()
    try:
        yield
    finally:
        route_credentials._restore_for_tests(saved)


@pytest.fixture(autouse=True)
def _capture(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="tap_auth")


def _audits(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [r.__dict__["message_data"] for r in caplog.records if getattr(r, "message_code", None) == MESSAGE_CODE]


def _on(label: str, serving: bool = True) -> None:
    ApiRoute.objects.update_or_create(app_label=label, defaults={"serving": serving})


@pytest.fixture
def human(django_user_model: Any) -> Any:
    return django_user_model.objects.create_user(username="human", password="x")


@pytest.fixture
def delegator(django_user_model: Any) -> Any:
    """A human who may let an agent act for them: ``tap_agent_reader`` holds ``ai.delegate`` (and grid.read).

    Every bearer token's human must hold ``ai.delegate`` or the token is refused as ``revoked``
    (tap_auth P2, req-tap-auth-oauth-delegated-actor-3).
    """
    from django.contrib.auth.models import Group

    user = django_user_model.objects.create_user(username="delegator", password="x")
    user.groups.add(Group.objects.get(name="tap_agent_reader"))
    return user


@pytest.fixture
def actor(django_user_model: Any) -> Any:
    existing = django_user_model.objects.filter(tap_builtin_key="tap_cares.receiver").first()
    return existing or django_user_model.objects.create_user(
        username="receiver-actor", tap_builtin_key="tap_cares.receiver"
    )


def _token(user: Any, *, resources: list[str] | None = None, scopes: list[str] | None = None) -> Any:
    from allauth.idp.oidc.models import Client as OAuthClient
    from allauth.idp.oidc.models import Token

    client = OAuthClient.objects.create(name="test agent", type=OAuthClient.Type.PUBLIC)
    token = Token(
        client=client, user=user, type=Token.Type.ACCESS_TOKEN, expires_at=timezone.now() + timedelta(seconds=600)
    )
    token.set_value(_LEAK_CANARY)
    token.set_user_auth_hash()
    token.set_scopes(["grid.read"] if scopes is None else scopes)
    token.set_resources([AUDIENCE] if resources is None else resources)
    token.save()
    return token


BEARER: dict[str, Any] = {"HTTP_AUTHORIZATION": f"Bearer {_LEAK_CANARY}"}


def _signed(body: bytes) -> dict[str, Any]:
    signature = "sha256=" + hmac.new(_KEY_CANARY.encode(), body, hashlib.sha256).hexdigest()
    return {"HTTP_X_FIXTURE_SIGNATURE": signature}


# --- router hook ------------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-api-router-hook-1")
@pytest.mark.spec("req-tap-api-core-routes-1")
def test_a_core_app_is_mounted_like_a_plugin(logged_in_client: Client) -> None:
    from tap_api.mounts import installed_mounts

    grid = next(m for m in installed_mounts() if m.label == "tap_grid")
    assert grid.prefix == "/api/tap_grid/"
    assert grid.kinds == {"session"}
    assert logged_in_client.get("/api/tap_grid/entity-types/").status_code == 200


@pytest.mark.spec("req-tap-api-router-hook-2")
def test_a_hook_returning_none_mounts_nothing() -> None:
    assert resolve_mounts([fixture_api.app("nothing", None)]) == []


@pytest.mark.spec("req-tap-api-router-hook-3")
def test_defining_the_hook_imports_no_ninja() -> None:
    for module in ("tap_grid/apps.py", "tap_plugins/base.py"):
        tree = ast.parse((REPO / module).read_text())
        top_level = [n for n in tree.body if isinstance(n, ast.Import | ast.ImportFrom)]
        names = [getattr(n, "module", None) or n.names[0].name for n in top_level]
        assert not [n for n in names if n and n.split(".")[0] == "ninja"], module


# --- route shape and reserved labels ----------------------------------------------------------------


@pytest.mark.spec("req-tap-api-route-shape-1")
@pytest.mark.spec("req-tap-api-route-shape-2")
def test_routes_live_under_the_verbatim_label(logged_in_client: Client) -> None:
    assert logged_in_client.get("/api/tap_grid/entity-types/").status_code == 200
    assert logged_in_client.get("/api/tap-grid/entity-types/").status_code == 404
    assert logged_in_client.get("/api/entity-types/").status_code == 404
    assert Client().get("/api/entity-types/").status_code == 404


@pytest.mark.spec("req-tap-api-reserved-labels-1")
@pytest.mark.parametrize("label", ["docs", "v1"])
def test_a_reserved_label_refuses_boot(label: str) -> None:
    with pytest.raises(ImproperlyConfigured, match="reserves"):
        resolve_mounts([fixture_api.app(label, Router())])


@pytest.mark.spec("req-tap-api-reserved-labels-1")
def test_a_reserved_label_refuses_boot_without_a_router() -> None:
    from types import SimpleNamespace

    with pytest.raises(ImproperlyConfigured, match="reserves"):
        resolve_mounts([SimpleNamespace(label="v1", name="fixtures.v1", verbose_name="V1")])
    with pytest.raises(ImproperlyConfigured, match="reserves"):
        resolve_mounts([fixture_api.app("docs", None)])


@pytest.mark.spec("req-tap-api-reserved-labels-2")
def test_one_reserved_list_feeds_the_urlconf() -> None:
    from tap_api.api import api

    assert RESERVED_LABELS == {"docs", "openapi.json", "v1"}
    assert api.docs_url == "/docs" and api.openapi_url == "/openapi.json"
    source = (REPO / "tap_api/transition.py").read_text()
    assert "V1_SEGMENT" in source and '"/v1' not in source


# --- the description (Q9) ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-api-route-shape-4")
def test_the_production_description_refuses_anonymous(client: Client) -> None:
    for url in ("/api/docs", "/api/openapi.json"):
        assert client.get(url).status_code == 401


@pytest.mark.spec("req-tap-api-route-shape-4")
@pytest.mark.parametrize("url", ["/api/docs", "/api/openapi.json"])
def test_the_description_is_not_public(
    url: str, fixture_urls: None, client: Client, human: Any, delegator: Any
) -> None:
    # The fixture URLconf serves the description from the same factory (new_api) as production. The
    # real URLconf is never imported with the OAuth server on: tap/urls.py reads that setting at import.
    anonymous = client.get(url)
    assert anonymous.status_code == 401
    assert anonymous["WWW-Authenticate"] == "Bearer"
    _token(delegator)
    assert Client().get(url, **BEARER).status_code == 200
    client.force_login(human)
    assert client.get(url).status_code == 200


@pytest.mark.spec("req-tap-api-route-shape-4")
def test_a_bad_token_on_the_description_never_falls_back_to_the_session(
    fixture_urls: None, client: Client, human: Any, caplog: pytest.LogCaptureFixture
) -> None:
    _token(human, resources=["https://elsewhere.example/api/"])
    client.force_login(human)
    response = client.get("/api/openapi.json", **BEARER)
    assert response.status_code == 401
    assert response.content == b""
    assert [a["reason"] for a in _audits(caplog)] == ["wrong_audience"]
    signed = client.get("/api/openapi.json", HTTP_AUTHORIZATION="Basic Zm9vOmJhcg==")
    assert signed.status_code == 401


# --- declared credentials ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-api-credentials-1")
def test_no_declaration_is_session_only(fixture_urls: None, client: Client, human: Any) -> None:
    client.force_login(human)
    assert client.get("/api/plainfix/thing").json()["kind"] == "session"
    refused = client.get("/api/plainfix/thing", **BEARER)
    assert refused.status_code == 401
    assert refused["WWW-Authenticate"] == 'Bearer error="invalid_token"'


def _router_with(**op_kwargs: Any) -> Router:
    router = Router()

    @router.get("/x", **op_kwargs)
    def x(request: Any) -> dict[str, str]:
        return {}

    return router


class _SubAccepts(Accepts):
    pass


def _foreign(request: Any) -> Any:
    return request.user


_foreign.credential_kind = "oauth_bearer"  # type: ignore[attr-defined]


@pytest.mark.spec("req-tap-api-credentials-2")
@pytest.mark.spec("req-tap-api-credentials-4")
@pytest.mark.spec("req-tap-api-credentials-5")
@pytest.mark.parametrize(
    "auth",
    [None, [], _foreign, [_foreign], _SubAccepts("session"), [SESSION, Accepts("oauth_bearer")]],
    ids=["none", "empty", "foreign", "foreign-list", "subclass", "two-callbacks"],
)
def test_a_bad_auth_declaration_refuses_boot_naming_the_operation(auth: Any) -> None:
    with pytest.raises(ImproperlyConfigured, match=r"app 'bad': operation GET /x \(x\)"):
        operation_kinds("bad", _router_with(auth=auth))


@pytest.mark.spec("req-tap-api-credentials-5")
def test_router_level_auth_is_read_after_inheritance() -> None:
    router = Router(auth=Accepts("oauth_bearer"))

    @router.get("/x")
    def x(request: Any) -> dict[str, str]:
        return {}

    assert operation_kinds("inherit", router) == {"oauth_bearer"}
    empty = Router(auth=[])

    @empty.get("/y")
    def y(request: Any) -> dict[str, str]:
        return {}

    with pytest.raises(ImproperlyConfigured):
        operation_kinds("inherit_empty", empty)


#: Held in a variable, as a real router would hold it: Ninja reads ``auth=[]`` as "no auth" on a router
#: (the fail-open found in review round 6 of #1783).
NO_AUTH: list[Any] = []


@pytest.mark.spec("req-tap-api-credentials-5")
def test_an_empty_list_held_in_a_variable_refuses_boot() -> None:
    router = Router(auth=NO_AUTH)

    @router.post("/z")
    def z(request: Any) -> dict[str, str]:
        return {}

    with pytest.raises(ImproperlyConfigured, match=r"app .varempty.: operation POST /z"):
        resolve_mounts([fixture_api.app("varempty", router, preflight=lambda: [])])
    op_router = Router()

    @op_router.post("/z", auth=NO_AUTH)
    def z2(request: Any) -> dict[str, str]:
        return {}

    with pytest.raises(ImproperlyConfigured):
        resolve_mounts([fixture_api.app("varempty2", op_router, preflight=lambda: [])])


@pytest.mark.spec("req-tap-api-credentials-4")
def test_the_api_root_stays_public(client: Client) -> None:
    assert client.get("/api/").json() == {"version": "1", "latest": True}


@pytest.mark.spec("req-tap-api-credentials-3")
def test_registered_at_mount(fixture_urls: None) -> None:
    agent = route_credentials.mount_for_path("/api/agentfix/x")
    assert agent is not None and agent.mount == "/api/agentfix/"
    assert agent.kinds == {"session", "oauth_bearer"}
    signed = route_credentials.mount_for_path("/api/signedfix/hook")
    assert signed is not None and signed.signed_request is fixture_api.SCHEME
    assert route_credentials.mount_for_path("/api/plainfix/thing") is None


def test_signed_scheme_hook_matches_the_kinds() -> None:
    with pytest.raises(ImproperlyConfigured, match="api_signed_request_scheme"):
        resolve_mounts([fixture_api.app("nohook", fixture_api.signed, preflight=lambda: [])])
    with pytest.raises(ImproperlyConfigured, match="api_signed_request_scheme"):
        resolve_mounts(
            [fixture_api.app("extrahook", fixture_api.plain, preflight=lambda: [], scheme=fixture_api.SCHEME)]
        )


# --- route switch -----------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-api-route-switch-1")
def test_installs_off(
    fixture_urls: None, client: Client, human: Any, actor: Any, caplog: pytest.LogCaptureFixture
) -> None:
    _token(human)
    assert client.get("/api/agentfix/bearer", **BEARER).status_code == 404
    body = b'{"m": 1}'
    assert client.post("/api/signedfix/hook", body, content_type="application/json", **_signed(body)).status_code == 404
    assert fixture_api.CALLS == []
    assert _audits(caplog) == []
    assert not ApiRoute.objects.exists()


@pytest.mark.spec("req-tap-api-route-switch-2")
def test_the_switch_is_read_live(fixture_urls: None, client: Client, delegator: Any) -> None:
    _token(delegator)
    _on("agentfix")
    assert client.get("/api/agentfix/bearer", **BEARER).json()["kind"] == "oauth_bearer"
    _on("agentfix", False)
    assert client.get("/api/agentfix/bearer", **BEARER).status_code == 404
    _on("agentfix")
    assert client.get("/api/agentfix/bearer", **BEARER).status_code == 200


@pytest.mark.spec("req-tap-api-route-switch-6")
def test_anonymous_on_an_off_mount_is_absent(fixture_urls: None, caplog: pytest.LogCaptureFixture) -> None:
    for response in (
        Client().get("/api/agentfix/bearer"),
        Client().post("/api/signedfix/hook", b"{}", content_type="application/json"),
    ):
        assert response.status_code == 404
        assert "WWW-Authenticate" not in response
    assert _audits(caplog) == []


@pytest.mark.spec("req-tap-api-route-switch-3")
def test_the_session_path_is_ungated(
    fixture_urls: None, client: Client, human: Any, caplog: pytest.LogCaptureFixture
) -> None:
    client.force_login(human)
    assert client.get("/api/agentfix/session").json()["kind"] == "session"
    assert client.get("/api/agentfix/mixed").json()["kind"] == "session"
    _token(human)
    assert client.get("/api/agentfix/mixed", **BEARER).status_code == 404
    assert _audits(caplog) == []
    refused = client.get("/api/agentfix/session", **BEARER)
    assert refused.status_code == 401
    assert refused["WWW-Authenticate"] == 'Bearer error="invalid_token"'
    assert [a["reason"] for a in _audits(caplog)] == ["kind_not_accepted"]


@pytest.mark.spec("req-tap-api-route-switch-7")
def test_a_switched_mount_needs_a_preflight() -> None:
    with pytest.raises(ImproperlyConfigured, match="api_route_preflight"):
        resolve_mounts([fixture_api.app("nopre", fixture_api.agent)])
    assert resolve_mounts([fixture_api.app("plainok", fixture_api.plain)])[0].switched is False


@pytest.fixture
def operator(django_user_model: Any) -> Any:
    from django.contrib.auth.models import Group

    user = django_user_model.objects.create_user(username="operator", password="x")
    user.groups.add(Group.objects.get(name="tap_admin"))
    return user


@pytest.fixture
def fixture_mounts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mounts_module, "installed_mounts", lambda: list(fixture_api.MOUNTS))


@pytest.mark.spec("req-tap-api-route-switch-4")
def test_a_failing_preflight_refuses_on(fixture_urls: None, fixture_mounts: None, operator: Any) -> None:
    fixture_api.PREFLIGHT_PROBLEMS.append("allowed_origins is unset")
    with pytest.raises(CommandError, match="allowed_origins is unset"):
        call_command("api_route", "on", "agentfix", "--as", "operator")
    assert not ApiRoute.objects.filter(serving=True).exists()


@pytest.mark.spec("req-tap-api-route-switch-2")
def test_the_command_switches_and_records_who(fixture_urls: None, fixture_mounts: None, operator: Any) -> None:
    out = StringIO()
    call_command("api_route", "on", "agentfix", "--as", "operator", stdout=out)
    row = ApiRoute.objects.get(app_label="agentfix")
    assert row.serving is True
    assert row.history.latest().history_user == operator
    fixture_api.PREFLIGHT_PROBLEMS.append("would refuse on, but off never runs it")
    call_command("api_route", "off", "agentfix", "--as", "operator", stdout=out)
    assert ApiRoute.objects.get(app_label="agentfix").serving is False
    with pytest.raises(CommandError, match="session-only"):
        call_command("api_route", "on", "plainfix", "--as", "operator")
    with pytest.raises(CommandError, match="no installed app"):
        call_command("api_route", "on", "nosuch", "--as", "operator")


def test_the_command_needs_the_capability(fixture_urls: None, fixture_mounts: None, human: Any) -> None:
    with pytest.raises(CommandError, match="refused"):
        call_command("api_route", "on", "signedfix", "--as", "human")
    assert not ApiRoute.objects.exists()


def test_switched_labels_lists_only_switched_mounts(fixture_mounts: None) -> None:
    assert mounts_module.switched_labels() == ("agentfix", "signedfix")


# --- signed requests and bearer audience on a serving mount ----------------------------------------


def test_a_signed_request_reaches_a_serving_signed_mount(fixture_urls: None, actor: Any) -> None:
    _on("signedfix")
    body = b'{"m": 1}'
    response = Client().post("/api/signedfix/hook", body, content_type="application/json", **_signed(body))
    assert response.status_code == 200
    assert response.json() == {"user": actor.get_username(), "kind": "signed_request"}


@pytest.mark.spec("req-tap-api-bearer-audience-1")
def test_one_instance_audience(fixture_urls: None, delegator: Any) -> None:
    _on("agentfix")
    _token(delegator)
    assert Client().get("/api/agentfix/bearer", **BEARER).status_code == 200
    assert Client().get("/api/agentfix/mixed", **BEARER).status_code == 200


@pytest.mark.spec("req-tap-api-bearer-audience-1")
def test_another_audience_is_refused(fixture_urls: None, human: Any) -> None:
    _on("agentfix")
    _token(human, resources=[ORIGIN + "/api/agentfix/"])
    response = Client().get("/api/agentfix/bearer", **BEARER)
    assert response.status_code == 401
    assert 'error="invalid_token"' in response["WWW-Authenticate"]


@pytest.mark.spec("req-tap-api-bearer-audience-2")
def test_a_token_is_bounded_by_its_humans_capabilities(
    fixture_urls: None, human: Any, operator: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The operation's own capability check is what this proves, so the delegation gate (tap_auth's,
    # tested there) is held open: no shipped role holds ai.delegate without grid.read.
    from tap_auth import agent_tokens

    monkeypatch.setattr(agent_tokens, "holds_delegation", lambda user: True)
    _on("agentfix")
    _token(human)  # no groups: no grid.read
    assert Client().get("/api/agentfix/read", **BEARER).status_code == 403
    assert fixture_api.CALLS == []
    from allauth.idp.oidc.models import Token

    Token.objects.all().delete()
    _token(operator)  # tap_admin: grid.read
    assert Client().get("/api/agentfix/read", **BEARER).status_code == 200


@pytest.mark.spec("req-tap-api-bearer-audience-3")
def test_scopes_narrow_with_a_step_up_challenge(fixture_urls: None, delegator: Any) -> None:
    """The human holds grid.read; the token's scopes do not grant it. 403 names the capability."""
    _on("agentfix")
    _token(delegator, scopes=["plugins.read"])
    response = Client().get("/api/agentfix/read", **BEARER)
    assert response.status_code == 403
    assert response["WWW-Authenticate"] == 'Bearer error="insufficient_scope", scope="grid.read"'
    assert response.json()["reason"] == "insufficient_scope"
    assert fixture_api.CALLS == []


def test_a_plain_capability_denial_carries_no_challenge(fixture_urls: None, client: Client, human: Any) -> None:
    """A session caller without grid.read gets the 403 with no WWW-Authenticate: nothing to step up to."""
    client.force_login(human)
    response = client.get("/api/agentfix/read")
    assert response.status_code == 403
    assert "WWW-Authenticate" not in response


@pytest.mark.spec("req-tap-api-bearer-audience-2")
def test_a_token_whose_human_cannot_delegate_is_refused(
    fixture_urls: None, human: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """tap_auth's delegation gate composes with tap_api's mounts: no view runs, one audit record."""
    _on("agentfix")
    _token(human)  # no groups: no ai.delegate
    for url in ("/api/agentfix/bearer", "/api/openapi.json"):
        assert Client().get(url, **BEARER).status_code == 401
    assert fixture_api.CALLS == []
    assert [a["reason"] for a in _audits(caplog)] == ["revoked", "revoked"]


# --- compatibility ----------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-api-compat-1")
def test_a_deprecated_operation_says_so(fixture_urls: None, client: Client, human: Any) -> None:
    client.force_login(human)
    response = client.get("/api/agentfix/old")
    assert response.status_code == 200
    assert response["Deprecation"] == f"@{int(fixture_api.SINCE.timestamp())}"
    assert response["Sunset"] == "Tue, 01 Jun 2027 00:00:00 GMT"
    assert response["Link"] == '</api/agentfix/mixed>; rel="deprecation"'
    schema = fixture_api.api.get_openapi_schema()
    assert schema["paths"]["/api/agentfix/old"]["get"]["deprecated"] is True
    assert "deprecated" not in schema["paths"]["/api/agentfix/mixed"]["get"]


def test_deprecated_refuses_an_async_view() -> None:
    from tap_api.deprecation import deprecated

    async def later(request: Any) -> dict[str, str]:
        return {}

    with pytest.raises(TypeError, match="synchronous"):
        deprecated(since=fixture_api.SINCE, link="/x", sunset=None)(later)


@pytest.fixture
def fixture_labels(monkeypatch: pytest.MonkeyPatch) -> None:
    """The v1 transition dispatches only to mounted labels; here, the fixture's."""
    import tap_api.api as api_module

    monkeypatch.setattr(api_module, "mounted_labels", lambda: frozenset(m.label for m in fixture_api.MOUNTS))


@pytest.mark.spec("req-tap-api-route-switch-6")
@pytest.mark.spec("req-tap-api-v1-transition-2")
def test_the_transition_keeps_an_off_mount_absent(
    fixture_urls: None, fixture_labels: None, client: Client, human: Any, caplog: pytest.LogCaptureFixture
) -> None:
    for response in (
        Client().get("/api/v1/plugins/agentfix/bearer"),
        Client().post("/api/v1/plugins/signedfix/hook", b"{}", content_type="application/json"),
    ):
        assert response.status_code == 404
        assert "WWW-Authenticate" not in response
    assert fixture_api.CALLS == []
    assert _audits(caplog) == []
    client.force_login(human)
    assert client.get("/api/v1/plugins/agentfix/session").json()["kind"] == "session"


def test_a_cold_worker_builds_the_urlconf_before_its_first_request() -> None:
    """App load connects a one-shot hook; the first ``request_started`` (before any middleware) builds the
    URLconf, which registers every switched mount with tap_auth, and the hook then disconnects."""
    from django.apps import apps
    from django.core.signals import request_started

    def hooked() -> bool:
        return any(key[0] == "tap_api.build_urlconf_once" for key, *_ in request_started.receivers)

    apps.get_app_config("tap_api").ready()
    assert hooked()
    request_started.send(sender=None)
    assert not hooked()
    from tap_api.api import mounted_labels

    assert "tap_grid" in mounted_labels()


def test_an_off_mount_404_carries_no_deprecation(fixture_urls: None, human: Any) -> None:
    _token(human)
    response = Client().get("/api/agentfix/old", **BEARER)
    assert response.status_code == 404
    assert "Deprecation" not in response and "Link" not in response


@pytest.mark.spec("req-tap-api-compat-2")
def test_a_version_lives_inside_its_owner(fixture_urls: None, client: Client, human: Any) -> None:
    client.force_login(human)
    assert client.get("/api/agentfix/v2/thing").status_code == 200
    paths = fixture_api.api.get_openapi_schema()["paths"]
    assert not [p for p in paths if p.startswith("/api/v")]


def test_resolving_twice_changes_nothing() -> None:
    """The probe binds a router to a throwaway API; a second resolve gives the same answer."""
    first = resolve_mounts(fixture_api.APPS)
    second = resolve_mounts(fixture_api.APPS)
    assert [(m.label, m.kinds) for m in first] == [(m.label, m.kinds) for m in second]
