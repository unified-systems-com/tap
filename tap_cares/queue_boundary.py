"""What a CARES run task hands the task queue when it raises (req-tap-cares-secrets-masker-5, -10).

The queue records whatever escapes a task: steady_queue stores `str(exc)` in `FailedExecution.error`
and the worker keeps the exception itself, and both are written outside TAP's scrubbing log
formatter. A run's own failure paths already raise scrubbed exceptions from None, but an exception
that is not an `Exception` (a `KeyboardInterrupt`, a `SystemExit`, a `CancelledError`) is closed on
the run row with masked text and then propagates as itself, so its message, its notes and its chain
would reach the queue as they were.

`at_queue_boundary` runs a task body and, when anything escapes it whose text the masker or the
run's redact values change, raises in its place an exception of the same class carrying the
scrubbed text instead, outside the handler and from None so the original is chained in nowhere.
The class is kept exactly where it can be built from the scrubbed arguments, and otherwise the
nearest base class that can be, so a worker still sees an interrupt as an interrupt and a shutdown
as a shutdown. An exception with nothing to mask is re-raised untouched. Nothing is swallowed.
"""

from __future__ import annotations

import traceback
from collections.abc import Callable, Iterable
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


def _rendered(exc: BaseException) -> str:
    """Everything a worker or a log would print for `exc`: its message, notes and chain."""
    return "".join(traceback.format_exception(exc))


def _build(cls: type[BaseException], args: tuple[Any, ...]) -> BaseException | None:
    try:
        built = cls(*args)
    except Exception:  # noqa: BLE001 - a class that cannot be rebuilt from these arguments
        return None
    return built if isinstance(built, BaseException) else None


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
    """`exc`'s class carrying no text of its own, for when its text could not be scrubbed."""
    message = "failure text withheld: it could not be scrubbed"
    return _twin(exc, (message,), lambda built: True, message)


def scrubbed_for_queue(exc: BaseException, extra: Iterable[Any] = ()) -> BaseException:
    """`exc` itself when nothing in what would be printed for it is masked, else a scrubbed twin.

    The twin is of `exc`'s own class, or the nearest base class that can be built, with every string
    argument scrubbed (a non-string argument, such as a `SystemExit` code, is kept as it is), and
    scrubbed notes. When a kept argument still renders a masked value, the twin carries the scrubbed
    text of the whole message as its one argument instead.
    """
    from tap.secret_masker import scrub_text

    values = list(extra)
    rendered = _rendered(exc)
    if scrub_text(rendered, values) == rendered:
        return exc
    message = scrub_text(str(exc), values)
    args = tuple(scrub_text(a, values) if isinstance(a, str) else a for a in exc.args)
    clean = _twin(exc, args, lambda built: scrub_text(str(built), values) == str(built), message)
    notes = getattr(exc, "__notes__", None)
    if notes:
        for note in notes:
            clean.add_note(scrub_text(str(note), values))
    return clean


def at_queue_boundary[T](body: Callable[[QueueBoundary], T]) -> T:
    """Run `body` with a fresh boundary; what escapes it reaches the queue scrubbed, as its own class.

    TAP-IMPLEMENTS: req-tap-cares-secrets-masker@c9d190fc9f1c/6f0d7e798c5d (enforcement) — the one
        boundary every CARES run task raises through, masking the text the queue records whatever
        the exception's class.
    """
    boundary = QueueBoundary()
    clean: BaseException | None = None
    try:
        return body(boundary)
    except BaseException as exc:  # noqa: BLE001 - never swallowed: re-raised as itself or as its scrubbed twin
        try:
            clean = scrubbed_for_queue(exc, boundary.extra())
        except Exception:  # noqa: BLE001 - a failed scrub must not chain the original in; withhold its text
            clean = _withheld(exc)
        if clean is exc:
            raise
    # Raised outside the handler, so the original is neither the cause nor the context of what the
    # queue records.
    raise clean from None
