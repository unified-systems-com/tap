"""What a CARES run task hands the task queue when it raises (req-tap-cares-secrets-masker-5, -10).

The queue records whatever escapes a task: steady_queue stores `str(exc)` in `FailedExecution.error`
and the worker keeps the exception itself, and both are written outside TAP's scrubbing log
formatter. A run's own failure paths already raise scrubbed exceptions from None, but an exception
that is not an `Exception` (a `KeyboardInterrupt`, a `SystemExit`, a `CancelledError`) is closed on
the run row with masked text and then propagates as itself, so its message, its notes, its
attributes, its chain and its traceback's frames would reach the queue as they were.

`at_queue_boundary` runs a task body and never hands on what escapes it (owner ruling 2026-12-05,
Q62a/Q62b). Whatever escapes, of any class, is replaced by a fresh exception of the same class, or
the nearest base class that can be built, constructed only from its scrubbed arguments: a string
argument scrubbed by the masker and the run's redact values, a number or None kept (so a
`SystemExit` keeps its integer code), anything else replaced by its scrubbed `repr`. A group's
children are replaced the same way. The fresh exception carries scrubbed notes and nothing else:
no traceback, no cause or context, no attribute (instance dict, `__slots__`, or built-in fields such
as `AttributeError.obj` or `OSError.filename`). A constructor can attach a traceback, a cause or a
context before it returns, so each copy, and each group child at every depth, has all three cleared
(through BaseException's own descriptors) and its context suppressed, and a copy in which any of them
is still set is withheld. That last check runs no code the copy's classes supplied, so a getter cannot
reattach a link once it has been read: a class that overrides how a traceback, a cause, a context or a
group's children are read (or `__getattribute__`) is withheld rather than asked. It is delivered with its
context cleared after the raise, so an exception the caller is handling is not attached to it
either, and the boundary's own frame holds neither the boundary nor the original when it raises.

When the copy cannot be made (a redact source that cannot be read, no class that builds clean) the
text is withheld under the nearest built-in class. An interrupt or a shutdown that arrives during
the scrub, from a constructor included, wins as a text-free copy of its own class. Nothing is
swallowed: a worker still sees an interrupt as an interrupt and a shutdown as a shutdown.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from typing import Any, NoReturn


class QueueBoundary:
    """The redact values a run task has learnt so far, read when something escapes it."""

    def __init__(self) -> None:
        self._sources: list[Callable[[], Iterable[Any]]] = []

    def watch(self, run: Any) -> None:
        """Mask with `run.report.redact_values`, read when the task raises (the report may be replaced)."""
        self._sources.append(lambda: run.report.redact_values)

    def redact(self, *values: Any) -> None:
        """Mask every string leaf of `values` as well."""
        self._sources.append(lambda: values)

    def extra(self) -> list[Any]:
        """Every value to mask. A source that cannot be read raises: the boundary then withholds the
        failure text rather than scrub it with a partial set of values (fail closed)."""
        out: list[Any] = []
        for source in self._sources:
            out.extend(source())
        return out


WITHHELD = "failure text withheld: it could not be scrubbed"

# Built-in exception fields that are not arguments and live outside the instance dict. A fresh copy
# is built from arguments alone, so they start empty; they are cleared again after construction in
# case a subclass's constructor set them.
_FIELDS = ("obj", "name", "name_from", "path", "filename", "filename2")


def _graph(exc: BaseException) -> Iterator[BaseException]:
    """Every exception reachable from `exc`: its cause and context, whether or not the context is
    suppressed (`raise ... from None` hides it from a traceback, not from the object), and a group's
    children, each once."""
    seen: set[int] = set()
    stack = [exc]
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        yield node
        for linked in (node.__cause__, node.__context__):
            if linked is not None:
                stack.append(linked)
        if isinstance(node, BaseExceptionGroup):
            stack.extend(node.exceptions)


class _Unrenderable(Exception):
    """A value whose repr raised: what holds it is then treated as holding a masked value."""


def _rendered_value(value: Any, out: list[str], seen: set[int]) -> None:
    """Append what `value` can print: strings as they are, containers item by item, anything else as
    its `repr`. Each container is entered once, so a cycle ends; there is no depth limit, because
    only containers are entered and an object's own `repr` decides how much of it shows."""
    if isinstance(value, str):
        out.append(value)
        return
    if isinstance(value, bytes):
        out.append(repr(value))
        return
    if isinstance(value, (dict, list, tuple, set, frozenset)):
        if id(value) in seen:
            return
        seen.add(id(value))
        items = [x for pair in value.items() for x in pair] if isinstance(value, dict) else list(value)
        for item in items:
            _rendered_value(item, out, seen)
        return
    try:
        out.append(repr(value))
    except Exception as failed:  # noqa: BLE001 - what cannot be rendered cannot be shown clean
        raise _Unrenderable(type(value).__name__) from failed


