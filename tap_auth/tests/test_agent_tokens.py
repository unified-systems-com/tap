"""The bearer resolver, called directly (contract 1, tap#1766; AUD1-AUD2)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from tap_auth.agent_tokens import (
    SERVER_OFF_CHALLENGE,
    bearer_challenge,
    instance_audience,
    metadata_url,
    validate_access_token,
)

pytestmark = pytest.mark.django_db

ORIGIN = "http://localhost:8090"
MOUNT_RESOURCE = ORIGIN + "/api/mcp/"
DISCOVERY = f'Bearer resource_metadata="{ORIGIN}/.well-known/oauth-protected-resource/api/mcp/"'
_LEAK_CANARY = "resolver-leak-canary-abcdef0123456789"


@pytest.fixture(autouse=True)
def server_on(settings: Any) -> None:
    settings.TAP_AGENT_OAUTH = {"enabled": True}
    settings.TAP_PASSKEY_ORIGIN = ORIGIN


@pytest.fixture
def user(django_user_model: Any) -> Any:
    from django.contrib.auth.models import Group

    owner = django_user_model.objects.create_user(username="agent-owner", password="pw-one")
    owner.groups.add(Group.objects.get(name="tap_agent_reader"))  # holds ai.delegate
    return owner


def _token(user: Any, *, resources: list[str] | None = None) -> Any:
    from allauth.idp.oidc.models import Client, Token

    client = Client.objects.create(name="agent", type=Client.Type.PUBLIC)
    token = Token(
        client=client, user=user, type=Token.Type.ACCESS_TOKEN, expires_at=timezone.now() + timedelta(minutes=5)
    )
    token.set_value(_LEAK_CANARY)
    token.set_user_auth_hash()
    token.set_scopes(["grid.read", "grid.schema"])
    token.set_resources([instance_audience()] if resources is None else resources)
    token.save()
    return token


def _resolve(header: str | None = f"Bearer {_LEAK_CANARY}", *, query: bool = False) -> Any:
    return validate_access_token(
        header, resource=instance_audience(), metadata_resource=MOUNT_RESOURCE, query_has_token=query
    )


def test_instance_audience_is_origin_plus_api() -> None:
    assert instance_audience() == ORIGIN + "/api/"


def test_metadata_url_inserts_the_well_known_segment() -> None:
    assert metadata_url(MOUNT_RESOURCE) == ORIGIN + "/.well-known/oauth-protected-resource/api/mcp/"
    assert metadata_url(ORIGIN) == ORIGIN + "/.well-known/oauth-protected-resource"


def test_ok_verdict_carries_principal_client_and_sorted_scopes(user: Any) -> None:
    token = _token(user)
    verdict = _resolve()
    assert verdict.ok and verdict.user == user
    assert verdict.client_id == str(token.client.id)
    assert verdict.scopes == ("grid.read", "grid.schema")
    assert verdict.credential_handle == str(token.pk) and verdict.challenge == ""


@pytest.mark.parametrize("header", [None, "", "  ", "Basic abc"])
def test_missing_has_the_discovery_challenge_without_error(header: str | None) -> None:
    verdict = _resolve(header)
    assert verdict.reason == "missing" and verdict.challenge == DISCOVERY


def test_query_token_is_malformed_even_without_a_header() -> None:
    assert _resolve(None, query=True).reason == "malformed"


def test_unknown_principal_for_an_inactive_user(user: Any) -> None:
    _token(user)
    user.is_active = False
    user.save()
    assert _resolve().reason == "unknown_principal"


def test_a_password_change_revokes(user: Any) -> None:
    _token(user)
    user.set_password("pw-two")
    user.save()
    assert _resolve().reason == "revoked"


def test_audience_match_is_exact_element(user: Any) -> None:
    _token(user, resources=[ORIGIN + "/api"])  # no trailing slash: not the instance audience
    assert _resolve().reason == "wrong_audience"


def test_server_off_never_resolves(settings: Any, user: Any) -> None:
    _token(user)
    settings.TAP_AGENT_OAUTH = {}
    verdict = _resolve()
    assert not verdict.ok and verdict.challenge == SERVER_OFF_CHALLENGE
    assert bearer_challenge("missing", metadata_resource=MOUNT_RESOURCE) == SERVER_OFF_CHALLENGE


def test_a_token_with_no_expiry_is_refused(user: Any) -> None:
    """Grok review, PR #1785: a null expiry never means valid forever."""
    token = _token(user)
    token.expires_at = None
    token.save()
    assert _resolve().reason == "expired"


def test_a_human_without_ai_delegate_has_every_token_refused(user: Any) -> None:
    """PR #1796 review: the gate holds even for an operation that makes no capability check."""
    from django.contrib.auth.models import Group

    _token(user)
    assert _resolve().ok
    user.groups.remove(Group.objects.get(name="tap_agent_reader"))
    assert _resolve().reason == "revoked"
