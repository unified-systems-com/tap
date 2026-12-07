"""Typed tool errors (req-tap-ai-registry: "Errors are typed").

Every refusal an adapter returns is a :class:`ToolError` with a stable ``code``. The codes are
the contract an agent branches on; the message is for a person or a model to read.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    """The stable codes a tool call can be refused with."""

    MISSING_ACTOR = "missing_actor"
    """No named actor is bound (req-tap-ai-caller-1)."""
    INACTIVE_ACTOR = "inactive_actor"
    """The named actor is disabled or deactivated."""
    CAPABILITY_DENIED = "capability_denied"
    """The actor lacks the tool's capability; ``capability`` names it (req-tap-ai-registry-3)."""
    UNKNOWN_TOOL = "unknown_tool"
    """No tool of that name is registered."""
    INVALID_INPUT = "invalid_input"
    """The input fails the tool's input schema, or a Search's ``input_schema`` (req-tap-ai-registry-2)."""
    NOT_FOUND = "not_found"
    """The thing the input names (a Search, a type, a run) does not exist."""
    AMBIGUOUS = "ambiguous"
    """A name the input gives matches more than one thing; the remedy is to select by id."""
    QUERY_REJECTED = "query_rejected"
    """Gryphon refused the query; its own message and remedy are passed through (req-tap-ai-query-3)."""
    EXECUTION_FAILED = "execution_failed"
    """The service layer raised while executing; nothing is returned."""
    RESULT_TOO_LARGE = "result_too_large"
    """The result exceeds a bound (the byte backstop, or a Search's ``max_limit``); never truncated (req-tap-ai-bounds-3)."""
    CURSOR_STALE = "cursor_stale"
    """A paged tool's re-run result is not the one the cursor was cut from (the grid changed, or a runner's order
    did), so the next page could repeat or skip items; nothing is returned, and the remedy is to call again without
    a cursor (req-tap-ai-query-5, req-tap-ai-search-5; owner rulings 2026-12-07, Q21a, Q22a)."""
    OUTPUT_SCHEMA_VIOLATION = "output_schema_violation"
    """The tool produced output its own schema rejects: a server error, never a result (req-tap-ai-registry-2)."""
    INSUFFICIENT_SCOPE = "insufficient_scope"
    """A bearer caller's human holds every capability the tool requires, but the token's scopes do not cover
    them all; ``scopes`` names the missing ones. The one refusal that names a tool outside the caller's set,
    so a client can step up (req-tap-ai-mcp-9; tap#1766 SC4)."""
    BOUNDS_MISCONFIGURED = "bounds_misconfigured"
    """The instance's ``TAP_AI_BOUNDS`` is invalid (a retired name, a non-positive value, a malformed ``ai.bounds``
    block), so nothing ran; the message names what is wrong (req-tap-ai-bounds, #1834 review)."""
    DATABASE_UNAVAILABLE = "database_unavailable"
    """The database could not be reached to resolve the actor or authorize the call, so nothing ran; the CLI
    adds the ``db`` health probe's own result as ``db`` (req-tap-ai-cli-4, owner ruling 2026-12-04, Q43d)."""


class ToolError(Exception):
    """A refused tool call, with a stable code and the details an agent needs to act on it."""

    def __init__(self, code: ErrorCode, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details

    def as_dict(self) -> dict[str, Any]:
        """The JSON error object both adapters return."""
        return {"error": {"code": self.code.value, "message": self.message, **self.details}}


class ToolDeclarationError(Exception):
    """A tool declaration the registry refuses at registration (start-up), never at call time."""


class ReadOnlyViolation(ToolDeclarationError):
    """A ``write``-class tool was registered while ``req-ai-readonly-v0`` stands (req-tap-ai-read-only-1)."""
