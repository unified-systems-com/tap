"""``manage.py agent_tools`` — the in-container CLI door to the agent tools (req-tap-ai-cli).

    manage.py agent_tools list                         --user-id 7
    manage.py agent_tools describe grid.query          --user-id 7
    manage.py agent_tools call grid.query --input '{"query": "MATCH (b:batch) RETURN b.name"}' --user-id 7
    manage.py agent_tools call grid.search.run --input-file q.json --email someone@example.com

Every subcommand runs as the actor named by ``--user-id`` (authoritative) or ``--email`` (a lookup
that fails loud on zero or several matches; email is not identity, req-tap-auth-email-not-identity).
There is no default actor and no flag that skips authorization.

**The trust boundary is the container.** Whoever can run ``manage.py`` here already holds the
database credentials and ``manage.py shell``, so naming any user — the superuser included — grants
nothing that access did not already grant. The CLI makes that access named, schema-checked and
logged; it is not a boundary against it, and it does not refuse superuser or admin actors (owner
ruling 2026-12-02, Q120b). Restrictions belong where callers come from outside: ``/mcp``.

Stdout carries exactly one JSON document: the tool output, the listing, or an error object
``{"error": {"code": ..., "message": ...}}``, in the registry's canonical compact encoding
(``registry.encode``) with no trailing newline, so it is byte for byte what the byte bound measured.
A failure exits non-zero (req-tap-ai-cli-3).

**When the database is down** the actor cannot be resolved and no capability can be authorized,
so nothing can run. Every subcommand then answers ``database_unavailable`` with the ``db`` health
probe's own result as ``db`` (its status, its stable code such as ``db.query_failed``, and its
detail), and exits 1, instead of a traceback (req-tap-ai-cli-4, owner ruling 2026-12-04, Q43d).
This is inside the container only; it adds no network surface.

TAP-IMPLEMENTS: req-tap-ai-cli@3d235b792b4e/a3faa6d8a73a (surface) —
    the CLI door: list, describe and call as an explicitly named actor, one JSON document on stdout.
"""

from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path
from typing import Any, NoReturn

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandParser

from tap_ai import audit, registry
from tap_ai.errors import ErrorCode, ToolError
from tap_grid.caller_context import CallerContext

ADAPTER = "cli"

# Exit codes: 1 for a refused or failed call (the JSON error says which), 2 for a usage error the
# command itself caught (no actor, unreadable input).
EXIT_REFUSED = 1
EXIT_USAGE = 2


def _refuse_constant(token: str) -> Any:
    """``NaN``, ``Infinity`` and ``-Infinity`` are not JSON; Python's decoder accepts them unless told not to."""
    raise ValueError(f"{token} is not a JSON number")


def _finite_float(text: str) -> float:
    """A JSON number literal as a float, refusing one that overflows to infinity (``1e999``)."""
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("a number overflows to infinity, which JSON cannot carry")
    return value


