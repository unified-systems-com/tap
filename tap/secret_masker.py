"""A process-wide masker for secret values: every log line TAP writes is scrubbed of them.

Implements `req-tap-cares-secrets-masker` (tap_cares/specs/spec-tap-cares-secrets.md § Secret
Masker). Prior art: Airflow's secrets masker, which registers each credential when it is fetched
and filters log records against one compiled pattern. This one differs in three ways, each for a
leak that design lets through:

- It scrubs the FINISHED line (`ScrubbingFormatter`), so a traceback and its whole
  `__cause__` / `__context__` chain are scrubbed too, not only the record's message and args.
- It registers each value in the forms a library is likely to print it in: URL-encoded,
  JSON-escaped, `repr`-escaped, base64, and base64 of a `user:password` pair.
- A value is masked unless its kind's data schema says, explicitly, that the field is not
  secret (``"x-tap-secret": false`` on the property). There is no minimum length and no list of
  "sensitive-looking" key names: a token under an unusual key is still masked, and a host or a
  scheme the envelope keeps for its liveness check stays readable only because its kind says so.

What it does not cover, by design: a value transformed before it is printed (hashed, signed,
truncated, split), a credential minted at run time that no one passed to `mask_value` (an STS
session token, an OAuth access token), a non-string secret (only strings are registered), and
output that bypasses logging (`print`, `sys.stdout`). The `manage-secret` skill checks a new
secret kind against this list and escalates a format it does not cover.

Records and other persisted text do not pass through a formatter; `mask(text)` is the same scrub
for a caller that stores exception text (the run records do, through `safe_exception_text`).
"""

from __future__ import annotations

import base64
import json
import logging
import re
import threading
from collections.abc import Iterable, Iterator, Mapping
from typing import Any, Final
from urllib.parse import quote, quote_plus

MASK: Final[str] = "***REDACTED***"

#: A registered value shorter than this is still masked, but warned about once, naming its envelope
#: and field and never the value (owner ruling 2026-11-28, cares-config Q14). A short value is most
#: likely a setting its kind has not marked ``"x-tap-secret": false`` (a region, a flag), and masking
#: it rewrites that text in every log line and record. The warning makes that visible; it never
#: unmasks anything, so a short real secret stays covered.
SHORT_VALUE_WARNING: Final[int] = 8

#: The JSON Schema keyword a secret kind's data schema sets to ``false`` on a property whose value
#: is not secret (a host, a scheme, a TLS flag kept for the liveness check).
NOT_SECRET_KEYWORD: Final[str] = "x-tap-secret"

# Key names that mark the user half of a `user:password` pair (HTTP Basic, client credentials).
_USER_KEYS: Final[frozenset[str]] = frozenset(
    {"user", "username", "user_name", "login", "client_id", "access_key_id", "aws_access_key_id", "account"}
)

Path = tuple[str, ...]

_lock = threading.Lock()
# (kind, path within data, value) for every string leaf of every envelope registered.
_registered: set[tuple[str, Path, str]] = set()
# Values passed to `mask_value` (minted at run time): always masked.
_runtime: set[str] = set()
# kind -> paths its data schema marks not secret.
_not_secret: dict[str, set[Path]] = {}
# (kind, path, value) -> the envelopes ("scope:key") that registered it, for the short-value warning.
_sources: dict[tuple[str, Path, str], set[str]] = {}
# (kind, path) pairs already warned about.
_warned: set[tuple[str, Path]] = set()
_pattern: re.Pattern[str] | None = None
_dirty = False
_logger = logging.getLogger(__name__)
_emitting = threading.local()


def _leaves(node: Any, path: Path = ()) -> Iterator[tuple[Path, str]]:
    if isinstance(node, str):
        if node:
            yield path, node
    elif isinstance(node, Mapping):
        for key, value in node.items():
            yield from _leaves(value, (*path, str(key)))
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _leaves(value, (*path, "[]"))