def _slots(node: BaseException) -> Iterator[str]:
    for cls in type(node).__mro__:
        declared = cls.__dict__.get("__slots__", ())
        for slot in (declared,) if isinstance(declared, str) else declared:
            if slot not in ("__dict__", "__weakref__"):
                yield slot


def _held(node: BaseException) -> Iterator[Any]:
    """Every value `node` holds besides its arguments and notes: its instance dict, its slots and the
    built-in fields that are not arguments."""
    for name, value in getattr(node, "__dict__", {}).items():
        if name != "__notes__":
            yield value
    for name in (*_slots(node), *_FIELDS):
        value = getattr(node, name, None)
        if value is not None:
            yield value


def _text(node: BaseException) -> str:
    """What can be printed or read off `node` alone: its class, message, arguments, notes and every
    value it holds (`exc.request = ...`, a slot, `AttributeError.obj`)."""
    notes = getattr(node, "__notes__", None) or []
    out = [f"{type(node).__name__}: {node}", repr(node.args), *(str(n) for n in notes)]
    seen: set[int] = set()
    for value in _held(node):
        _rendered_value(value, out, seen)
    return "\n".join(out)


def _graph_clean(exc: BaseException, values: list[Any]) -> bool:
    from tap.secret_masker import scrub_text

    for node in _graph(exc):
        try:
            text = _text(node)
        except Exception:  # noqa: BLE001 - a node that cannot be rendered cannot be shown clean
            return False
        if scrub_text(text, values) != text:
            return False
    return True


def _build(cls: type[BaseException], args: tuple[Any, ...]) -> BaseException | None:
    """`cls(*args)` with nothing held but its arguments, or None when the class cannot be built from
    them. Only an `Exception` is a failed build: an interrupt or a shutdown raised in the constructor
    propagates, and the boundary hands it on as a text-free copy of its class, so a stop signal is
    never turned into a fallback."""
    try:
        built = cls(*args)
    except Exception:  # noqa: BLE001 - a class that cannot be built from these arguments
        return None
    if not isinstance(built, BaseException):
        return None
    try:
        _strip(built)
    except Exception:  # noqa: BLE001 - what cannot be emptied is not handed on
        return None
    return built


#: BaseException's own descriptors for the traceback and the chain. Set and read through these, a
#: subclass that overrides one of the names (a property, a `__setattr__`) cannot keep a value in place
#: or hide one.
_LINKS = tuple(BaseException.__dict__[name] for name in ("__traceback__", "__cause__", "__context__"))
_SUPPRESS = BaseException.__dict__["__suppress_context__"]


def _unlink(node: BaseException) -> None:
    """Drop `node`'s traceback, cause and context, and suppress its context."""
    for link in _LINKS:
        link.__set__(node, None)
    _SUPPRESS.__set__(node, True)


_LINK_NAMES = ("__traceback__", "__cause__", "__context__")
#: The base descriptors the final check reads through, and the static lookups that find what a class
#: resolves a name to. Each is a C-level read: none runs code a subclass supplied.
_EXCEPTIONS = BaseExceptionGroup.__dict__["exceptions"]
_TYPE_MRO = type.__dict__["__mro__"]
_TYPE_DICT = type.__dict__["__dict__"]
_OBJECT_GETATTRIBUTE = object.__dict__["__getattribute__"]
_MISSING = object()


def _resolved(cls: type, name: str) -> Any:
    """What `cls` resolves `name` to on its MRO, found without running a metaclass or a descriptor."""
    for klass in _TYPE_MRO.__get__(cls):
        found = _TYPE_DICT.__get__(klass).get(name, _MISSING)
        if found is not _MISSING:
            return found
    return _MISSING