class _Usage(Exception):
    """A usage error the command reports as a JSON error object and exit code 2."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class Command(BaseCommand):
    help = "List, describe and call the agent read tools as a named user; JSON on stdout."

    # A machine reads stdout: no system-check banner or colour codes in it.
    requires_system_checks: list[str] = []

    def add_arguments(self, parser: CommandParser) -> None:
        actor = parser.add_mutually_exclusive_group()
        actor.add_argument("--user-id", type=int, help="The acting user's internal id (authoritative).")
        actor.add_argument(
            "--email",
            help="Look the acting user up by email; refused if zero or several users carry it.",
        )
        sub = parser.add_subparsers(dest="action", required=True)
        sub.add_parser("list", help="The tools this user may call.")
        describe = sub.add_parser("describe", help="One tool's description and schemas.")
        describe.add_argument("tool")
        call = sub.add_parser("call", help="Call one tool.")
        call.add_argument("tool")
        source = call.add_mutually_exclusive_group()
        source.add_argument("--input", help="The input object, as JSON. Defaults to {}.")
        source.add_argument("--input-file", help="A file holding the input object, as JSON.")

    def handle(self, *args: Any, **options: Any) -> None:
        started = time.monotonic()
        user = None
        try:
            with registry.database_reachable("resolving the acting user"):
                user = self._resolve_actor(options)
            caller = CallerContext(user=user)
            action = options["action"]
            if action == "list":
                with registry.database_reachable("listing the tools the caller may call"):
                    tools = registry.list_tools(caller, listed=None)
                self._emit({"tools": [t.describe() for t in tools]})
            elif action == "describe":
                with registry.database_reachable("authorizing the description"):
                    described = self._describe(caller, options["tool"])
                self._emit(described)
            else:
                inputs = self._read_input(options)
                self._emit(registry.call(options["tool"], inputs, caller=caller, adapter=ADAPTER, listed=None))
        except ToolError as exc:
            payload = exc.as_dict()
            if exc.code is ErrorCode.DATABASE_UNAVAILABLE:
                if user is None and options.get("action") == "call":
                    # The actor lookup failed, so registry.call never ran: log this call here.
                    self._log_refused(options, exc.code.value, started, user)
                payload["error"]["db"] = self._db_probe()
            self._fail(payload, EXIT_REFUSED)
        except _Usage as exc:
            if options.get("action") == "call":
                # Refused before registry.call, which logs every call it sees: log this one here, so
                # every call writes exactly one record (req-tap-ai-audit-1).
                self._log_refused(options, exc.code, started, user)
            self._fail({"error": {"code": exc.code, "message": exc.message}}, EXIT_USAGE)

    def _log_refused(self, options: dict[str, Any], code: str, started: float, user: Any) -> None:
        """The one record for a call refused before ``registry.call`` saw it (req-tap-ai-audit-1)."""
        audit.log_refused_before_call(
            adapter=ADAPTER,
            tool=registry.logged_name(options["tool"]),
            app=registry.logged_app(options["tool"]),
            error_code=code,
            started=started,
            actor=getattr(user, "username", None),
            actor_id=getattr(user, "pk", None),
            input_bytes=self._input_size(options),
        )

    @staticmethod
    def _db_probe() -> dict[str, Any]:
        """The ``db`` health probe's own result, for a ``database_unavailable`` refusal (owner ruling Q43d).

        The probe never raises and its detail is an exception's type name, never its message
        (``tap_health.results.exception_detail``), so nothing about the connection leaks.
        """
        from tap_health.probes import probe_db

        return probe_db().as_dict()

    @staticmethod
    def _resolve_actor(options: dict[str, Any]) -> Any:
        """The named actor: by id, or by an email that matches exactly one user."""
        user_model = get_user_model()
        if options.get("user_id") is not None:
            try:
                return user_model.objects.get(pk=options["user_id"])
            except user_model.DoesNotExist:
                raise _Usage(ErrorCode.MISSING_ACTOR.value, f"no user has id {options['user_id']}") from None
        email = options.get("email")
        if email:
            matches = list(user_model.objects.filter(email__iexact=email).order_by("pk")[:2])
            if not matches:
                raise _Usage(ErrorCode.MISSING_ACTOR.value, f"no user has email {email!r}; select by --user-id")
            if len(matches) > 1:
                raise _Usage(
                    ErrorCode.AMBIGUOUS.value,
                    f"several users have email {email!r}; email is not identity, select by --user-id",
                )
            return matches[0]
        raise _Usage(
            ErrorCode.MISSING_ACTOR.value,
            "name the acting user with --user-id (or --email); there is no default actor",
        )

    @staticmethod
    def _describe(caller: CallerContext, name: str) -> dict[str, Any]:
        """One tool's declaration, if the caller may call it; a tool it may not is refused, not shown."""
        from tap_auth import policy

        tool = registry.get_tool(name, caller)
        if tool not in registry.list_tools(caller, listed=None):
            # The first capability of the tool's whole declared set the caller lacks (req-tap-ai-tool-capabilities).
            lacking = next((c for c in tool.capabilities if not policy.can(caller, c)), tool.capability)
            raise ToolError(
                ErrorCode.CAPABILITY_DENIED,
                f"the caller lacks capability {lacking!r}, which {name!r} requires",
                capability=lacking,
            )
        return tool.describe()

    @staticmethod
    def _read_input(options: dict[str, Any]) -> Any:
        """The call's input object from --input or --input-file; {} when neither is given."""
        if options.get("input_file"):
            try:
                text = Path(options["input_file"]).read_text(encoding="utf-8")
            except OSError as exc:
                raise _Usage(ErrorCode.INVALID_INPUT.value, f"cannot read --input-file: {exc}") from exc
            except UnicodeDecodeError as exc:
                raise _Usage(
                    ErrorCode.INVALID_INPUT.value,
                    f"--input-file is not UTF-8 (invalid byte at offset {exc.start}); JSON input must be UTF-8",
                ) from exc
        else:
            text = options.get("input") or "{}"
        try:
            return json.loads(text, parse_constant=_refuse_constant, parse_float=_finite_float)
        except json.JSONDecodeError as exc:
            raise _Usage(ErrorCode.INVALID_INPUT.value, f"the input is not valid JSON: {exc}") from exc
        except RecursionError:
            raise _Usage(ErrorCode.INVALID_INPUT.value, "the input is nested too deeply to decode") from None
        except ValueError as exc:
            # A non-finite number (refused below), or an integer past the interpreter's digit limit.
            raise _Usage(ErrorCode.INVALID_INPUT.value, f"the input is not strict JSON: {exc}") from None

    @staticmethod
    def _input_size(options: dict[str, Any]) -> int:
        """The input's size in bytes, as far as it can be known without reading it twice; 0 if unknown."""
        if options.get("input") is not None:
            return len(str(options["input"]).encode("utf-8"))
        if options.get("input_file"):
            try:
                return Path(options["input_file"]).stat().st_size
            except OSError:
                return 0
        return 0

    def _emit(self, payload: dict[str, Any]) -> None:
        """Write the payload in the registry's canonical encoding, and nothing else (no indent, no newline).

        The byte bound measures ``registry.encode``, so stdout is exactly the size the bound admitted.
        A person who wants it indented pipes it through ``jq`` or ``python -m json.tool``.
        """
        self.stdout.write(registry.encode(payload), ending="")

    def _fail(self, payload: dict[str, Any], code: int) -> NoReturn:
        self._emit(payload)
        self.stdout.flush()
        sys.exit(code)
