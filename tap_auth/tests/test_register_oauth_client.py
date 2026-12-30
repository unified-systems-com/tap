"""`manage.py register_oauth_client`: the one way to approve an agent client (spec-tap-auth-agent-oauth-v0)."""

from __future__ import annotations

from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

pytestmark = pytest.mark.django_db

LOOPBACK = "http://127.0.0.1:33418/callback"


@pytest.fixture(autouse=True)
def server_on(settings: Any) -> None:
    settings.TAP_AGENT_OAUTH = {"enabled": True}


def _register(*extra: str) -> str:
    out = StringIO()
    call_command("register_oauth_client", *extra, stdout=out)
    return out.getvalue()


def test_registers_a_public_pkce_client_that_never_skips_consent() -> None:
    from allauth.idp.oidc.models import Client

    output = _register("--name", "Claude Code (test)", "--redirect-uri", LOOPBACK, "--scope", "grid.read")
    client = Client.objects.get(name="Claude Code (test)")
    assert client.id in output
    assert client.type == Client.Type.PUBLIC and not client.skip_consent
    assert client.get_redirect_uris() == [LOOPBACK]
    assert client.get_scopes() == ["grid.read"] and client.get_default_scopes() == ["grid.read"]
    assert set(client.get_grant_types()) == {"authorization_code", "refresh_token"}
    assert client.get_response_types() == ["code"]


@pytest.mark.parametrize(
    "uri",
    ["http://example.com/cb", "ftp://127.0.0.1/cb", "https://example.com/cb#frag", "/relative"],
)
def test_refuses_a_redirect_uri_that_is_neither_https_nor_loopback(uri: str) -> None:
    with pytest.raises(CommandError, match="redirect URI"):
        _register("--name", "x", "--redirect-uri", uri, "--scope", "grid.read")


def test_accepts_https_and_every_loopback_host() -> None:
    _register(
        "--name",
        "y",
        "--redirect-uri",
        "https://agent.example/cb",
        "--redirect-uri",
        "http://localhost:9/cb",
        "--redirect-uri",
        "http://[::1]:9/cb",
        "--scope",
        "grid.read",
    )


def test_refuses_a_scope_no_tool_declares() -> None:
    with pytest.raises(CommandError, match="unknown scopes"):
        _register("--name", "z", "--redirect-uri", LOOPBACK, "--scope", "grid.admin")


@pytest.mark.spec("req-tap-auth-oauth-scopes-11")
def test_accepts_a_write_tools_capabilities_as_scopes() -> None:
    """The submit tool's admitting capability and one only some documents need are both in the vocabulary."""
    from allauth.idp.oidc.models import Client

    _register("--name", "writer", "--redirect-uri", LOOPBACK, "--scope", "grid.import_grift", "--scope", "grid.delete")
    client = Client.objects.get(name="writer")
    assert set(client.get_scopes()) == {"grid.import_grift", "grid.delete"}
    # A scopeless request is offered exactly what the client was registered with (req-tap-auth-oauth-scopes-13).
    assert set(client.get_default_scopes()) == {"grid.import_grift", "grid.delete"}


def test_refuses_a_duplicate_name() -> None:
    _register("--name", "dup", "--redirect-uri", LOOPBACK, "--scope", "grid.read")
    with pytest.raises(CommandError, match="already registered"):
        _register("--name", "dup", "--redirect-uri", LOOPBACK, "--scope", "grid.read")


def test_refuses_while_the_server_is_off(settings: Any) -> None:
    settings.TAP_AGENT_OAUTH = {}
    with pytest.raises(CommandError, match="not enabled"):
        _register("--name", "off", "--redirect-uri", LOOPBACK, "--scope", "grid.read")


@pytest.mark.parametrize("missing", ["--name", "--redirect-uri", "--scope"])
def test_every_choice_is_required(missing: str) -> None:
    args = {"--name": "r", "--redirect-uri": LOOPBACK, "--scope": "grid.read"}
    del args[missing]
    flat = [item for pair in args.items() for item in pair]
    with pytest.raises(CommandError):
        _register(*flat)
