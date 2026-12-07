"""Cursor paging over a built result: ``grid.query`` and ``grid.search.run`` (req-tap-ai-query, req-tap-ai-search).

Owner rulings 2026-12-07, mcp-build: cursor pagination is the rule for a tool that can return a large set,
the tool taking ``cursor`` and returning ``next_cursor`` with a page size it chooses (Q21a); and, for now,
the page is cut from the BUILT result (Q22a). Gryphon materialises the whole result before any page can be
cut (tap#1455), so every call runs the query whole and returns one page of it; a later call carrying the
cursor runs it again and returns the next page. Paging bounds what a call returns, not what it executes.

**The page target** is :data:`PAGE_TARGET_CHARS`, a design constant derived from the client's documented
limit, not a setting. **The cursor** is a signed token (``django.core.signing``, the instance's
``SECRET_KEY``, salt :data:`CURSOR_SALT`) carrying the offset, a keyed binding to the exact call it came
from, and a keyed digest of the whole ordered result it was cut from. It grants nothing: every call is
authorized as its caller, and runs as that caller.

**Order.** Offset paging over a re-run is right only when the re-run yields the same sequence. Gryphon
gives a deterministic order when the query declares ``ORDER BY`` (ties broken by ``entity_id``, or by the
group columns of an aggregate); without one, its order is the database's (``Entity`` and ``Edge`` default
to newest first, and ties are possible). So a result that pages, from a Gryphon query that declares no
order, is first put in a canonical order: rows by their canonical encoding, then nodes and edges by
``entity_id``. An ``orm`` or ``module`` Search pages in its runner's own order, which the Search author
declares and the tool cannot see. Either way the cursor's digest catches any difference: a re-run whose
ordered result is not the one the cursor was cut from is refused ``cursor_stale``, never paged into gaps
or repeats.

TAP-IMPLEMENTS: req-tap-ai-query@13c8a635e4d0/4173ae004248 (enforcement) —
    grid.query's paging: the page target, the signed cursor bound to the call and caller, the canonical
    order for a query with no ORDER BY, and cursor_stale for a changed result.
TAP-IMPLEMENTS: req-tap-ai-search@d40cbe626f46/4173ae004248 (enforcement) —
    grid.search.run's paging, the same mechanism, cut within the max_limit cap the tool checks first.
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from typing import Any, Final

from django.core import signing
from django.utils.crypto import salted_hmac

from tap_ai.errors import ErrorCode, ToolError
from tap_ai.registry import ToolResult, encode
from tap_ai.tools.envelope import from_service
from tap_grid.caller_context import get_caller_context

PAGE_TARGET_CHARS: Final = 20_000
"""The most characters one page's encoded output aims for (the whole tool output, wrapper and cursor included).

Derived from the client's documented limit, not chosen as a knob. Claude Code saves an MCP result to a
file, instead of reading it inline, past 25,000 tokens or 50,000 characters (code.claude.com/docs/en/mcp,
"MCP output limits and warnings"). A tool with an output schema returns its result as ``structuredContent``
and, per the MCP specification, SHOULD also return the same JSON serialized as text, so one result can
arrive twice: one copy must stay under half the character threshold (25,000). 20,000 leaves a fifth of
that half for the MCP framing around it. The encoding is ASCII-only (``registry.encode``), and a token
covers at least one byte, so one copy is also at most 20,000 tokens, under the 25,000-token threshold.
A page always holds at least one item, so one item larger than the target is a page of its own; one over
the 16 MiB backstop (``tap_ai.bounds.BYTES_PER_RESPONSE_BACKSTOP``) is refused ``result_too_large``.
"""

CURSOR_SALT: Final = "tap_ai.tools.paging.cursor"
"""The signing salt: a cursor signed for anything else on the instance does not verify here."""

_VERSION: Final = 1

_SECTIONS: Final = ("rows", "nodes", "edges")
"""The order a result's items are paged in: projected rows, then whole nodes, then whole edges."""

CURSOR_INPUT: Final[dict[str, Any]] = {
    "type": "string",
    "minLength": 1,
    "description": (
        "The next_cursor a previous call of this tool returned, to get the next page of the same call. "
        "Send every other input unchanged: a cursor continues only the call it came from. Omit it for the "
        "first page."
    ),
}

