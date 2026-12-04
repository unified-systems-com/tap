"""Tool bounds: required settings with no default (req-tap-ai-bounds).

Every bound is read from ``settings.TAP_AI_BOUNDS``, a mapping of the names in
:data:`BOUND_NAMES` to positive integers. **Nothing in code sets a value**: the owner sets each
one from a measurement (the acceptance questions timed through the CLI), with what breaks if it
is wrong either way. Until then:

- the CLI runs, inside the container, under the read-only role's existing statement limits, and
  applies whichever row and byte bounds are set (none, at first), returning whole results;
- a network adapter (the planned MCP plugin) refuses to start, naming the unset bounds (:func:`missing`).

A result over a set row or byte bound is refused with ``result_too_large``, never truncated.
"""

from __future__ import annotations

from typing import Final

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

ROWS_PER_RESULT: Final = "rows_per_result"
BYTES_PER_RESPONSE: Final = "bytes_per_response"
REQUESTS_PER_WINDOW: Final = "requests_per_window"
WINDOW_SECONDS: Final = "window_seconds"
CONCURRENT_CALLS: Final = "concurrent_calls"
STATEMENT_TIMEOUT_MS: Final = "statement_timeout_ms"

# The bounds the spec names: rows per result, bytes per response, requests per caller per window
# (a count and the window it counts over), concurrent calls per caller, and Gryphon statement time
# for tool calls. There is no page size, because phase 1 does not page (tap#1455).
BOUND_NAMES: Final[tuple[str, ...]] = (
    ROWS_PER_RESULT,
    BYTES_PER_RESPONSE,
    REQUESTS_PER_WINDOW,
    WINDOW_SECONDS,
    CONCURRENT_CALLS,
    STATEMENT_TIMEOUT_MS,
)


def configured() -> dict[str, int]:
    """The bounds the operator has set, validated; an unset bound is absent from the result.

    Raises:
        ImproperlyConfigured: ``TAP_AI_BOUNDS`` is not a mapping, names an unknown bound, or holds
            a value that is not a positive integer. A bad bound fails loud; it is never ignored.
    """
    raw = getattr(settings, "TAP_AI_BOUNDS", None)
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ImproperlyConfigured(
            f"TAP_AI_BOUNDS must be a mapping of bound name to integer, got {type(raw).__name__}"
        )
    unknown = sorted(set(raw) - set(BOUND_NAMES))
    if unknown:
        raise ImproperlyConfigured(f"TAP_AI_BOUNDS names unknown bound(s) {unknown}; known: {list(BOUND_NAMES)}")
    out: dict[str, int] = {}
    for name, value in raw.items():
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ImproperlyConfigured(f"TAP_AI_BOUNDS[{name!r}] must be a positive integer, got {value!r}")
        out[name] = value
    return out


def missing() -> list[str]:
    """The bounds not yet set, in declaration order. A network adapter (the planned MCP plugin) refuses to start while any is."""
    have = configured()
    return [name for name in BOUND_NAMES if name not in have]
