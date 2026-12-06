"""A pooled ``submit_grift_batches`` call never leaves while a document it dispatched is writing.

PR# 1715 - tap (Codex, review 3): between a dispatch and the fold, core reads and copies the
next document, asks the context to describe the run, and hands the document to the pool. Each of
those can raise. When one did, the call left at once: a collector that caught the error went on
while an earlier batch was still committing, and that batch was never accounted on the run. Rule
3 says a call returns or raises only when nothing is in flight, and it needs no worker death to
break it.

Every exit now goes through the same wait and the same fold. Each test here stages one way of
raising while the first document is still in flight, and checks three things: the call waited
for that document, its outcome is on the error, and it was accounted on the context.

No worker process, and no clock. The pool hands back futures nobody has completed. ``wait`` is
wrapped: when core waits on documents in flight, the wrapper notes which were still pending and
only then lets them finish.
"""

from __future__ import annotations

import concurrent.futures
from concurrent.futures import Future
from types import SimpleNamespace
from typing import Any

import pytest

from tap_cares import parallel_import
from tap_cares.exceptions import ParallelImportRefused


def _doc(batch: str) -> dict[str, Any]:
    return {"batches": [{"batch_entity": {"entity_id": batch}}]}


def _landed() -> SimpleNamespace:
    return SimpleNamespace(errors=[], imported_batches=[SimpleNamespace(landed=True)], skipped_batches=[])


class _Pending:
    """A pool whose documents stay in flight until core waits for them."""

    def __init__(self, *, refuse_from: int | None = None) -> None:
        self.futures: dict[str, Future[Any]] = {}
        self._refuse_from = refuse_from

    def submit(self, _fn: Any, _descriptor: Any, document: Any, _mode: str) -> Future[Any]:
        if self._refuse_from is not None and len(self.futures) >= self._refuse_from:
            raise RuntimeError("cannot schedule new futures after shutdown")
        future: Future[Any] = Future()
        self.futures[document["batches"][0]["batch_entity"]["entity_id"]] = future
        return future


class _Run:
    """The run's context: it counts what is accounted on it, and can fail to describe itself."""

    def __init__(self, pool: _Pending, *, describe_fails_at: int | None = None, account_fails: bool = False) -> None:
        self._pool, self._describe_fails_at, self._account_fails = pool, describe_fails_at, account_fails
        self.described = 0
        self.accounted: list[Any] = []

    def import_pool(self, _workers: int) -> _Pending:
        return self._pool

    def import_descriptor(self) -> object:
        self.described += 1
        if self._describe_fails_at is not None and self.described >= self._describe_fails_at:
            raise _NoActor("the run lost its actor")
        return object()

    def account_grift(self, result: Any) -> Any:
        if self._account_fails:
            raise _NoActor("the report is sealed")
        self.accounted.append(result)
        return result

    def record_rejection(self, _result: Any) -> str:
        raise AssertionError("nothing is rejected in these tests")

    def discard_import_pool(self) -> None:
        raise AssertionError("no worker died in these tests")


class _NoActor(Exception):
    """The context's own error, which is not a refusal of core's."""


class _Uncopyable(dict):  # type: ignore[type-arg]
    """A document whose copying raises what the test names."""

    def __init__(self, batch: str, raises: BaseException) -> None:
        super().__init__(_doc(batch))
        self._raises = raises

    def __deepcopy__(self, memo: Any) -> Any:
        raise self._raises


class _CopiesToNothing(dict):  # type: ignore[type-arg]
    """A document that reads as one batch and whose copy names none: the second read of the id refuses."""

    def __deepcopy__(self, memo: Any) -> Any:
        return {"batches": [{"batch_entity": {}}]}


