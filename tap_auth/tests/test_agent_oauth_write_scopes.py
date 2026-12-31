"""Write capabilities as OAuth scopes, through the real authorize, consent and token endpoints.

Covers req-tap-auth-oauth-scopes-11, -13 and -15 and req-tap-ai-tool-may-require-3 and -6. The harness (issuer
settings, signing key, the signed-in browser) is ``test_agent_oauth_flow``'s; the clients here are registered
the way ``register_oauth_client`` registers them, so consent is asked.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
from django.contrib.auth.models import Group
from django.test import Client

from tap_ai import registry
from tap_ai.errors import ErrorCode, ToolError
from tap_auth.idp_adapter import tool_scopes
from tap_auth.tests import test_agent_oauth_flow as flow
from tap_auth.tests.test_agent_oauth_flow import REDIRECT, _pkce, _token_request
from tap_grid.caller_context import CallerContext

pytestmark = pytest.mark.django_db

# The flow module's fixtures, bound here by name so pytest finds them in this module too.
server = flow.server
signing_pem = flow.signing_pem
human = flow.human
browser = flow.browser

READ, WRITE, IMPORT, DELETE = "grid.read", "grid.write", "grid.import_grift", "grid.delete"
SUBMIT = "grid.grift.submit"


def _client(*scopes: str) -> Any:
    """A pre-registered public client holding exactly ``scopes``, as ``register_oauth_client`` makes one."""
    from allauth.idp.oidc.models import Client as OAuthClient

    client = OAuthClient(name="writer " + " ".join(scopes), type=OAuthClient.Type.PUBLIC, skip_consent=False)
    client.set_redirect_uris([REDIRECT])
    client.set_scopes(list(scopes))
    client.set_default_scopes(list(scopes))
    client.set_grant_types(["authorization_code", "refresh_token"])
    client.set_response_types(["code"])
    client.save()
    return client


def _authorize(browser: Client, client: Any, challenge: str, scope: str | None) -> Any:
    params = [
        ("response_type", "code"),
        ("client_id", client.id),
        ("redirect_uri", REDIRECT),
        ("state", "s1"),
        ("code_challenge", challenge),
        ("code_challenge_method", "S256"),
    ]
    if scope is not None:
        params.append(("scope", scope))
    return browser.get("/identity/o/authorize?" + urlencode(params))


def _offered(consent_page: Any) -> list[str]:
    assert consent_page.status_code == 200, consent_page.content[:400]
    return sorted(value for value, _label in consent_page.context["form"].fields["scopes"].choices)


def _grant(browser: Client, client: Any, verifier: str, consent_page: Any, scopes: list[str]) -> dict[str, Any]:
    """Consent to ``scopes`` on the page shown and exchange the code."""
    signed = consent_page.context["form"].initial["request"]
    answer = browser.post("/identity/o/authorize", {"request": signed, "action": "grant", "scopes": scopes})
    assert answer.status_code == 302, answer.content[:400]
    code = parse_qs(urlparse(answer["Location"]).query)["code"][0]
    response = _token_request(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "client_id": client.id,
            "code_verifier": verifier,
        }
    )
    assert response.status_code == 200, response.content
    tokens: dict[str, Any] = response.json()
    return tokens


def _scopes_of(access_token: str) -> list[str]:
    from allauth.idp.oidc.models import Token

    return sorted(Token.objects.by_value(access_token).get().get_scopes())


def _as_bearer(user: Any, scopes: list[str]) -> CallerContext:
    """The context the credential middleware builds for a token: the human, capped by the token's scopes."""
    return CallerContext(user=user, scope_ceiling=frozenset(scopes))


def _document() -> dict[str, Any]:
    from tap_grid.tests.test_grift_agent_tools import _adds, _minimal_doc

    return {"document": _minimal_doc([_adds()]), "dangling_edge_mode": "strict"}


OIDC_STANDARD_SCOPES = {"openid", "profile", "email"}


