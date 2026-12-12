"""A process-wide masker for secret values: every log line TAP writes is scrubbed of them.

Implements `req-tap-cares-secrets-masker` (tap_cares/specs/spec-tap-cares-secrets.md § Secret
Masker). Prior art: Airflow's secrets masker, which registers each credential when it is fetched
and filters log records against one compiled pattern, and the GitHub Actions runner's masker,
whose encoders and per-line registration this one follows. It differs from Airflow's in these
ways, each for a leak that design lets through:

- Every record is masked as it is made (`install_record_masking`, a log-record factory): its
  message with its arguments, its traceback with the whole `__cause__` / `__context__` chain, and
  its stack, so every handler writes it masked, whenever the handler was attached and whatever its
  formatter. A record that cannot be formatted is written as its masked parts instead of reaching
  `Handler.handleError`, which prints the raw message and arguments. The console handler's
  `ScrubbingFormatter` masks the FINISHED line again, a second layer.
- It registers each value in the forms a library is likely to print it in: URL-encoded,
  JSON-escaped, `repr`-escaped, base64, hex, base64 of a `user:password` pair, and, for a value of
  `SHORT_VALUE_WARNING` characters or more, its base64 encoding starting one or two bytes into a
  block (how a password inside ``base64(user:password)`` is encoded for a user this masker does not
  know). Each line of a multi-line value is registered on its own.
- A value is masked unless its kind's data schema says, explicitly, that the field is not
  secret (``"x-tap-secret": false`` on the property). There is no list of "sensitive-looking" key
  names: a token under an unusual key is still masked, and a host or a scheme the envelope keeps
  for its liveness check stays readable only because its kind says so.
- Beside the registered values, it masks by pattern the issuer-prefixed credential shapes of
  `tap.credential_patterns` (and a whole PEM private-key block), so a credential minted at run time
  that no one passed to `mask_value` is still covered when its shape is self-identifying.
- Overlapping matches are merged before replacing, so two secrets sharing text leave no tail.
- Each mask names what it hid, never the value: ``***REDACTED(kind.field)***`` for a registered
  value, ``***REDACTED(runtime)***`` for one passed to `mask_value`, the pattern's name for a shape.

What it does not cover, by design: a value transformed before it is printed (hashed, signed,
truncated, split other than by line), a minted credential with no issuer prefix that no one passed
to `mask_value`, a non-string secret (only strings are registered), and output that bypasses
logging (`print`, `sys.stdout`). An uncaught exception's traceback is scrubbed by
`install_excepthooks`. The `manage-secret` skill checks a new secret kind against this list and
escalates a format it does not cover.

Records and other persisted text do not pass through a formatter; `mask(text)` is the same scrub
for a caller that stores exception text (the run records do, through `safe_exception_text`).
"""

from __future__ import annotations

import base64
import json
import logging
import re
import sys
import threading
import traceback
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import quote, quote_plus

from tap.credential_patterns import CREDENTIAL_PATTERNS

#: The bare mask, for a value masked with no label (a caller's `extra` value).
MASK: Final[str] = "***REDACTED***"


def masked(label: str) -> str:
    """The text a masked value is replaced by: what it was (a kind and field, never the value)."""
    return f"***REDACTED({label})***" if label else MASK


#: A registered value shorter than this is still masked, but warned about once, naming its envelope
#: and field and never the value (owner ruling 2026-11-28, cares-config Q14). A short value is most
#: likely a setting its kind has not marked ``"x-tap-secret": false`` (a region, a flag), and masking
#: it rewrites that text in every log line and record. The warning makes that visible; it never
#: unmasks anything, so a short real secret stays covered. The same length gates the forms derived
#: from a value rather than equal to it, a shifted base64 fragment and one line of several (owner
#: ruling 2026-11-28, cares-config Q15b): a shorter fragment would mask noise everywhere.
SHORT_VALUE_WARNING: Final[int] = 8

#: The JSON Schema keyword a secret kind's data schema sets to ``false`` on a property whose value
#: is not secret (a host, a scheme, a TLS flag kept for the liveness check).
NOT_SECRET_KEYWORD: Final[str] = "x-tap-secret"

RUNTIME_LABEL: Final[str] = "runtime"

# Key names that mark the user half of a `user:password` pair (HTTP Basic, client credentials). The
# pair's whole base64 form masks the header completely; for a user under any other key, the
# shifted base64 forms of the password still mask all but the bytes that share a block with the
# user's.
_USER_KEYS: Final[frozenset[str]] = frozenset(
    {"user", "username", "user_name", "login", "client_id", "access_key_id", "aws_access_key_id", "account"}
)