@pytest.fixture
def waited(monkeypatch: pytest.MonkeyPatch) -> list[list[bool]]:
    """Each blocking wait core made: for every future it waited on, whether it was still in flight.

    The futures are completed only here, when core waits for them, so a call that left without
    waiting leaves this empty and its documents pending.
    """
    seen: list[list[bool]] = []
    real = concurrent.futures.wait

    def waiting(futures: Any, timeout: float | None = None, return_when: str = concurrent.futures.ALL_COMPLETED) -> Any:
        if timeout is None:
            seen.append([not future.done() for future in futures])
            for future in futures:
                if not future.done():
                    future.set_result(_landed())
        return real(futures, timeout=timeout, return_when=return_when)

    monkeypatch.setattr(parallel_import, "wait", waiting)
    return seen


def _raised_by(run: _Run, documents: Any, expecting: Any) -> Any:
    with pytest.raises(expecting) as raised:
        parallel_import._pooled(run, documents, workers=3, on_rejection="abort", dangling_edge_mode="strict")
    return raised.value


def _outcomes(raised: Any) -> Any:
    return raised.outcomes if isinstance(raised, ParallelImportRefused) else raised.submit_grift_batches_outcomes


def _first_was_waited_for_and_accounted(pool: _Pending, run: _Run, waited: list[list[bool]], raised: Any) -> None:
    assert waited == [[True]], "core waited once, for the one document that was still in flight"
    assert pool.futures["first"].done()
    assert len(run.accounted) == 1, "the first document's batch is accounted on the run"
    assert [(o.index, o.disposition, o.batch_entity_id) for o in _outcomes(raised)][0] == (0, "committed", "first")
    assert _outcomes(raised).stopped_early


@pytest.mark.spec("req-tap-cares-collector-parallel-1")
def test_a_document_that_cannot_be_copied_ends_the_call_after_the_one_in_flight(waited: list[list[bool]]) -> None:
    pool = _Pending()
    run = _Run(pool)
    failure = TypeError("cannot pickle a socket")

    raised = _raised_by(run, [_doc("first"), _Uncopyable("second", failure)], ParallelImportRefused)

    assert "documents[1] could not be copied" in str(raised) and raised.__cause__ is failure
    _first_was_waited_for_and_accounted(pool, run, waited, raised)
    assert raised.outcomes.stop_reason == "malformed_document"
    assert len(raised.outcomes) == 1, "a document core could not read gets no outcome"


@pytest.mark.spec("req-tap-cares-collector-parallel-1")
def test_a_copy_that_names_no_batch_ends_the_call_after_the_one_in_flight(waited: list[list[bool]]) -> None:
    """The batch id is read again from core's own copy; that read can refuse, and must not skip the wait."""
    pool = _Pending()
    run = _Run(pool)

    raised = _raised_by(run, [_doc("first"), _CopiesToNothing(_doc("second"))], ParallelImportRefused)

    assert "documents[1] names no batch entity id" in str(raised)
    _first_was_waited_for_and_accounted(pool, run, waited, raised)
    assert raised.outcomes.stop_reason == "malformed_document"


@pytest.mark.spec("req-tap-cares-collector-parallel-1")
def test_a_run_that_cannot_be_described_ends_the_call_after_the_one_in_flight(waited: list[list[bool]]) -> None:
    """``import_descriptor`` is asked for at each dispatch: the check before the iterable, then one per document."""
    pool = _Pending()
    run = _Run(pool, describe_fails_at=3)

    raised = _raised_by(run, [_doc("first"), _doc("second"), _doc("third")], _NoActor)

    _first_was_waited_for_and_accounted(pool, run, waited, raised)
    outcomes = _outcomes(raised)
    assert outcomes.stop_reason == "import_error"
    assert [(o.index, o.disposition) for o in outcomes] == [(0, "committed"), (1, "not_attempted")]
    assert "second" not in pool.futures and "third" not in pool.futures, "no further document is taken or sent"


