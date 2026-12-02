"""Redaction helper for structured diagnostic data.

TAP-IMPLEMENTS: req-tap-cares-secrets-redaction@c752df4d0b74/acf9520bf70f (derivation) — the
    recursive redaction helper every diagnostic surface routes through.

req-tap-cares-secrets-redaction (spec-tap-cares-secrets.md).

`redact(value)` returns a deep copy of `value` with the values of any
mapping key whose name contains a sensitive substring replaced with the
mask. Lists and tuples are recursed into; scalars pass through unchanged.

This is a defensive belt for diagnostics, exception context, and run
records. Capability code that already has a typed `Secret` in hand should
keep `secret.data` out of every log line it writes — the redactor only
catches what reaches it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Final

DEFAULT_MASK: Final[str] = "***REDACTED***"

# Substrings (case-insensitive) that mark a mapping key as sensitive.
# Adding patterns here is cheap; removing them is not — false negatives are
# the failure mode that matters.
_SENSITIVE_SUBSTRINGS: Final[tuple[str, ...]] = (
    "secret",
    "token",
    "password",
    "passwd",
    "private_key",
    "privatekey",
    "credential",
    "api_key",
    "apikey",
)


def is_sensitive_key(key: Any) -> bool:
    """Whether a mapping key's name marks its value as sensitive (the key-name half of redaction)."""
    if not isinstance(key, str):
        return False
    lowered = key.lower()
    return any(needle in lowered for needle in _SENSITIVE_SUBSTRINGS)


def redact(
    value: Any,
    *,
    mask: str = DEFAULT_MASK,
    extra_sensitive: Iterable[str] = (),
) -> Any:
    """Recursively redact sensitive-looking values from `value`.

    Mappings: every key whose name contains a sensitive substring has its
    value replaced with `mask`; other values are recursed into.

    Lists and tuples: recursed into element-by-element; the original
    container type is preserved.

    Scalars: returned unchanged.

    `extra_sensitive` lets a caller add per-call sensitive substrings (e.g.
    a kind-specific field name) without mutating module state.
    """
    extras = tuple(s.lower() for s in extra_sensitive)

    def _sensitive(key: Any) -> bool:
        if is_sensitive_key(key):
            return True
        if not isinstance(key, str) or not extras:
            return False
        lowered = key.lower()
        return any(needle in lowered for needle in extras)

    def _walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: (mask if _sensitive(k) else _walk(v)) for k, v in node.items()}
        if isinstance(node, list):
            return [_walk(item) for item in node]
        if isinstance(node, tuple):
            return tuple(_walk(item) for item in node)
        return node

    return _walk(value)


def redact_known_values(text: str, values: Iterable[Any], *, mask: str = DEFAULT_MASK) -> str:
    """Replace every occurrence of each string leaf of `values` in `text` with `mask`.

    For exception text a run is about to store (req-tap-cares-run-node-4, req-tap-cares-v0-emitter-13):
    the caller passes the envelope data the run resolved, and any of its strings that an exception
    message echoed is masked. Longest first, so a value containing another is masked whole. Empty
    strings are skipped; nothing else is.
    """

    def _leaves(node: Any) -> Iterable[str]:
        if isinstance(node, str):
            yield node
        elif isinstance(node, Mapping):
            for v in node.values():
                yield from _leaves(v)
        elif isinstance(node, (list, tuple, set, frozenset)):
            for v in node:
                yield from _leaves(v)

    secrets = sorted({s for v in values for s in _leaves(v) if s}, key=len, reverse=True)
    for secret in secrets:
        text = text.replace(secret, mask)
    return text