# A PEM private key, armor and body, in any form a log prints it: with real newlines, or escaped in
# a repr or JSON. Without its END line (a truncated print), the header and what follows on the line.
_PEM_BLOCK = re.compile(
    r"-----BEGIN (?:[A-Z][A-Z ]* )?PRIVATE KEY-----"
    r"(?:[\s\S]*?-----END (?:[A-Z][A-Z ]* )?PRIVATE KEY-----|[A-Za-z0-9+/=\s\\]*)"
)
# The PEM armor lines of a multi-line value are not secret on their own; its other lines are.
_PEM_ARMOR = re.compile(r"^-----(?:BEGIN|END) [A-Z0-9 ]+-----$")
_SHAPES: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("private-key-block", _PEM_BLOCK),
    *((p.name, p.regex) for p in CREDENTIAL_PATTERNS if p.name != "private-key-block"),
)

Path = tuple[str, ...]

_lock = threading.Lock()
# Held while one thread compiles; a reader that finds the pattern stale waits on it.
_compile_lock = threading.RLock()
# (kind, path within data, value) for every string leaf of every envelope registered.
_registered: set[tuple[str, Path, str]] = set()
# Values passed to `mask_value` (minted at run time): always masked.
_runtime: set[str] = set()
# (kind, "user:secret") pairs, for the base64 form of HTTP Basic.
_pairs_registered: set[tuple[str, str]] = set()
# kind -> paths its data schema marks not secret.
_not_secret: dict[str, set[Path]] = {}
# (kind, path, value) -> the envelopes ("scope:key") that registered it, for the short-value warning.
_sources: dict[tuple[str, Path, str], set[str]] = {}
# (kind, path) pairs already warned about.
_warned: set[tuple[str, Path]] = set()
# Bumped by every change to what is masked; the compiled state records the generation it was built from.
_generation = 0


@dataclass(frozen=True)
class _Compiled:
    generation: int
    pattern: re.Pattern[str] | None
    labels: Mapping[str, str]


_state = _Compiled(0, None, {})
_logger = logging.getLogger(__name__)
_emitting = threading.local()


def _changed() -> None:
    """Record, under `_lock`, that what is masked has changed."""
    global _generation
    _generation += 1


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
    leaves = set(_leaves(data))
    pairs = {(kind, f"{user}:{secret}") for user, secret in _pairs(data)}
    with _lock:
        before = len(_registered), len(_pairs_registered)
        for path, value in leaves:
            _registered.add((kind, path, value))
            if source:
                _sources.setdefault((kind, path, value), set()).add(source)
        _pairs_registered.update(pairs)
        if (len(_registered), len(_pairs_registered)) != before:
            _changed()


def mask_value(value: str) -> None:
    """Mask `value` from here on: for a credential a plugin mints at run time (a session token).

    It stays masked for the life of the process (owner ruling 2026-11-28, cares-config Q15f: keep
    minted tokens registered until their counts are measured; retiring one trades a leak for speed).
    """
    if not isinstance(value, str) or not value:
        return
    with _lock:
        if value not in _runtime:
            _runtime.add(value)
            _changed()


def declare_kind_schema(kind: str, schema: Mapping[str, Any] | None) -> None:
    """Record which fields of `kind`'s data its schema marks ``"x-tap-secret": false``.

    Several components may declare the same kind. A field stays readable only while EVERY
    schema declared for the kind marks it not secret: the set is the intersection, so one
    component's schema can never unmask a field another component treats as secret (tap#1782).
    ``None`` (no schema) says nothing about fields and changes nothing; an empty mapping is an
    explicit schema that marks no field readable, so it empties the readable set.
    """
    if schema is None:
        return
    paths = set(_not_secret_paths(schema))
    with _lock:
        current = _not_secret.get(kind)
        if current is None:
            _not_secret[kind] = paths
            if paths:
                _changed()
        elif not current <= paths:
            current &= paths
            _changed()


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


def _shifted_base64(value: str) -> set[str]:
    """The block-aligned middle of `value`'s base64 encoding when it starts 0, 1 or 2 bytes into a block.

    In ``base64(prefix + value)`` the characters of every block holding only `value`'s bytes are
    the same whatever the prefix, for a prefix of the same length mod 3: this is that run, with
    the first block (shared with the prefix) and a partial last block (shared with what follows)
    dropped. A value shorter than `SHORT_VALUE_WARNING` gets none: its fragment is too short to
    mask without masking noise.
    """
    raw = value.encode()
    if len(value) < SHORT_VALUE_WARNING:
        return set()
    forms: set[str] = set()
    for encode in (base64.b64encode, base64.urlsafe_b64encode):
        for shift in (0, 1, 2):
            encoded = encode(b"\0" * shift + raw).decode()
            start = 4 if shift else 0
            end = len(encoded) if (shift + len(raw)) % 3 == 0 else len(encoded) - 4
            if end > start:
                forms.add(encoded[start:end])
    return forms


