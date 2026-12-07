"""A test URLconf: fixture apps mounted by tap_api's own code (``new_api``, ``resolve_mounts``, ``mount_routers``).

The apps are stand-ins for real ``AppConfig``s, so switched mounts can be exercised before any real app
declares one. Registration with ``tap_auth`` is done per test (:func:`register`), because each test resets
the registry.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from django.http import HttpRequest
from django.urls import path
from ninja import Router

from tap_api.api import mount_routers, new_api, register_mounts
from tap_api.deprecation import deprecated
from tap_api.mounts import resolve_mounts
from tap_api.transition import install as install_transition
from tap_auth.ninja_auth import SESSION, Accepts
from tap_auth.signed_request import SignedRequestScheme

SIGNED_HEADER = "X-Fixture-Signature"
SIGNED_CHALLENGE = 'HMAC-SHA256 realm="signedfix", header="X-Fixture-Signature"'
SCHEME = SignedRequestScheme(
    header=SIGNED_HEADER,
    prefix="sha256=",
    challenge=SIGNED_CHALLENGE,
    key_secret="signedfix:hmac_key",
    key_kind="signedfix_hmac_key",
    key_field="hmac_key",
    max_body_bytes=256,
    actor="tap_cares.receiver",
)
SINCE = datetime(2026, 12, 1, tzinfo=UTC)
SUNSET = datetime(2027, 6, 1, tzinfo=UTC)

#: What each view saw; tests read it to prove a view did or did not run.
CALLS: list[str] = []


def _who(request: HttpRequest, name: str) -> dict[str, Any]:
    CALLS.append(name)
    credential = getattr(request, "tap_credential", None)
    return {"user": request.user.get_username(), "kind": credential.kind if credential else "session"}


agent = Router()  # /api/agentfix/: bearer, session-only, mixed and a deprecated op


@agent.get("/bearer", auth=Accepts("oauth_bearer"))
def agent_bearer(request: HttpRequest) -> dict[str, Any]:
    return _who(request, "agent_bearer")


@agent.get("/session")
def agent_session(request: HttpRequest) -> dict[str, Any]:
    return _who(request, "agent_session")


@agent.post("/session")
def agent_session_post(request: HttpRequest) -> dict[str, Any]:
    return _who(request, "agent_session_post")


@agent.get("/mixed", auth=Accepts("session", "oauth_bearer"))
def agent_mixed(request: HttpRequest) -> dict[str, Any]:
    return _who(request, "agent_mixed")


@agent.get("/old", auth=Accepts("session", "oauth_bearer"))
@deprecated(since=SINCE, link="/api/agentfix/mixed", sunset=SUNSET)
def agent_old(request: HttpRequest) -> dict[str, Any]:
    return _who(request, "agent_old")


@agent.get("/read", auth=Accepts("session", "oauth_bearer"))
def agent_read(request: HttpRequest) -> dict[str, Any]:
    """Gated on grid.read the way tap_grid's reads are: a token runs as its human, bounded by that human."""
    from tap_auth import policy
    from tap_auth.capabilities import READ_CAPABILITY
    from tap_grid.caller_context import require_caller_context

    policy.authorize(require_caller_context(), READ_CAPABILITY, operation="agent_read")
    return _who(request, "agent_read")


v2 = Router()


@v2.get("/thing")
def v2_thing(request: HttpRequest) -> dict[str, Any]:
    return _who(request, "v2_thing")


agent.add_router("/v2/", v2)

signed = Router()  # /api/signedfix/: signature only


@signed.post("/hook", auth=Accepts("signed_request"))
def signed_hook(request: HttpRequest) -> dict[str, Any]:
    return _who(request, "signed_hook")


plain = Router()  # /api/plainfix/: session only, never registered


@plain.get("/thing", auth=SESSION)
def plain_thing(request: HttpRequest) -> dict[str, Any]:
    return _who(request, "plain_thing")


def app(label: str, router: Any, *, preflight: Any = None, scheme: Any = None, name: str = "") -> Any:
    """A stand-in ``AppConfig``: only the attributes tap_api reads."""
    fields: dict[str, Any] = {
        "label": label,
        "name": name or f"fixtures.{label}",
        "verbose_name": label.title(),
        "get_api_router": lambda: router,
    }
    if preflight is not None:
        fields["api_route_preflight"] = preflight
    if scheme is not None:
        fields["api_signed_request_scheme"] = lambda: scheme
    return SimpleNamespace(**fields)


#: The preflight problems the agent fixture reports; tests set it.
PREFLIGHT_PROBLEMS: list[str] = []

APPS = [
    app("agentfix", agent, preflight=lambda: list(PREFLIGHT_PROBLEMS)),
    app("signedfix", signed, preflight=lambda: [], scheme=SCHEME),
    app("plainfix", plain),
]
MOUNTS = resolve_mounts(APPS)

api = new_api("tap-api-fixture")
install_transition(api)
mount_routers(api, MOUNTS)


def register() -> None:
    """Register the fixture's switched mounts with tap_auth (after a test has reset the registry)."""
    register_mounts(MOUNTS)


urlpatterns = [path("api/", api.urls)]