def _reads_through_base(cls: type) -> bool:
    """True when every way a reader can ask an instance of `cls` for its traceback, cause, context
    (or, for a group, its children) reaches BaseException's own descriptors: the class overrides none
    of those names and not `__getattribute__`. Only then is the descriptor read below the whole truth;
    a class that overrides any of them cannot be checked without running its code, and is withheld."""
    if _resolved(cls, "__getattribute__") is not _OBJECT_GETATTRIBUTE:
        return False
    if any(_resolved(cls, name) is not link for name, link in zip(_LINK_NAMES, _LINKS, strict=True)):
        return False
    return not issubclass(cls, BaseExceptionGroup) or _resolved(cls, "exceptions") is _EXCEPTIONS


def _bare(fresh: BaseException) -> bool:
    """True when no exception in `fresh` (a group's children at every depth included) holds a
    traceback, a cause or a context, and none belongs to a class that could answer a reader otherwise.

    This is the last check before the copy is handed on, and it runs no code the copy's classes
    supplied: every link and every child list is read through BaseException's and
    BaseExceptionGroup's own descriptors, and a class that overrides one of those names is refused
    rather than asked. So no getter can attach a link after its field was checked (a reattached
    traceback, on this node or on another), and what was checked is what a reader sees. Since every
    link must be empty, there is no chain to follow; only a group's children are visited."""
    seen: set[int] = set()
    stack = [fresh]
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        cls = type(node)
        if not _reads_through_base(cls):
            return False
        if any(link.__get__(node) is not None for link in _LINKS):
            return False
        if issubclass(cls, BaseExceptionGroup):
            stack.extend(_EXCEPTIONS.__get__(node))
    return True


def _strip(built: BaseException) -> None:
    """Empty everything `built` holds besides its arguments: a constructor may have set any of it,
    its traceback, cause and context included. A group's children were stripped when each was built,
    and are stripped again here, at every depth."""
    _unlink(built)
    if isinstance(built, BaseExceptionGroup):
        for child in built.exceptions:
            _strip_links_deep(child)
    if hasattr(built, "__dict__"):
        notes = built.__dict__.pop("__notes__", None)
        built.__dict__.clear()
        if notes is not None:
            built.__dict__["__notes__"] = notes
    for slot in _slots(built):
        if hasattr(built, slot):
            delattr(built, slot)
    for name in _FIELDS:
        if getattr(built, name, None) is not None:
            setattr(built, name, None)


def _strip_links_deep(node: BaseException) -> None:
    """Unlink `node` and, if it is a group, every child at every depth."""
    _unlink(node)
    if isinstance(node, BaseExceptionGroup):
        for child in node.exceptions:
            _strip_links_deep(child)


def _builtin_of(exc: BaseException, message: str) -> BaseException:
    """`exc`'s nearest built-in class, from `message`: a constructor TAP did not write is not called.
    A `SystemExit` keeps an integer code and gives no text."""
    if isinstance(exc, SystemExit) and (exc.code is None or isinstance(exc.code, int)):
        return SystemExit(exc.code)
    for cls in type(exc).__mro__:
        if (
            isinstance(cls, type)
            and issubclass(cls, BaseException)
            and cls.__module__ in ("builtins", "asyncio.exceptions")
        ):
            built = _build(cls, (message,))
            if built is not None:
                return built
    return BaseException(message)


def _withheld(exc: BaseException) -> BaseException:
    """`exc`'s nearest built-in class carrying no text of its own, for when its text could not be
    scrubbed. Never raises, and calls no constructor but a built-in one."""
    try:
        return _builtin_of(exc, WITHHELD)
    except BaseException:  # noqa: BLE001 - the last fallback must not fail
        return BaseException(WITHHELD)


def _arg(value: Any, values: list[Any]) -> Any:
    """One argument of the fresh copy: a string scrubbed, a number or None kept, anything else
    replaced by its scrubbed `repr`, so no object the original held is handed on."""
    from tap.secret_masker import scrub_text

    if isinstance(value, str):
        return scrub_text(value, values)
    if value is None or type(value) in (int, float, bool):
        return value
    return scrub_text(repr(value), values)


