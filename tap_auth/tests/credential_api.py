"""A test URLConf: one Ninja API with operations on each credential kind, mounted like tap_api will.

It stands in for tap_api's half of contract #2 (M1, M6) so tap_auth's half can be tested alone: routers
at ``/api/<label>/``, a ``CredentialRefused`` handler that sets ``WWW-Authenticate`` and no detail.
"""

from __future__ import annotations

import json
from typing import Any

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import path
from ninja import NinjaAPI, Router

from tap_auth.errors import AuthzError, ScopeDenied
from tap_auth.middleware import insufficient_scope_challenge
from tap_auth.ninja_auth import SESSION, Accepts, CredentialRefused

api = NinjaAPI(urls_namespace="tap_auth_credential_test", docs_url=None, openapi_url=None)


@api.exception_handler(CredentialRefused)
def _refused(request: HttpRequest, exc: CredentialRefused) -> HttpResponse:
    response = HttpResponse(b"", status=exc.status, content_type="text/plain")
    response["WWW-Authenticate"] = exc.challenge
    return response


@api.exception_handler(AuthzError)
def _denied(request: HttpRequest, exc: AuthzError) -> HttpResponse:
    # tap_api's half: an insufficient scope names the capability in its challenge (Q7a).
    response = HttpResponse(b"", status=403, content_type="text/plain")
    if isinstance(exc, ScopeDenied):
        response["WWW-Authenticate"] = insufficient_scope_challenge(exc.capability)
    return response


def _who(request: HttpRequest) -> dict[str, Any]:
    credential = getattr(request, "tap_credential", None)
    return {"user": request.user.get_username(), "kind": credential.kind if credential else "session"}


def _run_tool(request: HttpRequest, name: str) -> HttpResponse:
    """Run one registered tool as the request's bound caller, as an adapter does.

    Core has no agent route of its own (the MCP plugin's is not core code), so this stands in for one: the
    caller is the context the credential middleware bound, with the token's scopes as its ceiling, never a
    context a test built by hand. A missing scope is answered as the MCP plugin answers it: ``403`` with the
    challenge naming the scopes (req-tap-auth-oauth-scopes-5).
    """
    from tap_ai import registry
    from tap_ai.errors import ErrorCode, ToolError
    from tap_grid.caller_context import require_caller_context

    try:
        output = registry.call(
            name, json.loads(request.body or b"{}"), caller=require_caller_context(), adapter="mcp", listed=[name]
        )
    except ToolError as exc:
        refused = JsonResponse(exc.as_dict(), status=403 if exc.code is ErrorCode.INSUFFICIENT_SCOPE else 400)
        if exc.code is ErrorCode.INSUFFICIENT_SCOPE:
            refused["WWW-Authenticate"] = insufficient_scope_challenge(" ".join(exc.details["scopes"]))
        return refused
    return JsonResponse(output)


agent = Router()  # /api/agentapp/: bearer only, plus one session-only and one mixed operation


@agent.get("/bearer", auth=Accepts("oauth_bearer"))
def agent_bearer(request: HttpRequest) -> dict[str, Any]:
    return _who(request)


@agent.post("/bearer", auth=Accepts("oauth_bearer"))
def agent_bearer_post(request: HttpRequest) -> dict[str, Any]:
    return _who(request)


@agent.get("/session", auth=SESSION)
def agent_session(request: HttpRequest) -> dict[str, Any]:
    return _who(request)


@agent.post("/session", auth=SESSION)
def agent_session_post(request: HttpRequest) -> dict[str, Any]:
    return _who(request)


@agent.get("/mixed", auth=Accepts("session", "oauth_bearer"))
def agent_mixed(request: HttpRequest) -> dict[str, Any]:
    return _who(request)


@agent.get("/needs/{capability}", auth=Accepts("session", "oauth_bearer"))
def agent_needs(request: HttpRequest, capability: str) -> dict[str, Any]:
    from tap_auth.policy import authorize
    from tap_grid.caller_context import require_caller_context

    authorize(require_caller_context(), capability, operation="test.needs")
    return _who(request)


@agent.post("/tool/{name}", auth=Accepts("oauth_bearer"))
def agent_tool(request: HttpRequest, name: str) -> HttpResponse:
    return _run_tool(request, name)


@agent.post("/batch", auth=Accepts("session", "oauth_bearer"))
def agent_batch(request: HttpRequest, join: str = "") -> dict[str, Any]:
    from tap_grid.batch import create_batch
    from tap_grid.batch_provenance import refuse_foreign_join

    if join:
        refuse_foreign_join(join)
    batch = create_batch(source="test", name="credential test", description="credential provenance test")
    return {"metadata": batch.metadata}


signed = Router()  # /api/signedapp/: signed requests only


@signed.post("/hook", auth=Accepts("signed_request"))
def signed_hook(request: HttpRequest) -> dict[str, Any]:
    return _who(request)


plain = Router()  # /api/plainapp/: session only, never registered


@plain.get("/thing", auth=SESSION)
def plain_thing(request: HttpRequest) -> dict[str, Any]:
    return _who(request)


jwt = Router()  # /api/jwtapp/: OAuth bearer and idp_jwt on the same operations, as mcp-tap's mount


@jwt.post("/call", auth=Accepts("oauth_bearer", "idp_jwt"))
def jwt_call(request: HttpRequest) -> dict[str, Any]:
    credential = request.tap_credential  # type: ignore[attr-defined]  # set by CredentialMiddleware
    return {**_who(request), "client_id": credential.client_id, "scopes": list(credential.scopes)}


@jwt.post("/tool/{name}", auth=Accepts("oauth_bearer", "idp_jwt"))
def jwt_tool(request: HttpRequest, name: str) -> HttpResponse:
    return _run_tool(request, name)


@jwt.get("/needs/{capability}", auth=Accepts("oauth_bearer", "idp_jwt"))
def jwt_needs(request: HttpRequest, capability: str) -> dict[str, Any]:
    from tap_auth.policy import authorize
    from tap_grid.caller_context import require_caller_context

    authorize(require_caller_context(), capability, operation="test.needs")
    return _who(request)


api.add_router("/agentapp/", agent)
api.add_router("/jwtapp/", jwt)
api.add_router("/signedapp/", signed)
api.add_router("/plainapp/", plain)

urlpatterns = [path("api/", api.urls)]
