"""A bearer token's scopes cap its human's capabilities (req-tap-auth-oauth-scopes; George Q7a, Q7b).

The ceiling rides on ``CallerContext.scope_ceiling``, set by ``CallerContextMiddleware`` for OAuth bearer
requests only and checked in ``tap_auth.policy``, the one place every capability check runs.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.utils import timezone

from tap_auth import policy, route_credentials
from tap_auth.errors import CapabilityDenied, ScopeDenied
from tap_grid.caller_context import CallerContext

pytestmark = pytest.mark.django_db

ORIGIN = "http://localhost:8090"
MOUNT = "/api/agentapp/"
_LEAK_CANARY = "scope-ceiling-leak-canary-0123456789"


@pytest.fixture
def admin(django_user_model: Any) -> Any:
    user = django_user_model.objects.create_user(username="ceiling-admin", password="x")
    user.groups.add(Group.objects.get(name="tap_admin"))
    return user


def test_no_ceiling_changes_nothing(admin: Any) -> None:
    assert policy.can(CallerContext(user=admin), "grid.read")


def test_a_ceiling_allows_what_it_names(admin: Any) -> None:
    policy.authorize(CallerContext(user=admin, scope_ceiling=frozenset({"grid.read"})), "grid.read")


def test_a_ceiling_denies_what_it_omits_with_a_typed_error(admin: Any) -> None:
    with pytest.raises(ScopeDenied) as raised:
        policy.authorize(CallerContext(user=admin, scope_ceiling=frozenset({"grid.read"})), "grid.write")
    assert raised.value.reason == "insufficient_scope" and raised.value.capability == "grid.write"


def test_the_humans_own_grant_is_checked_first(django_user_model: Any) -> None:
    nobody = django_user_model.objects.create_user(username="no-grants", password="x")
    with pytest.raises(CapabilityDenied):
        policy.authorize(CallerContext(user=nobody, scope_ceiling=frozenset({"grid.read"})), "grid.read")


@pytest.fixture
def wired(settings: Any) -> Iterator[None]:
    settings.ROOT_URLCONF = "tap_auth.tests.credential_api"
    settings.TAP_AGENT_OAUTH = {"enabled": True}
    settings.TAP_PASSKEY_ORIGIN = ORIGIN
    saved = route_credentials._reset_for_tests()
    route_credentials.register_mount_credentials(
        MOUNT, kinds=["session", "oauth_bearer"], is_serving=lambda: True, signed_request=None
    )
    try:
        yield
    finally:
        route_credentials._restore_for_tests(saved)


def _token(user: Any, scopes: list[str]) -> None:
    from allauth.idp.oidc.models import Client as OAuthClient
    from allauth.idp.oidc.models import Token

    client = OAuthClient.objects.create(name="ceiling agent", type=OAuthClient.Type.PUBLIC)
    token = Token(
        client=client, user=user, type=Token.Type.ACCESS_TOKEN, expires_at=timezone.now() + timedelta(minutes=5)
    )
    token.set_value(_LEAK_CANARY)
    token.set_user_auth_hash()
    token.set_scopes(scopes)
    token.set_resources([ORIGIN + "/api/"])
    token.save()


def test_a_token_reaches_only_its_scopes_end_to_end(wired: None, admin: Any) -> None:
    """tap-api's req-tap-api-bearer-audience-3: the human may, the token may not, so 403 insufficient_scope."""
    _token(admin, ["grid.read"])
    header: dict[str, Any] = {"HTTP_AUTHORIZATION": f"Bearer {_LEAK_CANARY}"}
    assert Client().get(MOUNT + "needs/grid.read", **header).status_code == 200
    denied = Client().get(MOUNT + "needs/grid.write", **header)
    assert denied.status_code == 403
    assert denied["WWW-Authenticate"] == 'Bearer error="insufficient_scope", scope="grid.write"'


def test_a_session_has_no_ceiling(wired: None, admin: Any) -> None:
    client = Client()
    client.force_login(admin)
    assert client.get(MOUNT + "needs/grid.write").status_code == 200


def _copies_a_callers_user(call: ast.Call) -> bool:
    for keyword in call.keywords:
        if keyword.arg == "user":
            return any(isinstance(n, ast.Attribute) and n.attr == "user" for n in ast.walk(keyword.value))
    return False


