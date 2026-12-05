"""What a CARES run task hands the task queue when it raises (req-tap-cares-secrets-masker-5, -10).

The queue records whatever escapes a task: steady_queue stores `str(exc)` in `FailedExecution.error`
and the worker keeps the exception itself, and both are written outside TAP's scrubbing log
formatter. A run's own failure paths already raise scrubbed exceptions from None, but an exception
that is not an `Exception` (a `KeyboardInterrupt`, a `SystemExit`, a `CancelledError`) is closed on
the run row with masked text and then propagates as itself, so its message, its notes and its chain
would reach the queue as they were.

`at_queue_boundary` runs a task body and, when anything escapes it, looks at everything reachable
from it: its message, arguments, notes and attribute values, its cause and its context (suppressed
or not), and a group's children. When the masker or the run's redact values change none of it, the
exception is re-raised untouched. Otherwise an exception of the same class carrying the scrubbed
arguments and notes, and no attribute, is raised in its place, outside the handler and from None,
so the original is reachable from nowhere; the boundary's own frame drops the boundary first. The
class is kept exactly where it can be built from the scrubbed arguments, and otherwise the nearest
base class that can be, so a worker still sees an interrupt as an interrupt and a shutdown as a
shutdown. When the scrub cannot be done (a redact source that cannot be read, an ordinary error
from every constructor) the text is withheld instead, under the nearest built-in class. An
interrupt or a shutdown that arrives during the scrub, from a constructor included, wins as a
text-free copy of its own class. Nothing is swallowed.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from typing import Any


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
    """An attribute whose repr raised: the exception is then treated as holding a masked value."""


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


def _text(node: BaseException) -> str:
    """What can be printed or read off `node` alone: its class, message, arguments, notes and the
    values of its own attributes (`exc.request = ...`)."""
    notes = getattr(node, "__notes__", None) or []
    out = [f"{type(node).__name__}: {node}", repr(node.args), *(str(n) for n in notes)]
    seen: set[int] = set()
    for name, value in vars(node).items():
        if name != "__notes__":
            _rendered_value(value, out, seen)
    return "\n".join(out)


def _graph_clean(exc: BaseException, values: list[Any]) -> bool:
    from tap.secret_masker import scrub_text

    for node in _graph(exc):
        try:
            text = _text(node)
        except _Unrenderable:
            return False
        if scrub_text(text, values) != text:
            return False
    return True


def _build(cls: type[BaseException], args: tuple[Any, ...]) -> BaseException | None:
    """`cls(*args)`, or None when the class cannot be rebuilt from them. Only an `Exception` is a
    failed rebuild: an interrupt or a shutdown raised in the constructor propagates, and the boundary
    hands it on as a text-free copy of its class, so a stop signal is never turned into a fallback."""
    try:
        built = cls(*args)
    except Exception:  # noqa: BLE001 - a class that cannot be rebuilt from these arguments
        return None
    return built if isinstance(built, BaseException) else None


def _builtin_of(exc: BaseException, message: str) -> BaseException:
    """`exc`'s nearest built-in class, from `message`: a constructor TAP did not write is not called."""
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


def _twin(
    exc: BaseException, args: tuple[Any, ...], clean: Callable[[BaseException], bool], message: str
) -> BaseException:
    """`exc`'s class, or its nearest base that can be built, from `args`; from `message` alone where
    what `args` build is not `clean`."""
    for cls in type(exc).__mro__:
        if not (isinstance(cls, type) and issubclass(cls, BaseException)):
            continue
        built = _build(cls, args)
        if built is not None and not clean(built):
            built = _build(cls, (message,))
        if built is not None:
            return built
    return BaseException(message)  # unreachable: BaseException takes any single argument


def _withheld(exc: BaseException) -> BaseException:
    """`exc`'s nearest built-in class carrying no text of its own, for when its text could not be
    scrubbed. Never raises, and calls no constructor but a built-in one."""
    try:
        return _builtin_of(exc, WITHHELD)
    except BaseException:  # noqa: BLE001 - the last fallback must not fail
        return BaseException(WITHHELD)