@pytest.mark.spec("req-tap-auth-oauth-scopes-11")
def test_the_vocabulary_is_every_registered_tools_declared_set(server: dict[str, bool]) -> None:
    declared = {capability for tool in registry.all_tools() for capability in tool.capabilities}
    assert set(tool_scopes()) == declared
    assert {IMPORT, WRITE, DELETE, "grid.purge"} <= declared, "the write tool's capabilities are scopes"
    for path in ("/.well-known/oauth-authorization-server", "/.well-known/openid-configuration"):
        document = Client().get(path)
        assert document.status_code == 200, path
        advertised = set(document.json()["scopes_supported"])
        assert advertised >= declared, path
        # Nothing beyond the vocabulary but the standard OIDC scopes: a capability no tool declares is not there.
        assert advertised - declared <= OIDC_STANDARD_SCOPES, (path, sorted(advertised - declared))
    resource = Client().get("/.well-known/oauth-protected-resource" + flow.MOUNT)
    assert resource.status_code == 200
    assert set(resource.json()["scopes_supported"]) == declared, "the protected-resource document names exactly them"
    assert "grid.admin" not in declared, "a capability no registered tool declares is not a scope"


@pytest.mark.spec("req-tap-auth-oauth-scopes-13")
def test_a_scopeless_request_is_offered_exactly_the_registered_scopes(browser: Client) -> None:
    client = _client(READ, IMPORT, WRITE)
    verifier, challenge = _pkce()
    page = _authorize(browser, client, challenge, scope=None)
    assert _offered(page) == sorted([READ, IMPORT, WRITE])
    tokens = _grant(browser, client, verifier, page, [READ, IMPORT, WRITE])
    assert _scopes_of(tokens["access_token"]) == sorted([READ, IMPORT, WRITE])


@pytest.mark.spec("req-tap-auth-oauth-scopes-15")
def test_a_declined_write_scope_is_not_issued(browser: Client, human: Any) -> None:
    human.groups.add(Group.objects.get(name="tap_admin"))  # holds every capability the tool needs
    client = _client(READ, IMPORT)
    verifier, challenge = _pkce()
    page = _authorize(browser, client, challenge, scope=None)
    assert _offered(page) == sorted([READ, IMPORT])
    tokens = _grant(browser, client, verifier, page, [READ])  # grid.import_grift declined
    assert _scopes_of(tokens["access_token"]) == [READ]

    refreshed = _token_request(
        {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client.id}
    )
    assert refreshed.status_code == 200, refreshed.content
    assert _scopes_of(refreshed.json()["access_token"]) == [READ]

    with pytest.raises(ToolError) as refused:
        registry.call(SUBMIT, _document(), caller=_as_bearer(human, [READ]), adapter="mcp", listed=[SUBMIT])
    assert refused.value.code is ErrorCode.INSUFFICIENT_SCOPE
    assert IMPORT in refused.value.details["scopes"]


@pytest.mark.spec("req-tap-ai-tool-may-require-6")
def test_no_step_up_past_the_clients_registration(browser: Client, human: Any) -> None:
    from tap_grid.tests.test_grift_agent_tools import _deletes, _minimal_doc, _node_entity_id

    human.groups.add(Group.objects.get(name="tap_admin"))
    client = _client(READ, IMPORT, WRITE)  # registered without grid.delete
    removal = {"document": _minimal_doc([_deletes(_node_entity_id())]), "dangling_edge_mode": "strict"}

    def token_scopes() -> list[str]:
        verifier, challenge = _pkce()
        page = _authorize(browser, client, challenge, scope=None)
        return _scopes_of(_grant(browser, client, verifier, page, [READ, IMPORT, WRITE])["access_token"])

    for _attempt in ("first token", "fresh token"):
        scopes = token_scopes()
        assert DELETE not in scopes
        with pytest.raises(ToolError) as refused:
            registry.call(SUBMIT, removal, caller=_as_bearer(human, scopes), adapter="mcp", listed=[SUBMIT])
        assert refused.value.code is ErrorCode.INSUFFICIENT_SCOPE
        assert refused.value.details["scopes"] == [DELETE]
        # The step-up the refusal invites: this client asking for the scope it was not registered with.
        _verifier, challenge = _pkce()
        asked = _authorize(browser, client, challenge, scope=" ".join([READ, IMPORT, WRITE, DELETE]))
        granted_code = asked.status_code == 302 and "code=" in asked["Location"]
        assert not granted_code and asked.status_code != 200, (asked.status_code, asked.content[:300])