PAGE_PROPERTIES: Final[dict[str, Any]] = {
    "next_cursor": {
        "type": "string",
        "description": (
            "Present when more of the result remains: call the tool again with the same inputs and this as "
            "cursor for the next page. Absent on the last page, and on a result that fits in one response."
        ),
    },
    "page": {
        "type": "object",
        "description": (
            "Present when the result is paged: where this page sits in the whole result. Absent when the "
            "whole result came back in one response."
        ),
        "required": ["offset", "total"],
        "properties": {
            "offset": {
                "type": "integer",
                "description": (
                    "How many items of the whole result come before this page, counting its rows, then its "
                    "nodes, then its edges."
                ),
            },
            "total": {
                "type": "object",
                "description": "How many of each the whole result holds, across every page.",
                "required": ["nodes", "edges", "rows"],
                "properties": {
                    "nodes": {"type": "integer", "description": "Nodes in the whole result."},
                    "edges": {"type": "integer", "description": "Edges in the whole result."},
                    "rows": {"type": "integer", "description": "Projected rows in the whole result."},
                },
            },
        },
    },
}


def gryphon_declares_order(query: str) -> bool:
    """Whether a Gryphon query declares ``ORDER BY``; a query that does not parse declares none."""
    from tap_grid.gryphon import parse_gryphon

    try:
        return parse_gryphon(query).order_by is not None
    except Exception:  # noqa: BLE001 - the query already ran; an unparseable one has no declared order
        return False


def _canonical(items: list[tuple[str, Any]]) -> list[tuple[str, Any]]:
    """Rows by their canonical encoding, nodes and edges by ``entity_id``: a total order on any result."""

    def key(item: tuple[str, Any]) -> tuple[int, str]:
        section, value = item
        if section != "rows" and isinstance(value, dict) and value.get("entity_id") is not None:
            return (_SECTIONS.index(section), str(value["entity_id"]))
        return (_SECTIONS.index(section), encode(value))

    return sorted(items, key=key)


def _binding_key(tool: str, binding: Any) -> str:
    """A keyed fingerprint of the exact call: tool, caller and inputs. Keyed so a cursor reveals no input."""
    caller = get_caller_context()
    user_pk = getattr(getattr(caller, "user", None), "pk", None)
    payload = encode({"tool": tool, "user": str(user_pk), "binding": binding})
    return salted_hmac(f"{CURSOR_SALT}.binding", payload, algorithm="sha256").hexdigest()


def _result_digest(key: str, encoded_items: list[str], sections: list[str]) -> str:
    """A keyed digest of the whole ordered result, so a cursor reveals nothing of the rows it was cut from.

    Keyed by the call's binding key too (caller, tool, inputs), so two callers' cursors over the same result
    carry different digests and cannot be compared without replaying either (#1851 review round 2).
    """
    mac = salted_hmac(f"{CURSOR_SALT}.result", key, algorithm="sha256")
    for section, text in zip(sections, encoded_items, strict=True):
        mac.update(f"{section}\x00{text}\x1e".encode())
    return mac.hexdigest()


def _sign(tool: str, key: str, digest: str, offset: int) -> str:
    return signing.dumps({"v": _VERSION, "t": tool, "k": key, "d": digest, "o": offset}, salt=CURSOR_SALT)


@dataclass(frozen=True)
class Position:
    """Where a call starts in its result: its binding key, and the digest and offset its cursor carried."""

    tool: str
    key: str
    digest: str | None  # None: no cursor, the first page
    offset: int


def position_for(tool: str, binding: Any, cursor: str | None) -> Position:
    """Check a cursor against the call it is sent with, before anything runs.

    Args:
        tool: The calling tool's name; the cursor is bound to it.
        binding: The call's own inputs, JSON-encodable: the cursor is bound to exactly these, and to the caller.
        cursor: The cursor the caller sent, or ``None`` for the first page.

    Raises:
        ToolError: ``invalid_input`` for a cursor this instance did not sign or that was altered, or one
            issued for another tool, query or Search, inputs, layer or caller.
    """
    key = _binding_key(tool, binding)
    if cursor is None:
        return Position(tool=tool, key=key, digest=None, offset=0)
    payload = verify_issued(tool, cursor)
    if not hmac.compare_digest(payload["k"], key):
        raise ToolError(
            ErrorCode.INVALID_INPUT,
            f"cursor was issued for a different {tool} call (another query or Search, other inputs or layer, "
            "or another caller); send the inputs of the call it came from unchanged, or call again without a "
            "cursor to start over",
        )
    return Position(tool=tool, key=key, digest=payload["d"], offset=payload["o"])