def _scrubbed_node(exc: BaseException, values: list[Any]) -> BaseException:
    """A twin of `exc` alone, with no chain: scrubbed message, arguments and notes, and for a group,
    scrubbed twins of its children."""
    from tap.secret_masker import scrub_text

    message = scrub_text(str(exc), values)
    if isinstance(exc, BaseExceptionGroup):
        children = [_scrubbed_node(child, values) for child in exc.exceptions]
        label = scrub_text(exc.message, values)
        built = _build(type(exc), (label, children))
        if built is None or not isinstance(built, BaseExceptionGroup):
            # BaseExceptionGroup picks ExceptionGroup itself when every child is an Exception.
            built = BaseExceptionGroup(label, children)
        clean: BaseException = built
    else:

        def node_clean(built: BaseException) -> bool:
            text = _text(built)
            return scrub_text(text, values) == text

        args = tuple(scrub_text(a, values) if isinstance(a, str) else a for a in exc.args)
        clean = _twin(exc, args, node_clean, message)
    for note in getattr(exc, "__notes__", None) or []:
        clean.add_note(scrub_text(str(note), values))
    return clean


def scrubbed_for_queue(exc: BaseException, extra: Iterable[Any] = ()) -> BaseException:
    """`exc` itself only when nothing reachable from it is masked, else a scrubbed twin.

    Reachable is the whole exception graph: cause, context (suppressed or not) and a group's
    children, so the original is never handed on while it still holds a masked value anywhere. The
    twin is of `exc`'s own class, or the nearest base class that can be built, with every string
    argument scrubbed (a non-string argument, such as a `SystemExit` code, is kept as it is) and
    scrubbed notes; a group's children are twinned the same way. It carries no chain. When a kept
    argument still renders a masked value, the twin carries the scrubbed message as its one argument
    instead, and when the twin itself is not clean, its text is withheld.
    """
    values = list(extra)
    if _graph_clean(exc, values):
        return exc
    clean = _scrubbed_node(exc, values)
    return clean if _graph_clean(clean, values) else _withheld(exc)


def at_queue_boundary[T](body: Callable[[QueueBoundary], T]) -> T:
    """Run `body` with a fresh boundary; what escapes it reaches the queue scrubbed, as its own class.

    TAP-IMPLEMENTS: req-tap-cares-secrets-masker@d5c4022af22a/0de7fd21a03a (enforcement) — the one
        boundary every CARES run task raises through, masking the text the queue records whatever
        the exception's class.
    """
    boundary = QueueBoundary()
    try:
        return body(boundary)
    except BaseException as exc:  # noqa: BLE001 - never swallowed: re-raised as itself or as its scrubbed twin
        clean = _for_queue(exc, boundary)
        # This frame is in the traceback the worker keeps: it must not hold the boundary (whose
        # sources reach the run and its redact values) or the body once the exception leaves.
        del boundary, body
        if clean is exc:
            raise
    # Raised outside the handler, so the original is neither the cause nor the context of what the
    # queue records; the handler's `exc` is already unbound here, so only `clean` stays in this frame.
    raise clean.with_traceback(None) from None


def _for_queue(exc: BaseException, boundary: QueueBoundary) -> BaseException:
    """What the boundary hands on for `exc`: itself, its scrubbed twin, or a text-free copy."""
    try:
        return scrubbed_for_queue(exc, boundary.extra())
    except BaseException as failed:  # noqa: BLE001 - a failed scrub must not chain the original in
        # Its text is withheld. An interrupt or a shutdown that arrived during the scrub (a rebuilt
        # class's constructor included) wins, so the worker still stops; an ordinary failure of the
        # scrub keeps the original's class.
        return _withheld(exc if isinstance(failed, Exception) else failed)
