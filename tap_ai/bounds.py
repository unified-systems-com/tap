"""Tool bounds: required settings with no default, and one fixed byte backstop (req-tap-ai-bounds).

Every configurable bound is read from ``settings.TAP_AI_BOUNDS``, a mapping of the names in
:data:`BOUND_NAMES` to positive integers. **Nothing in code sets a value**: the owner sets each
one from a measurement (the acceptance questions timed through the CLI), with what breaks if it
is wrong either way. Until then:

- the CLI runs, inside the container, under the read-only role's existing statement limits;
- a network adapter (the planned MCP plugin) refuses to start, naming the unset bounds (:func:`missing`).

The size of a response is not one of those settings. There is no row bound, and the byte bound is
the fixed backstop :data:`BYTES_PER_RESPONSE_BACKSTOP`, applied by the registry to every adapter, the
CLI included (owner ruling 2026-12-07, Q21). A result over it is refused with ``result_too_large``,
never truncated.
"""

from __future__ import annotations

from typing import Final

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

REQUESTS_PER_WINDOW: Final = "requests_per_window"
WINDOW_SECONDS: Final = "window_seconds"
CONCURRENT_CALLS: Final = "concurrent_calls"
STATEMENT_TIMEOUT_MS: Final = "statement_timeout_ms"

# The bounds an operator sets: requests per caller per window (a count and the window it counts
# over), concurrent calls per caller, and Gryphon statement time for tool calls.
BOUND_NAMES: Final[tuple[str, ...]] = (
    REQUESTS_PER_WINDOW,
    WINDOW_SECONDS,
    CONCURRENT_CALLS,
    STATEMENT_TIMEOUT_MS,
)

BYTES_PER_RESPONSE_BACKSTOP: Final = 16 * 1024 * 1024
"""The largest encoded tool output any adapter returns: 16 MiB (16,777,216 bytes), fixed in code.

Owner ruling 2026-12-07 (Q21c): ``bytes_per_response`` stops being a per-install setting and stays
only as this backstop. Basis: Claude Code stops reading an MCP HTTP response past 16 MiB and the
request fails (code.claude.com/docs/en/mcp, "MCP output limits and warnings"); under that size it
never refuses a successful result, and past 25,000 tokens or 50,000 characters it saves it to a
file. A result over the backstop is refused with ``result_too_large``, never truncated. The size it
measures is the registry's canonical encoding of the tool's output (``registry.encode``).
"""

BYTES_PER_RESPONSE: Final = "bytes_per_response"
"""The ``bound`` a ``result_too_large`` refusal names when the output is over the backstop. The name is
kept (Q21c keeps ``bytes_per_response`` as the backstop); it is no longer a setting."""

# Bounds the owner retired (ruling 2026-12-07, Q21b and Q21c). Naming one in TAP_AI_BOUNDS is a
# stale setting, refused loudly rather than ignored.
RETIRED_BOUNDS: Final[dict[str, str]] = {
    "rows_per_result": (
        "retired by owner ruling 2026-12-07 (Q21b): there is no row bound; tools that can return large "
        "sets page by cursor instead"
    ),
    BYTES_PER_RESPONSE: (
        "retired by owner ruling 2026-12-07 (Q21c): the byte bound is now the fixed backstop "
        f"tap_ai.bounds.BYTES_PER_RESPONSE_BACKSTOP ({BYTES_PER_RESPONSE_BACKSTOP} bytes), not a setting"
    ),
}


def configured() -> dict[str, int]:
    """The bounds the operator has set, validated; an unset bound is absent from the result.

    Raises:
        ImproperlyConfigured: ``TAP_AI_BOUNDS`` is not a mapping, names a retired or unknown bound,
            or holds a value that is not a positive integer. A bad bound fails loud; it is never
            ignored.
    """
    raw = getattr(settings, "TAP_AI_BOUNDS", None)
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ImproperlyConfigured(
            f"TAP_AI_BOUNDS must be a mapping of bound name to integer, got {type(raw).__name__}"
        )
    retired = sorted(set(raw) & set(RETIRED_BOUNDS))
    if retired:
        reasons = "; ".join(f"{name!r} is {RETIRED_BOUNDS[name]}" for name in retired)
        raise ImproperlyConfigured(
            f"TAP_AI_BOUNDS names unknown bound(s) {retired}: {reasons}. Remove it; known: {list(BOUND_NAMES)}"
        )
    unknown = sorted(set(raw) - set(BOUND_NAMES))
    if unknown:
        raise ImproperlyConfigured(f"TAP_AI_BOUNDS names unknown bound(s) {unknown}; known: {list(BOUND_NAMES)}")
    out: dict[str, int] = {}
    for name, value in raw.items():
        if isinstance(value, float) and value.is_integer():
            # JSON Schema's ``integer`` accepts 4.0, so a profile that passed boot validation means 4.
            value = int(value)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ImproperlyConfigured(f"TAP_AI_BOUNDS[{name!r}] must be a positive integer, got {value!r}")
        out[name] = value
    return out


def missing() -> list[str]:
    """The bounds not yet set, in declaration order. A network adapter (the planned MCP plugin) refuses to start while any is."""
    have = configured()
    return [name for name in BOUND_NAMES if name not in have]