def verify_issued(tool: str, cursor: str) -> dict[str, Any]:
    """Verify a cursor's signature, version and tool, before any lookup the call makes (#1851 review).

    A tool that resolves something from its inputs first (``grid.search.run`` finds the Search) calls this
    before that lookup, so a bad cursor is refused ``invalid_input`` rather than surfacing as the lookup's own
    ``not_found`` or ``ambiguous``. :func:`position_for` calls it too, then checks the binding.

    Raises:
        ToolError: ``invalid_input`` for a cursor this instance did not sign, that was altered, that another
            version of the tool issued, or that another tool issued.
    """
    try:
        payload = signing.loads(cursor, salt=CURSOR_SALT)
    except signing.BadSignature:
        raise ToolError(
            ErrorCode.INVALID_INPUT,
            "cursor is not one this instance issued, or it has been altered; call again without a cursor to "
            "start from the first page",
        ) from None
    if (
        not isinstance(payload, dict)
        or payload.get("v") != _VERSION
        or not isinstance(payload.get("o"), int)
        or isinstance(payload.get("o"), bool)
        or not isinstance(payload.get("d"), str)
        or not isinstance(payload.get("k"), str)
    ):
        raise ToolError(
            ErrorCode.INVALID_INPUT,
            "cursor is not one this version of the tool issued; call again without a cursor to start over",
        )
    if payload.get("t") != tool:
        raise ToolError(
            ErrorCode.INVALID_INPUT,
            f"cursor was issued by another tool, not {tool}; a cursor continues only the call it came from",
        )
    return payload


def page(
    position: Position,
    envelope: dict[str, Any],
    *,
    declared_order: bool,
    extra: dict[str, Any] | None = None,
) -> ToolResult:
    """One page of a built service envelope, with ``next_cursor`` while more remains.

    Args:
        position: What :func:`position_for` returned for this call, before the service ran.
        envelope: The service's whole envelope (``nodes``, ``edges``, ``rows``, ``warnings``).
        declared_order: Whether the producer declares the result's order. When it does not, a result that
            pages is put in canonical order first (module docstring).
        extra: Fields every response carries before the envelope (``grid.search.run``'s ``search``).

    Returns:
        A result that fits in :data:`PAGE_TARGET_CHARS`, asked for without a cursor, comes back whole in
        today's shape. Otherwise one page, with ``page`` and, unless it is the last, ``next_cursor``.

    Raises:
        ToolError: ``cursor_stale`` when the re-run result is not the one the cursor was cut from.
    """
    tool, key = position.tool, position.key
    whole, whole_rows = from_service(envelope)
    head = dict(extra or {})
    if position.digest is None and len(encode({**head, **whole})) <= PAGE_TARGET_CHARS:
        return ToolResult(output={**head, **whole}, rows=whole_rows)

    items = [(section, value) for section in _SECTIONS for value in whole[section]]
    if not declared_order:
        items = _canonical(items)
    sections = [section for section, _ in items]
    encoded = [encode(value) for _, value in items]
    # Every page repeats the head (a Search's summary), the columns and the warnings, so they are part of the
    # result a cursor is cut from: a change in any of them is cursor_stale too (#1851 review).
    repeated = encode({"head": head, "columns": whole["columns"], "warnings": whole["warnings"]})
    digest = _result_digest(key, [*encoded, repeated], [*sections, "repeated"])

    start = position.offset
    if position.digest is not None:
        if not hmac.compare_digest(position.digest, digest) or not 0 <= start < len(items):
            raise ToolError(
                ErrorCode.CURSOR_STALE,
                f"{tool}'s result has changed since this cursor was issued (the grid changed, or the order the "
                "runner returned is not the one it returned before), so the next page could repeat or skip "
                "items; nothing is returned. Call again without a cursor to start from the first page.",
            )

    total = {section: len(whole[section]) for section in _SECTIONS}
    # The page's fixed cost, measured with the largest numbers it can hold and the longest cursor it can carry.
    longest = max(len(_sign(tool, key, digest, len(items))), len(_sign(tool, key, digest, start)))
    skeleton = {
        **head,
        **{section: [] for section in _SECTIONS},
        "columns": whole["columns"],
        "counts": {section: len(items) for section in _SECTIONS},
        "warnings": whole["warnings"],
        "page": {"offset": len(items), "total": total},
        "next_cursor": "x" * longest,
    }
    used = len(encode(skeleton))
    end = start
    while end < len(items):
        cost = len(encoded[end]) + 1  # the item and, at most, the comma before it
        if end > start and used + cost > PAGE_TARGET_CHARS:
            break  # a page always holds at least one item, so one item over the target still makes progress
        used += cost
        end += 1

    body: dict[str, list[Any]] = {section: [] for section in _SECTIONS}
    for section, value in items[start:end]:
        body[section].append(value)
    output: dict[str, Any] = {
        **head,
        **body,
        "columns": whole["columns"],
        "counts": {section: len(body[section]) for section in _SECTIONS},
        "warnings": whole["warnings"],
        "page": {"offset": start, "total": total},
    }
    if end < len(items):
        output["next_cursor"] = _sign(tool, key, digest, end)
    rows = len(body["rows"]) if body["rows"] else len(body["nodes"]) + len(body["edges"])
    return ToolResult(output=output, rows=rows)