def variants(value: str) -> set[str]:
    """The forms `value` is likely printed in: itself, URL-, JSON- and repr-escaped, base64, hex."""
    forms = {
        value,
        quote(value, safe=""),
        quote_plus(value),
        json.dumps(value)[1:-1],
        json.dumps(value, ensure_ascii=False)[1:-1],
        repr(value)[1:-1],
        base64.b64encode(value.encode()).decode(),
        base64.urlsafe_b64encode(value.encode()).decode(),
        # Hex, as a library's debug dump prints bytes: contiguous, and as space-separated byte pairs
        # (pyasn1's hexdump, which also breaks a line every 16 bytes; a value split there is not
        # matched).
        value.encode().hex(),
        value.encode().hex().upper(),
        " ".join(f"{byte:02X}" for byte in value.encode()),
        " ".join(f"{byte:02x}" for byte in value.encode()),
    }
    forms |= {form.rstrip("=") for form in forms if form.endswith("=")}
    forms |= _shifted_base64(value)
    return {form for form in forms if form}


def _lines(value: str) -> set[str]:
    """Each line of a multi-line value worth masking on its own: not PEM armor, not short."""
    if "\n" not in value:
        return set()
    lines = {line.strip() for line in value.splitlines()}
    return {line for line in lines if len(line) >= SHORT_VALUE_WARNING and not _PEM_ARMOR.match(line)}


def masked_values() -> set[str]:
    """Every value currently masked, before variants: registered leaves not marked, plus runtime ones."""
    with _lock:
        return {value for kind, path, value in _registered if path not in _not_secret.get(kind, ())} | set(_runtime)


def _label(kind: str, path: Path) -> str:
    return f"{kind}.{'.'.join(path)}" if path else kind


def _compiled() -> _Compiled:
    """The pattern for what is masked now, compiled again if anything changed since the last compile.

    A caller that finds it stale waits for whichever thread is compiling, then compiles again if
    that compile started before the change: a value registered before `mask` is called is always
    in the pattern it uses, and an older compile finishing late never replaces a newer one.
    """
    global _state
    state = _state
    if state.generation == _generation:
        return state
    short: list[tuple[str, Path, list[str]]] = []
    with _compile_lock:
        with _lock:
            if _state.generation == _generation:
                return _state
            generation = _generation
            active = [(k, p, v) for k, p, v in _registered if p not in _not_secret.get(k, ())]
            runtime = set(_runtime)
            pairs = set(_pairs_registered)
            for kind, path, value in active:
                if len(value) < SHORT_VALUE_WARNING and (kind, path) not in _warned:
                    _warned.add((kind, path))
                    short.append((kind, path, sorted(_sources.get((kind, path, value), ()))))
        labelled: dict[str, set[str]] = {}

        def add(value: str, label: str) -> None:
            for form in variants(value):
                labelled.setdefault(form, set()).add(label)

        for kind, path, value in active:
            label = _label(kind, path)
            add(value, label)
            for line in _lines(value):
                add(line, label)
        for value in runtime:
            add(value, RUNTIME_LABEL)
            for line in _lines(value):
                add(line, RUNTIME_LABEL)
        for kind, pair in pairs:
            add(pair, f"{kind}.user:password")
        labels = {form: ",".join(sorted(names)) for form, names in labelled.items()}
        forms = sorted(labels, key=len, reverse=True)
        # A lookahead finds a match starting at every position, so overlapping matches are all seen.
        pattern = re.compile("(?=(" + "|".join(re.escape(form) for form in forms) + "))") if forms else None
        compiled = _Compiled(generation, pattern, labels)
        with _lock:
            if compiled.generation > _state.generation:
                _state = compiled
            result = _state
    _warn_short(short)
    return result


