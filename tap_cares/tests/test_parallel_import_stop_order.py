"""What a pooled ``submit_grift_batches`` call raises does not depend on which import finished first.

PR# 1715 - tap (Codex): with more than one worker, a document rejected under ``abort`` and a
document whose import raises can both be in flight. The call used to report whichever it saw
first. It is decided by input order now: the reason of the earliest document that gives one,
which is what one worker would have met (req-tap-cares-collector-parallel, the core call).

No worker process here. The pool hands back futures the test completes, in the order the test
chooses, so each completion order is staged exactly and nothing waits on a clock.
"""

from __future__ import annotations

from concurrent.futures import Future
from types import SimpleNamespace
from typing import Any

import pytest

from tap_cares import parallel_import
from tap_cares.exceptions import GriftRejectedError


def _doc(batch: str) -> dict[str, Any]:
    return {"batches": [{"batch_entity": {"entity_id": batch}}]}


_REJECTED = SimpleNamespace(errors=["refused by the importer"], imported_batches=[], skipped_batches=[])


class _ImportFailed(Exception):
    """An importer's own error, which is not a rejection."""


class _Staged:
    """A pool whose documents finish in the order the test names, each as the fate it names.

    The first to finish is complete before core is next asked to wait. The second finishes only
    when core reads the first's result, so core has always observed the first reason to stop
    while the second document is still in flight.
    """

    def __init__(self, fates: dict[str, Any], finish_first: str) -> None:
        self._fates, self._first = fates, finish_first
        self._futures: dict[str, Future[Any]] = {}

    def submit(self, _fn: Any, _descriptor: Any, document: Any, _mode: str) -> Future[Any]:
        batch = document["batches"][0]["batch_entity"]["entity_id"]
        staged = self

        class _Read(Future):  # type: ignore[type-arg]
            def result(self, timeout: float | None = None) -> Any:
                staged._finish_the_rest()
                return super().result(timeout)

        future: Future[Any] = _Read() if batch == self._first else Future()
        self._futures[batch] = future
        if len(self._futures) == len(self._fates):
            self._finish(self._first)
        return future

    def _finish(self, batch: str) -> None:
        future, fate = self._futures[batch], self._fates[batch]
        if future.done():
            return
        if isinstance(fate, BaseException):
            future.set_exception(fate)
        else:
            future.set_result(fate)

    def _finish_the_rest(self) -> None:
        for batch in self._futures:
            self._finish(batch)


class _Context:
    def __init__(self, pool: _Staged) -> None:
        self._pool = pool
        self.rejections: list[Any] = []

    def import_pool(self, _workers: int) -> _Staged:
        return self._pool

    def import_descriptor(self) -> object:
        return object()

    def account_grift(self, result: Any) -> Any:
        return result

    def record_rejection(self, result: Any) -> str:
        self.rejections.append(result)
        return "GRIFT import rejected the batch"

    def discard_import_pool(self) -> None:
        raise AssertionError("no worker died in these tests")


def _call(fates: dict[str, Any], finish_first: str) -> tuple[BaseException, _Context]:
    context = _Context(_Staged(fates, finish_first))
    with pytest.raises((GriftRejectedError, _ImportFailed)) as raised:
        parallel_import._pooled(
            context, [_doc(batch) for batch in fates], workers=2, on_rejection="abort", dangling_edge_mode="strict"
        )
    return raised.value, context


@pytest.mark.spec("req-tap-cares-collector-parallel-1")
@pytest.mark.parametrize("finish_first", ["raises", "rejected"])
def test_an_import_error_before_a_rejection_is_what_the_call_raises(finish_first: str) -> None:
    failure = _ImportFailed("the importer broke")
    raised, context = _call({"raises": failure, "rejected": _REJECTED}, finish_first)

    assert raised is failure, "the importer's own error, unchanged"
    outcomes = raised.submit_grift_batches_outcomes  # type: ignore[attr-defined]
    assert (outcomes.stopped_early, outcomes.stop_reason) == (True, "import_error")
    assert [(o.index, o.disposition) for o in outcomes] == [(1, "rejected")], "the one that raised gets no outcome"
    assert context.rejections == [_REJECTED], "the rejected document's diagnostic is recorded all the same"