def test_every_context_built_from_a_callers_user_carries_its_ceiling() -> None:
    """A CallerContext rebuilt from another context's user must pass scope_ceiling on, or it widens a token."""
    import os

    root = Path(__file__).resolve().parents[2]
    offenders = []
    skipped = {"specs", "tests", "migrations", "__pycache__", "node_modules", "static", "templates"}
    for top in sorted(p for p in root.iterdir() if p.is_dir() and p.name.startswith("tap")):
        # Pruned before listing: specs/ is never read, so a specs-only change cannot affect this test.
        for dirpath, dirnames, filenames in os.walk(top):
            dirnames[:] = sorted(d for d in dirnames if d not in skipped)
            for filename in sorted(f for f in filenames if f.endswith(".py")):
                path = Path(dirpath) / filename
                tree = ast.parse(path.read_text(), filename=str(path))
                for node in ast.walk(tree):
                    if (
                        isinstance(node, ast.Call)
                        and getattr(node.func, "id", getattr(node.func, "attr", None)) == "CallerContext"
                        and _copies_a_callers_user(node)
                        and not any(k.arg == "scope_ceiling" for k in node.keywords)
                    ):
                        offenders.append(f"{path.relative_to(root)}:{node.lineno}")
    assert offenders == []


def test_an_empty_ceiling_grants_nothing(admin: Any) -> None:
    """SC2: frozenset() is a token that grants nothing; None is no ceiling. Never tested by truthiness."""
    with pytest.raises(ScopeDenied):
        policy.authorize(CallerContext(user=admin, scope_ceiling=frozenset()), "grid.read")
    assert policy.can(CallerContext(user=admin, scope_ceiling=None), "grid.read")


@pytest.fixture
def viewer(django_user_model: Any) -> Any:
    user = django_user_model.objects.create_user(username="ceiling-viewer", password="x")
    user.groups.add(Group.objects.get(name="tap_viewer"))
    return user


@pytest.fixture
def agent_reader(django_user_model: Any) -> Any:
    user = django_user_model.objects.create_user(username="ceiling-agent-reader", password="x")
    user.groups.add(Group.objects.get(name="tap_agent_reader"))
    return user


def test_a_bearer_caller_must_hold_ai_delegate(viewer: Any, agent_reader: Any) -> None:
    """SC5: a token caller without ai.delegate is refused, naming it, even for a capability it holds and was granted."""
    with pytest.raises(CapabilityDenied, match="ai.delegate"):
        policy.authorize(CallerContext(user=viewer, scope_ceiling=frozenset({"grid.read"})), "grid.read")
    assert policy.can(CallerContext(user=viewer), "grid.read")  # the session is unchanged
    policy.authorize(CallerContext(user=agent_reader, scope_ceiling=frozenset({"grid.read"})), "grid.read")


def test_ai_delegate_itself_is_never_cut_by_the_ceiling(agent_reader: Any) -> None:
    """The registry checks ai.delegate under the ceiling; a token never carries it as a scope."""
    policy.authorize(CallerContext(user=agent_reader, scope_ceiling=frozenset({"grid.read"})), "ai.delegate")


def test_the_agent_reader_role_is_exactly_as_specified() -> None:
    """req-tap-auth-oauth-agent-role-1 and -2."""
    from tap_auth.roles import role_capabilities

    assert set(role_capabilities("tap_agent_reader")) == {"grid.read", "grid.discover", "plugins.read", "ai.delegate"}
    assert set(role_capabilities("tap_viewer")) == {"grid.read", "grid.read_history", "files.read"}


@pytest.fixture
def bearer_context(admin: Any) -> Iterator[CallerContext]:
    """An active bearer request's context: the admin, capped at grid.read."""
    from tap_grid.caller_context import get_caller_context, set_caller_context

    ctx = CallerContext(user=admin, scope_ceiling=frozenset({"grid.read"}))
    prior = get_caller_context()
    set_caller_context(ctx)
    try:
        yield ctx
    finally:
        set_caller_context(prior)


def test_a_context_rebuilt_for_the_same_user_inherits_the_ceiling(
    bearer_context: CallerContext, admin: Any, django_user_model: Any
) -> None:
    """action-packed's review of #1796: a context rebuilt from a user in a variable must not drop the ceiling."""
    assert CallerContext(user=admin).scope_ceiling == frozenset({"grid.read"})
    # The shape tap_grid.services.write_batch rebuilds: CallerContext(user=user, batch_id=...).
    assert CallerContext(user=admin, batch_id="b").scope_ceiling == frozenset({"grid.read"})
    other = django_user_model.objects.create_user(username="ceiling-other", password="x")
    assert CallerContext(user=other).scope_ceiling is None  # a different actor starts unscoped
    assert CallerContext(user=admin, scope_ceiling=None).scope_ceiling is None  # explicit wins


def test_the_grift_import_gate_applies_the_ceiling(bearer_context: CallerContext) -> None:
    """tap_grid/grift/importer grift_import rebuilds CallerContext(user=actor): grid.import_grift is cut."""
    from tap_grid.grift.importer import grift_import

    with pytest.raises(ScopeDenied):
        grift_import({"grift": "v0"})