@pytest.mark.spec("req-tap-cares-collector-parallel-1")
def test_a_pool_that_refuses_a_document_ends_the_call_after_the_one_in_flight(waited: list[list[bool]]) -> None:
    pool = _Pending(refuse_from=1)
    run = _Run(pool)

    raised = _raised_by(run, [_doc("first"), _doc("second")], RuntimeError)

    assert "cannot schedule new futures" in str(raised)
    _first_was_waited_for_and_accounted(pool, run, waited, raised)
    assert [(o.index, o.disposition) for o in _outcomes(raised)] == [(0, "committed"), (1, "not_attempted")]


@pytest.mark.spec("req-tap-cares-collector-parallel-1")
@pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), SystemExit(3)], ids=["keyboard-interrupt", "system-exit"])
def test_an_interrupt_while_reading_a_document_still_waits_for_the_one_in_flight(
    waited: list[list[bool]], interrupt: BaseException
) -> None:
    """Not an ``Exception``, and still no way out past a document that is writing."""
    pool = _Pending()
    run = _Run(pool)

    raised = _raised_by(run, [_doc("first"), _Uncopyable("second", interrupt)], type(interrupt))

    assert raised is interrupt, "the interrupt itself, unchanged"
    _first_was_waited_for_and_accounted(pool, run, waited, raised)


@pytest.mark.spec("req-tap-cares-collector-parallel-1")
def test_an_interrupt_during_the_last_wait_is_kept_and_the_wait_resumes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The call's thread is interrupted while it waits for the last document: it still does not leave early."""
    pool = _Pending()
    run = _Run(pool)
    interrupt = KeyboardInterrupt()
    calls: list[int] = []
    real = concurrent.futures.wait

    def interrupted_once(futures: Any, timeout: float | None = None, return_when: str = "ALL_COMPLETED") -> Any:
        if timeout is None:
            calls.append(len(calls))
            if len(calls) == 1:
                raise interrupt
            for future in futures:
                if not future.done():
                    future.set_result(_landed())
        return real(futures, timeout=timeout, return_when=return_when)

    monkeypatch.setattr(parallel_import, "wait", interrupted_once)

    raised = _raised_by(run, [_doc("first")], KeyboardInterrupt)

    assert raised is interrupt
    assert len(calls) == 2, "the wait was taken up again after the interrupt"
    assert len(run.accounted) == 1 and pool.futures["first"].done()
    outcomes = _outcomes(raised)
    assert [(o.index, o.disposition) for o in outcomes] == [(0, "committed")]
    assert (outcomes.stopped_early, outcomes.stop_reason) == (True, "import_error")


@pytest.mark.spec("req-tap-cares-collector-parallel-1")
def test_a_context_that_cannot_account_a_result_raises_with_what_was_folded(waited: list[list[bool]]) -> None:
    """After the wait nothing is in flight; an error of the fold still carries the outcomes before it."""
    pool = _Pending()
    run = _Run(pool, account_fails=True)

    raised = _raised_by(run, [_doc("first")], _NoActor)

    assert waited == [[True]]
    assert list(_outcomes(raised)) == [] and _outcomes(raised).stopped_early


@pytest.mark.spec("req-tap-cares-collector-parallel-1")
def test_inline_a_document_that_raises_when_read_carries_the_outcomes_before_it() -> None:
    """One worker has nothing in flight, and the error still says what already landed."""

    class _Unreadable(dict):  # type: ignore[type-arg]
        def get(self, key: Any, default: Any = None) -> Any:
            raise _NoActor("the mapping reads a closed stream")

    class _Inline:
        def import_grift(self, _document: Any, *, dangling_edge_mode: str) -> Any:
            return _landed()

    with pytest.raises(_NoActor) as raised:
        parallel_import._inline(
            _Inline(), [_doc("first"), _Unreadable()], on_rejection="abort", dangling_edge_mode="strict"
        )
    outcomes = raised.value.submit_grift_batches_outcomes  # type: ignore[attr-defined]
    assert [(o.index, o.disposition) for o in outcomes] == [(0, "committed")]
    assert (outcomes.stopped_early, outcomes.stop_reason) == (True, "malformed_document")
