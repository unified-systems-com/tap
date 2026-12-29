"""`manage.py register_oauth_client` — approve one agent client for the authorization server.

The OAuth client registry is how an operator decides which coding agents may reach a bearer mount
(spec-tap-auth-agent-oauth-v0, Client Registration; owner ruling 2026-12-06, "origins ok": approving
another agent means registering another client, never an allowed-origins list). Phase 1 clients are
pre-registered here; dynamic registration stays off and CIMD is step 3 (Q5b).

Every choice is stated on the command line, none defaulted: the client's name, at least one redirect URI,
and at least one scope. A registered client is a public client using the authorization code with S256
PKCE and refresh; it gets no secret and never skips consent.

- A redirect URI is ``https://...``, or ``http://`` on a loopback host (127.0.0.1, ::1 or localhost),
  which is how a desktop agent receives its code (RFC 8252 §7.3).
- A scope is a capability a registered ``tap_ai`` tool declares, read or write
  (``tap_auth.idp_adapter.tool_scopes``). Registering a client with a write tool's capability is the
  administrator's explicit decision: a client that names no scope is offered every scope it was registered
  with, a write capability among them, and the user may decline any at consent
  (req-tap-auth-oauth-scopes-13, -15).
- The server must be enabled: a client for a server that is off is refused, not stored for later.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from django.core.management.base import BaseCommand, CommandError

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def _check_redirect_uri(uri: str) -> None:
    parsed = urlparse(uri)
    if parsed.fragment or not parsed.netloc:
        raise CommandError(f"redirect URI {uri!r} must be absolute, with no fragment")
    if parsed.scheme == "https":
        return
    if parsed.scheme == "http" and parsed.hostname in _LOOPBACK_HOSTS:
        return
    raise CommandError(f"redirect URI {uri!r} must be https, or http on a loopback host (RFC 8252 §7.3)")


class Command(BaseCommand):
    help = "Register one pre-approved OAuth client (a coding agent) with TAP's agent authorization server."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--name", required=True, help="Who this client is, e.g. 'Claude Code (alice)'.")
        parser.add_argument(
            "--redirect-uri",
            action="append",
            required=True,
            dest="redirect_uris",
            help="A redirect URI the client receives its code on; repeat for several.",
        )
        parser.add_argument(
            "--scope",
            action="append",
            required=True,
            dest="scopes",
            help="A capability scope the client may request; repeat for several.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        from tap_auth.agent_tokens import server_enabled

        if not server_enabled():
            raise CommandError("the agent authorization server is not enabled in this install's boot profile")

        from allauth.idp.oidc.models import Client

        from tap_auth.idp_adapter import tool_scopes

        name = str(options["name"]).strip()
        if not name:
            raise CommandError("--name must not be blank")
        if Client.objects.filter(name=name).exists():
            raise CommandError(f"a client named {name!r} is already registered")
        redirect_uris: list[str] = list(dict.fromkeys(options["redirect_uris"]))
        for uri in redirect_uris:
            _check_redirect_uri(uri)
        scopes: list[str] = list(dict.fromkeys(options["scopes"]))
        unknown = sorted(set(scopes) - set(tool_scopes()))
        if unknown:
            raise CommandError(f"unknown scopes {unknown}; offered: {tool_scopes()}")

        client = Client(name=name, type=Client.Type.PUBLIC, skip_consent=False)
        client.set_redirect_uris(redirect_uris)
        client.set_scopes(scopes)
        client.set_default_scopes(scopes)
        client.set_grant_types([Client.GrantType.AUTHORIZATION_CODE, Client.GrantType.REFRESH_TOKEN])
        client.set_response_types([Client.ResponseType.CODE])
        client.save()
        self.stdout.write(f"registered client {client.id} ({name}): scopes {scopes}, redirect URIs {redirect_uris}")