@pytest.mark.spec("req-tap-cares-collector-parallel-1")
@pytest.mark.parametrize("finish_first", ["rejected", "raises"])
def test_a_rejection_before_an_import_error_is_what_the_call_raises(finish_first: str) -> None:
    raised, context = _call({"rejected": _REJECTED, "raises": _ImportFailed("the importer broke")}, finish_first)

    assert isinstance(raised, GriftRejectedError)
    outcomes: Any = raised.outcomes
    assert (outcomes.stopped_early, outcomes.stop_reason) == (True, "rejection")
    assert [(o.index, o.disposition) for o in outcomes] == [(0, "rejected")]
    assert context.rejections == [_REJECTED]


class _SerialisesLate:
    """A pool that reads what it was handed only when asked, as the executor's own thread does.

    ``ProcessPoolExecutor.submit`` returns before its arguments are serialised. Here the test
    chooses when: after the call has taken every document from the iterable.
    """

    def __init__(self) -> None:
        self.handed: list[tuple[Any, Future[Any]]] = []
        self.described: list[Any] = []

    def submit(self, _fn: Any, descriptor: Any, document: Any, _mode: str) -> Future[Any]:
        future: Future[Any] = Future()
        self.handed.append((document, future))
        self.described.append(descriptor)
        return future

    def serialise_and_finish(self) -> list[str]:
        """What each worker would have been sent, read now; every import then lands."""
        sent = [document["batches"][0]["batch_entity"]["entity_id"] for document, _ in self.handed]
        for _document, future in self.handed:
            if not future.done():
                future.set_result(
                    SimpleNamespace(errors=[], imported_batches=[SimpleNamespace(landed=True)], skipped_batches=[])
                )
        return sent


@pytest.mark.spec("req-tap-cares-collector-parallel-1")
def test_a_document_the_component_reuses_is_imported_as_it_was_yielded() -> None:
    """One mutable mapping for two batches: each worker gets the document its outcome names (Codex)."""
    pool = _SerialisesLate()
    context = _Context(pool)  # type: ignore[arg-type]
    buffer = _doc("first")

    def reusing() -> Any:
        yield buffer
        buffer["batches"][0]["batch_entity"]["entity_id"] = "second"
        yield buffer
        # Both are in flight and neither has been serialised. The component moves on.
        buffer["batches"][0]["batch_entity"]["entity_id"] = "scratch"
        sent.extend(pool.serialise_and_finish())

    sent: list[str] = []
    # Three workers for two documents: core never waits for a free worker, so it advances the
    # iterable a third time while both documents are still unserialised.
    outcomes = parallel_import._pooled(context, reusing(), workers=3, on_rejection="abort", dangling_edge_mode="strict")

    assert sent == ["first", "second"], "each worker is sent the document as it was when it was yielded"
    assert [o.batch_entity_id for o in outcomes] == ["first", "second"]
    assert all(document is not buffer for document, _ in pool.handed), "core hands the pool its own copy"


@pytest.mark.spec("req-tap-cares-collector-parallel-1")
def test_one_worker_imports_a_reused_document_before_the_iterable_moves_on() -> None:
    """Inline, nothing is in flight when the iterable is advanced, so there is nothing to copy."""
    imported: list[str] = []

    class _Inline:
        def import_grift(self, document: Any, *, dangling_edge_mode: str) -> Any:
            batch = document["batches"][0]["batch_entity"]["entity_id"]
            imported.append(batch)
            return SimpleNamespace(errors=[], imported_batches=[SimpleNamespace(landed=True)], skipped_batches=[])

    buffer = _doc("first")

    def reusing() -> Any:
        yield buffer
        buffer["batches"][0]["batch_entity"]["entity_id"] = "second"
        yield buffer

    outcomes = parallel_import._inline(_Inline(), reusing(), on_rejection="abort", dangling_edge_mode="strict")
    assert imported == ["first", "second"] == [o.batch_entity_id for o in outcomes]


@pytest.mark.spec("req-tap-cares-collector-parallel-2")
def test_each_document_crosses_with_the_run_as_it_stands_when_it_is_dispatched() -> None:
    """An iterable that confirms the run's account between documents stamps the later ones, as one worker does."""
    pool = _SerialisesLate()

    class _Run(_Context):
        account = ""

        def import_descriptor(self) -> object:
            return {"account": self.account}

    context = _Run(pool)  # type: ignore[arg-type]

    def confirming() -> Any:
        yield _doc("before")
        context.account = "account-7"
        yield _doc("after")
        pool.serialise_and_finish()

    parallel_import._pooled(context, confirming(), workers=3, on_rejection="abort", dangling_edge_mode="strict")
    assert pool.described == [{"account": ""}, {"account": "account-7"}]