def _fresh_node(exc: BaseException, values: list[Any]) -> BaseException:
    """A fresh copy of `exc` alone: built from scrubbed arguments, holding nothing else, with
    scrubbed notes; a group's children are fresh copies too. Withheld when no class builds clean."""
    from tap.secret_masker import scrub_text

    def clean(built: BaseException) -> bool:
        try:
            text = _text(built)
        except Exception:  # noqa: BLE001 - a copy that cannot be rendered is not clean
            return False
        return scrub_text(text, values) == text

    fresh: BaseException | None = None
    if isinstance(exc, BaseExceptionGroup):
        children = [_fresh_node(child, values) for child in exc.exceptions]
        label = scrub_text(str(exc.message), values)
        built = _build(type(exc), (label, children))
        if built is None or not isinstance(built, BaseExceptionGroup) or not clean(built):
            # BaseExceptionGroup picks ExceptionGroup itself when every child is an Exception.
            built = BaseExceptionGroup(label, children)
        fresh = built
    else:
        args = tuple(_arg(a, values) for a in exc.args)
        message = scrub_text(str(exc), values)
        for cls in type(exc).__mro__:
            if not (isinstance(cls, type) and issubclass(cls, BaseException)):
                continue
            for candidate in (args, (message,)):
                built = _build(cls, candidate)
                if built is not None and clean(built):
                    fresh = built
                    break
            if fresh is not None:
                break
    if fresh is None:
        return _withheld(exc)
    # The group fallback above is built outside `_build`; every copy, and every child, is unlinked here.
    _strip_links_deep(fresh)
    for note in getattr(exc, "__notes__", None) or []:
        fresh.add_note(scrub_text(str(note), values))
    return fresh


def scrubbed_for_queue(exc: BaseException, extra: Iterable[Any] = ()) -> BaseException:
    """A fresh copy of `exc`, never `exc` itself (owner ruling 2026-12-05, Q62a/Q62b).

    Of `exc`'s own class, or the nearest base class that can be built, from scrubbed arguments
    only, with scrubbed notes and nothing else held: no traceback, no chain, no attribute. A group's
    children are fresh copies too. Withheld under the nearest built-in class when the copy is not
    clean, or when the copy or any child still holds a traceback, a cause or a context, or belongs to
    a class that overrides how those are read. The link check runs last, after every step that can run
    the copy's own code (its `__str__`, `__repr__` and getters, in the text check), and runs none itself.
    """
    values = list(extra)
    fresh = _fresh_node(exc, values)
    return fresh if _graph_clean(fresh, values) and _bare(fresh) else _withheld(exc)


def _deliver(fresh: BaseException) -> NoReturn:
    """Raise `fresh` with no context: an exception the caller is handling is attached as `__context__`
    by the raise, so it is cleared before the bare `raise`, which attaches nothing."""
    try:
        raise fresh
    except BaseException as delivered:  # noqa: BLE001 - re-raised at once, with its context cleared
        # Through BaseException's own descriptors, so a subclass's setter cannot refuse or divert them.
        _LINKS[1].__set__(delivered, None)
        _LINKS[2].__set__(delivered, None)
        _SUPPRESS.__set__(delivered, True)
        raise


def at_queue_boundary[T](body: Callable[[QueueBoundary], T]) -> T:
    """Run `body` with a fresh boundary; what escapes it reaches the queue as a fresh scrubbed copy.

    TAP-IMPLEMENTS: req-tap-cares-secrets-masker@33a98b549b17/0d758d32a980 (enforcement) — the one
        boundary every CARES run task raises through, masking the text the queue records whatever
        the exception's class.
    """
    boundary = QueueBoundary()
    try:
        return body(boundary)
    except BaseException as exc:  # noqa: BLE001 - never swallowed: replaced by its fresh copy
        fresh = _for_queue(exc, boundary)
        # This frame is in the traceback the worker keeps: it must not hold the boundary (whose
        # sources reach the run and its redact values) or the body once the copy is raised.
        del boundary, body
    # Raised outside the handler, so the original is neither the cause nor the context of what the
    # queue records; the handler's `exc` is already unbound here, so only `fresh` stays in this frame.
    _deliver(fresh)


def _for_queue(exc: BaseException, boundary: QueueBoundary) -> BaseException:
    """What the boundary hands on for `exc`: its fresh scrubbed copy, or a text-free copy."""
    try:
        return scrubbed_for_queue(exc, boundary.extra())
    except BaseException as failed:  # noqa: BLE001 - a failed scrub must not chain the original in
        # Its text is withheld. An interrupt or a shutdown that arrived during the scrub (a rebuilt
        # class's constructor included) wins, so the worker still stops; an ordinary failure of the
        # scrub keeps the original's class.
        return _withheld(exc if isinstance(failed, Exception) else failed)