def _call_submit(access_token: str, arguments: dict[str, Any]) -> Any:
    """``grid.grift.submit`` over the test route, authenticated by the token itself."""
    return Client().post(
        flow.MOUNT + "tool/" + SUBMIT,
        data=json.dumps(arguments),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {access_token}",
    )


@pytest.mark.spec("req-tap-ai-tool-may-require-3")
def test_a_refused_may_require_scope_is_granted_by_re_consent_and_the_same_call_runs(
    browser: Client, human: Any
) -> None:
    """Refusal, re-authorization, consent, retry, as one sequence with real tokens (tap#2241).

    Every step uses what the server issued: the token's scopes reach the registry through the credential
    middleware, and no caller context is built by hand.
    """
    from tap_grid.models import Batch, Entity
    from tap_grid.tests.test_grift_agent_tools import _adds, _batch_entity_id, _deletes, _minimal_doc, _node_entity_id

    human.groups.add(Group.objects.get(name="tap_admin"))  # holds every capability the tool may need
    client = _client(READ, IMPORT, WRITE, DELETE)  # the administrator registered it for grid.delete too
    node_id, removal_batch = _node_entity_id(), _batch_entity_id()
    removal = {"document": _minimal_doc([_deletes(node_id, removal_batch)]), "dangling_edge_mode": "strict"}

    def live() -> bool:
        return Entity.objects.filter(pk=node_id, deleted_at__isnull=True).exists()

    # First authorization: the person consents to everything offered except grid.delete.
    verifier, challenge = _pkce()
    page = _authorize(browser, client, challenge, scope=None)
    assert _offered(page) == sorted([READ, IMPORT, WRITE, DELETE])
    first = _grant(browser, client, verifier, page, [READ, IMPORT, WRITE])["access_token"]
    assert _scopes_of(first) == sorted([READ, IMPORT, WRITE])

    # That token writes: an input that needs no may_require capability runs.
    added = _call_submit(first, {"document": _minimal_doc([_adds(node_id=node_id)]), "dangling_edge_mode": "strict"})
    assert added.status_code == 200, added.content
    assert live()

    # An input that needs grid.delete is refused as a scope, naming it, and writes nothing.
    refused = _call_submit(first, removal)
    assert refused.status_code == 403, refused.content
    assert refused["WWW-Authenticate"] == 'Bearer error="insufficient_scope", scope="grid.delete"'
    error = refused.json()["error"]
    assert error["code"] == "insufficient_scope"
    assert error["scopes"] == [DELETE]
    assert live(), "the refused call retired nothing"
    assert not Batch.objects.filter(entity_id=removal_batch).exists()

    # The step-up the refusal offers: the same client asks again and the person consents to grid.delete.
    verifier, challenge = _pkce()
    page = _authorize(browser, client, challenge, scope=" ".join([READ, IMPORT, WRITE, DELETE]))
    second = _grant(browser, client, verifier, page, [READ, IMPORT, WRITE, DELETE])["access_token"]
    assert _scopes_of(second) == sorted([READ, IMPORT, WRITE, DELETE])

    # The same call now runs, as the person.
    retried = _call_submit(second, removal)
    assert retried.status_code == 200, retried.content
    assert not live()
    assert Batch.objects.get(entity_id=removal_batch).actor == human

    # The earlier token is no wider for it.
    assert _scopes_of(first) == sorted([READ, IMPORT, WRITE])