def _warn_short(short: list[tuple[str, Path, list[str]]]) -> None:
    """Warn once per (kind, field) about a short masked value; never names the value itself."""
    if not short or getattr(_emitting, "active", False):
        return
    _emitting.active = True  # the warning is itself formatted through the masker
    try:
        for kind, path, sources in short:
            _logger.warning(  # nosemgrep — names an envelope, kind and field; never the value (masker-6)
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


def _spans(text: str, state: _Compiled) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    if state.pattern is not None:
        for match in state.pattern.finditer(text):
            form = match.group(1)
            spans.append((match.start(), match.start() + len(form), state.labels[form]))
    for name, shape in _SHAPES:
        for match in shape.finditer(text):
            spans.append((match.start(), match.end(), name))
    return spans


def _replace(text: str, spans: list[tuple[int, int, str]]) -> str:
    """`text` with each run of overlapping spans replaced by one mask, named by the spans that extend it."""
    if not spans:
        return text
    spans.sort(key=lambda span: (span[0], -span[1]))  # the longest of those starting together first
    out: list[str] = []
    cursor = 0
    start, end, names = spans[0][0], spans[0][1], [spans[0][2]]
    for s, e, name in spans[1:]:
        if s < end:
            # A match inside the run so far adds nothing to the mask: the run already hides it.
            if e > end and name not in names:
                names.append(name)
            end = max(end, e)
            continue
        out += [text[cursor:start], masked("+".join(names))]
        cursor, start, end, names = end, s, e, [name]
    out += [text[cursor:start], masked("+".join(names)), text[end:]]
    return "".join(out)


def mask(text: str) -> str:
    """`text` with every masked value, in every registered form, and every credential shape masked."""
    if not text:
        return text
    return _replace(text, _spans(text, _compiled()))


def safe_exception_text(exc: BaseException, extra: Iterable[Any] = ()) -> str:
    """``TypeName: message`` for storing on a record, scrubbed, with `extra` values masked too."""
    return scrub_text(f"{type(exc).__name__}: {exc}", extra)


def scrub_text(text: str, extra: Iterable[Any] = ()) -> str:
    """`text` masked by the process masker, with every string leaf of `extra` masked too, in every form."""
    text = mask(text)
    for value in extra:
        for _, leaf in _leaves(value):
            for form in sorted(variants(leaf), key=len, reverse=True):
                text = text.replace(form, MASK)
    return text


class ScrubbingFormatter(logging.Formatter):
    """The `tap` log formatter: formats the record, traceback included, then masks the whole line.

    A record whose message cannot be formatted (its arguments do not match its format string) is
    written as its scrubbed parts instead of raising: the raise would reach `Handler.handleError`,
    which prints the raw message and arguments to stderr.
    """

    def format(self, record: logging.LogRecord) -> str:
        try:
            return mask(super().format(record))
        except Exception as exc:  # noqa: BLE001 - any formatting failure, reported scrubbed
            try:
                return mask(
                    f"[unformattable log record] {record.name} {record.levelname} "
                    f"{record.pathname}:{record.lineno} msg={record.msg!r} args={record.args!r} "
                    f"error={type(exc).__name__}"
                )
            except Exception:  # noqa: BLE001 - the masker failed: write only the logger and location
                return _masker_failed(record)


def _masker_failed(record: logging.LogRecord) -> str:
    return f"[log record not written: the masker failed] {record.name} {record.pathname}:{record.lineno}"


_in_masker = threading.local()


def _masked(text: str) -> str:
    """`mask(text)`, marked as running, so a line the masker itself logs is not masked again."""
    _in_masker.active = True
    try:
        return mask(text)
    finally:
        _in_masker.active = False


def _mask_record(record: logging.LogRecord) -> None:
    """Mask `record` in place: its message with its arguments, its traceback and its stack.

    A record with nothing to mask is left exactly as it was, its arguments and exception included.
    One whose message holds a secret carries its masked message from then on, its arguments folded
    in. One whose traceback holds a secret carries the masked traceback in `exc_text`, which
    `logging.Formatter` prints, and no `exc_info`, so no handler can format the raw exception.

    Outside its reach: attributes `extra=` adds (Logger.makeRecord sets them after the factory
    returns) and a record built directly with `logging.LogRecord` or `logging.makeLogRecord`.
    TAP's own handlers mask the finished line too (`ScrubbingFormatter`), which covers both there.
    """
    try:
        message = record.getMessage()
    except Exception as exc:  # noqa: BLE001 - its arguments do not fit its format; write its parts
        record.msg = _masked(
            f"[unformattable log record] msg={record.msg!r} args={record.args!r} error={type(exc).__name__}"
        )
        record.args = ()
    else:
        masked_message = _masked(message)
        # An argument the message never prints (a mapping argument with no placeholder for it) can
        # still be serialized whole by a structured formatter, so the arguments are checked too.
        args_text = repr(record.args) if record.args else ""
        if masked_message != message or _masked(args_text) != args_text:
            record.msg = masked_message
            record.args = ()
    if record.exc_info and not record.exc_text:
        raw = logging.Formatter().formatException(record.exc_info)
        masked_traceback = _masked(raw)
        if masked_traceback != raw:
            # The masked traceback replaces the exception itself: a handler that formats exc_info
            # on its own, instead of printing exc_text as logging.Formatter does, gets nothing raw.
            record.exc_text = masked_traceback
            record.exc_info = None
    if record.stack_info:
        record.stack_info = _masked(record.stack_info)


def _masking_factory(base: Callable[..., logging.LogRecord]) -> Callable[..., logging.LogRecord]:
    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = base(*args, **kwargs)
        if getattr(_in_masker, "active", False):
            # A line the masker logs while masking (a short value's warning): it names a kind and
            # field, never a value. Only that is let through; a record logged from an argument's
            # __str__ or __repr__ while the message is formatted is masked like any other.
            return record
        try:
            _mask_record(record)
        except Exception:  # noqa: BLE001 - logging must never fail; only the logger and location are written
            record.msg = _masker_failed(record)
            record.args = ()
            record.exc_info = None
            record.exc_text = None
            record.stack_info = None
        return record

    factory.tap_masking = True  # type: ignore[attr-defined]
    return factory


def install_record_masking() -> None:
    """Mask every log record as it is made, so every handler writes it masked (req-tap-cares-secrets-masker-7).

    One record factory covers every handler, whenever it was attached and whatever its formatter,
    so no handler has to be found and given a scrubbing formatter. Idempotent. Called by Django
    settings and by each settings-free entry point (`tap.logging.configure_script_logging`).
    """
    current = logging.getLogRecordFactory()
    if not getattr(current, "tap_masking", False):
        logging.setLogRecordFactory(_masking_factory(current))


def _write_scrubbed_traceback(exc_type: type[BaseException], exc: BaseException, tb: Any, header: str = "") -> None:
    text = header + "".join(traceback.format_exception(exc_type, exc, tb))
    try:
        sys.stderr.write(mask(text))
    except Exception:  # noqa: BLE001 - an excepthook must not raise; the type alone is safe to write
        sys.stderr.write(f"{header}{exc_type.__name__} (traceback not printed: the masker failed)\n")


def _excepthook(exc_type: type[BaseException], exc: BaseException, tb: Any) -> None:
    _write_scrubbed_traceback(exc_type, exc, tb)


def _thread_excepthook(args: threading.ExceptHookArgs) -> None:
    if args.exc_type is SystemExit:
        return
    name = args.thread.name if args.thread is not None else "<unknown>"
    exc = args.exc_value if args.exc_value is not None else args.exc_type()
    _write_scrubbed_traceback(args.exc_type, exc, args.exc_traceback, f"Exception in thread {name}:\n")


def install_excepthooks() -> None:
    """Print an uncaught exception's traceback, in the main thread or any other, scrubbed.

    The interpreter's own hooks print it raw, so a credential in an uncaught exception's message or
    its chain would reach stderr. Called by Django settings and by each settings-free entry point.
    """
    sys.excepthook = _excepthook
    threading.excepthook = _thread_excepthook


def _snapshot() -> tuple[set[tuple[str, Path, str]], set[str], set[tuple[str, str]], dict[str, set[Path]]]:
    """The masker's registrations, for a test harness to put back after a test."""
    with _lock:
        return (
            set(_registered),
            set(_runtime),
            set(_pairs_registered),
            {kind: set(paths) for kind, paths in _not_secret.items()},
        )


def _restore(
    snapshot: tuple[set[tuple[str, Path, str]], set[str], set[tuple[str, str]], dict[str, set[Path]]],
) -> None:
    registered, runtime, pairs, not_secret = snapshot
    with _lock:
        if (registered, runtime, pairs, not_secret) == (_registered, _runtime, _pairs_registered, _not_secret):
            return
        _registered.clear()
        _registered.update(registered)
        _runtime.clear()
        _runtime.update(runtime)
        _pairs_registered.clear()
        _pairs_registered.update(pairs)
        _not_secret.clear()
        _not_secret.update({kind: set(paths) for kind, paths in not_secret.items()})
        _changed()


def _reset_for_testing() -> None:
    with _lock:
        _registered.clear()
        _runtime.clear()
        _pairs_registered.clear()
        _not_secret.clear()
        _sources.clear()
        _warned.clear()
        _changed()