def _pairs(node: Any) -> Iterator[tuple[str, str]]:
    """`(user, secret)` pairs within one mapping, for base64 `user:secret` forms."""
    if isinstance(node, Mapping):
        users = [v for k, v in node.items() if isinstance(v, str) and v and str(k).lower() in _USER_KEYS]
        secrets = [v for k, v in node.items() if isinstance(v, str) and v and str(k).lower() not in _USER_KEYS]
        for user in users:
            for secret in secrets:
                yield user, secret
        for value in node.values():
            yield from _pairs(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _pairs(value)


def register_secret_data(kind: str, data: Mapping[str, Any], *, source: str = "") -> None:
    """Register every string leaf of an envelope's `data`; called wherever an envelope is built.

    `source` is the envelope's ``scope:key``, named (with the field) in the short-value warning.
    """
    global _dirty
    leaves = set(_leaves(data))
    pairs = {f"{user}:{secret}" for user, secret in _pairs(data)}
    with _lock:
        before = len(_registered), len(_runtime)
        for path, value in leaves:
            _registered.add((kind, path, value))
            if source:
                _sources.setdefault((kind, path, value), set()).add(source)
        # A `user:secret` pair is how HTTP Basic carries a credential; its variants include base64.
        _runtime.update(pairs)
        if (len(_registered), len(_runtime)) != before:
            _dirty = True


def mask_value(value: str) -> None:
    """Mask `value` from here on: for a credential a plugin mints at run time (a session token)."""
    global _dirty
    if not isinstance(value, str) or not value:
        return
    with _lock:
        if value not in _runtime:
            _runtime.add(value)
            _dirty = True


def declare_kind_schema(kind: str, schema: Mapping[str, Any] | None) -> None:
    """Record which fields of `kind`'s data its schema marks ``"x-tap-secret": false``."""
    global _dirty
    if not schema:
        return
    paths = set(_not_secret_paths(schema))
    with _lock:
        current = _not_secret.setdefault(kind, set())
        if not paths <= current:
            current.update(paths)
            _dirty = True


def _not_secret_paths(schema: Mapping[str, Any], path: Path = ()) -> Iterator[Path]:
    properties = schema.get("properties")
    if isinstance(properties, Mapping):
        for name, sub in properties.items():
            if not isinstance(sub, Mapping):
                continue
            if sub.get(NOT_SECRET_KEYWORD) is False:
                yield (*path, str(name))
            yield from _not_secret_paths(sub, (*path, str(name)))
    items = schema.get("items")
    if isinstance(items, Mapping):
        if items.get(NOT_SECRET_KEYWORD) is False:
            yield (*path, "[]")
        yield from _not_secret_paths(items, (*path, "[]"))


def _b64_forms(value: str) -> str:
    return base64.b64encode(value.encode()).decode()


def variants(value: str) -> set[str]:
    """The forms `value` is likely printed in: itself, URL-, JSON- and repr-escaped, base64."""
    forms = {
        value,
        quote(value, safe=""),
        quote_plus(value),
        json.dumps(value)[1:-1],
        json.dumps(value, ensure_ascii=False)[1:-1],
        repr(value)[1:-1],
        _b64_forms(value),
        base64.urlsafe_b64encode(value.encode()).decode(),
    }
    forms |= {form.rstrip("=") for form in forms if form.endswith("=")}
    return {form for form in forms if form}


def masked_values() -> set[str]:
    """Every value currently masked, before variants: registered leaves not marked, plus runtime ones."""
    with _lock:
        return {value for kind, path, value in _registered if path not in _not_secret.get(kind, ())} | set(_runtime)


def _compiled() -> re.Pattern[str] | None:
    global _pattern, _dirty
    with _lock:
        if not _dirty:
            return _pattern
        active = [(kind, path, value) for kind, path, value in _registered if path not in _not_secret.get(kind, ())]
        values = {value for _, _, value in active} | _runtime
        short = []
        for kind, path, value in active:
            if len(value) < SHORT_VALUE_WARNING and (kind, path) not in _warned:
                _warned.add((kind, path))
                short.append((kind, path, sorted(_sources.get((kind, path, value), ()))))
        _dirty = False
    _warn_short(short)
    forms = sorted({form for value in values for form in variants(value)}, key=len, reverse=True)
    pattern = re.compile("|".join(re.escape(form) for form in forms)) if forms else None
    with _lock:
        _pattern = pattern
    return pattern


def _warn_short(short: list[tuple[str, Path, list[str]]]) -> None:
    """Warn once per (kind, field) about a short masked value; never names the value itself."""
    if not short or getattr(_emitting, "active", False):
        return
    _emitting.active = True  # the warning is itself formatted through the masker
    try:
        for kind, path, sources in short:
            _logger.warning(
                "[e7b2] secret masker: envelope %s (kind %s) field %s holds a value shorter than %d characters; "
                "it is masked wherever it appears. If the field is not secret, mark it "
                '"x-tap-secret": false in the kind\'s data schema (req-tap-cares-secrets-masker-6)',
                ", ".join(sources) or "(unnamed)",
                kind,
                ".".join(path) or "(root)",
                SHORT_VALUE_WARNING,
            )
    finally:
        _emitting.active = False


def mask(text: str) -> str:
    """`text` with every masked value, in every registered form, replaced by `MASK`."""
    if not text:
        return text
    pattern = _compiled()
    return pattern.sub(MASK, text) if pattern is not None else text


def safe_exception_text(exc: BaseException, extra: Iterable[Any] = ()) -> str:
    """``TypeName: message`` for storing on a record, scrubbed, with `extra` values masked too."""
    text = mask(f"{type(exc).__name__}: {exc}")
    for value in extra:
        for _, leaf in _leaves(value):
            for form in sorted(variants(leaf), key=len, reverse=True):
                text = text.replace(form, MASK)
    return text


class ScrubbingFormatter(logging.Formatter):
    """The `tap` log formatter: formats the record, traceback included, then masks the whole line."""

    def format(self, record: logging.LogRecord) -> str:
        return mask(super().format(record))


def _snapshot() -> tuple[set[tuple[str, Path, str]], set[str], dict[str, set[Path]]]:
    """The masker's registrations, for a test harness to put back after a test."""
    with _lock:
        return set(_registered), set(_runtime), {kind: set(paths) for kind, paths in _not_secret.items()}


def _restore(snapshot: tuple[set[tuple[str, Path, str]], set[str], dict[str, set[Path]]]) -> None:
    global _dirty
    registered, runtime, not_secret = snapshot
    with _lock:
        if (registered, runtime, not_secret) == (_registered, _runtime, _not_secret):
            return
        _registered.clear()
        _registered.update(registered)
        _runtime.clear()
        _runtime.update(runtime)
        _not_secret.clear()
        _not_secret.update({kind: set(paths) for kind, paths in not_secret.items()})
        _dirty = True


def _reset_for_testing() -> None:
    global _pattern, _dirty
    with _lock:
        _registered.clear()
        _runtime.clear()
        _not_secret.clear()
        _sources.clear()
        _warned.clear()
        _pattern = None
        _dirty = False
