"""What a CARES run task hands the task queue when it raises (req-tap-cares-secrets-masker-10).

The end-to-end cases, through the real task bodies and the queue rows a worker leaves, are in
`test_scheduler_fault_matrix.py` (I11). These pin the boundary itself: the class that reaches the
worker, the run's redact values reaching the scrub, and an exception with nothing to mask left as it is.
"""

from __future__ import annotations

import asyncio
import traceback
from typing import Any

import pytest

from tap_cares.queue_boundary import QueueBoundary, at_queue_boundary, scrubbed_for_queue

# Known only to the run's redact values: never registered with the process masker.
_LEAK_CANARY = "canary-3be81f0a9c52-must-not-escape"


class _Handle:
    """Stands in for a `RunHandle`: the boundary reads `report.redact_values` when the task raises."""

    def __init__(self, values: list[Any]) -> None:
        self.report = type("Report", (), {"redact_values": values})()


def _raise_in_task(exc: BaseException, *, watch: bool = True) -> BaseException:
    def body(boundary: QueueBoundary) -> None:
        if watch:
            boundary.watch(_Handle([{"token": _LEAK_CANARY}]))
        raise exc

    with pytest.raises(BaseException) as caught:
        at_queue_boundary(body)
    return caught.value


def _printed(exc: BaseException) -> str:
    return "".join(traceback.format_exception(exc))


@pytest.mark.parametrize("exc_class", [KeyboardInterrupt, SystemExit, asyncio.CancelledError, GeneratorExit])
def test_non_exception_keeps_its_class_and_loses_the_value(exc_class: type[BaseException]) -> None:
    """The worker still sees an interrupt, a shutdown or a cancellation as itself, scrubbed."""
    raised = _raise_in_task(exc_class(f"stopped while holding {_LEAK_CANARY}"))
    assert type(raised) is exc_class
    assert str(raised).startswith("stopped while holding ")
    assert _LEAK_CANARY not in str(raised) and _LEAK_CANARY not in _printed(raised)
    assert raised.__cause__ is None and raised.__context__ is None and raised.__suppress_context__


def test_ordinary_exception_is_scrubbed_too() -> None:
    raised = _raise_in_task(RuntimeError(f"bad credential {_LEAK_CANARY}"))
    assert type(raised) is RuntimeError
    assert _LEAK_CANARY not in _printed(raised)


def test_nothing_to_mask_reraises_the_original() -> None:
    """An integer exit code, or any exception with nothing masked, reaches the worker untouched."""
    original = SystemExit(3)
    raised = _raise_in_task(original)
    assert raised is original and raised.code == 3
    interrupt = KeyboardInterrupt()
    assert _raise_in_task(interrupt) is interrupt


def test_exit_code_kept_when_only_another_argument_is_masked() -> None:
    raised = scrubbed_for_queue(SystemExit(2, f"holding {_LEAK_CANARY}"), [_LEAK_CANARY])
    assert type(raised) is SystemExit
    assert raised.args[0] == 2 and _LEAK_CANARY not in _printed(raised)


def test_value_only_in_the_chain_is_dropped() -> None:
    """A clean message whose cause echoes the value: the twin carries no chain at all."""

    def body(boundary: QueueBoundary) -> None:
        boundary.redact({"token": _LEAK_CANARY})
        try:
            raise ValueError(f"inner {_LEAK_CANARY}")
        except ValueError as inner:
            raise KeyboardInterrupt("stopped") from inner

    with pytest.raises(KeyboardInterrupt) as caught:
        at_queue_boundary(body)
    assert str(caught.value) == "stopped"
    assert _LEAK_CANARY not in _printed(caught.value)


def test_notes_are_scrubbed() -> None:
    exc = KeyboardInterrupt("stopped")
    exc.add_note(f"while sending with {_LEAK_CANARY}")
    raised = _raise_in_task(exc)
    assert type(raised) is KeyboardInterrupt and raised.__notes__
    assert _LEAK_CANARY not in _printed(raised)


def test_class_that_cannot_be_rebuilt_falls_back_to_its_nearest_base() -> None:
    class Stopped(KeyboardInterrupt):
        def __init__(self, where: str, why: int) -> None:
            super().__init__(f"{where}: {why}")

    raised = scrubbed_for_queue(Stopped(f"holding {_LEAK_CANARY}", 7), [_LEAK_CANARY])
    assert isinstance(raised, KeyboardInterrupt)
    assert _LEAK_CANARY not in _printed(raised)


def test_without_the_runs_values_the_canary_would_escape() -> None:
    """The scrub reads the run's redact values: unwatched, the masker alone does not know the canary."""
    raised = _raise_in_task(KeyboardInterrupt(f"stopped while holding {_LEAK_CANARY}"), watch=False)
    assert _LEAK_CANARY in str(raised)


def test_a_scrub_that_fails_withholds_the_text_and_keeps_the_class(monkeypatch: pytest.MonkeyPatch) -> None:
    import tap_cares.queue_boundary as boundary_module

    def broken(exc: BaseException, extra: Any = ()) -> BaseException:
        raise RuntimeError("scrub failed")

    monkeypatch.setattr(boundary_module, "scrubbed_for_queue", broken)
    raised = _raise_in_task(KeyboardInterrupt(f"stopped while holding {_LEAK_CANARY}"))
    assert type(raised) is KeyboardInterrupt
    assert "withheld" in str(raised) and _LEAK_CANARY not in _printed(raised)


def test_an_unreadable_value_source_withholds_the_text() -> None:
    """Fail closed: one source that cannot be read never leaves the scrub with a partial set of values."""

    class _Unreadable:
        @property
        def report(self) -> Any:
            raise RuntimeError("report unavailable")

    def body(boundary: QueueBoundary) -> None:
        boundary.redact({"token": "another-value"})
        boundary.watch(_Unreadable())
        raise KeyboardInterrupt(f"stopped while holding {_LEAK_CANARY}")

    with pytest.raises(KeyboardInterrupt) as caught:
        at_queue_boundary(body)
    assert "withheld" in str(caught.value) and _LEAK_CANARY not in _printed(caught.value)


def test_a_normal_return_passes_through() -> None:
    assert at_queue_boundary(lambda boundary: 42) == 42
