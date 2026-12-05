"""``ctx.submit_grift_batches`` on worker processes (req-tap-cares-collector-parallel, Issue# 1588 - tap).

With more than one declared worker each document is imported by a core-owned worker process. A
worker is a separate process on its own connection, so these tests commit for real
(``transaction=True``): a worker cannot see a test transaction's uncommitted rows.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any, cast

import pytest

from tap import serving
from tap_cares.exceptions import ParallelImportRefused
from tap_cares.run_context import CollectionContext
from tap_cares.tests.fakes import fake_config
from tap_cares.tests.test_submit_grift_batches import _batch_id, _doc, _in_grid, _panel, _Parallel

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def room(monkeypatch: pytest.MonkeyPatch) -> None:
    """An instance that states room for four import workers."""
    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "4")


@pytest.fixture
def contexts() -> Iterator[Any]:
    """Build contexts whose worker pools are ended with the test."""
    made: list[CollectionContext] = []

    def build(workers: int | None, config: Any = None) -> CollectionContext:
        ctx = CollectionContext(
            config or fake_config(), collector_class=_Parallel, registry_key="", import_workers=workers
        )
        made.append(ctx)
        return ctx

    yield build
    for ctx in made:
        ctx.close_import_pool()


@pytest.mark.spec("req-tap-cares-collector-parallel-1")
def test_two_workers_commit_every_document_in_input_order(room: None, contexts: Any) -> None:
    documents = [_doc(_panel(f"w-{i}")) for i in range(5)]
    ctx = contexts(2)
    outcomes = ctx.submit_grift_batches(documents, on_rejection="abort")
    assert [o.disposition for o in outcomes] == ["committed"] * 5
    assert [o.batch_entity_id for o in outcomes] == [_batch_id(d) for d in documents]
    assert outcomes.all_landed and not outcomes.stopped_early
    assert all(_in_grid(d) for d in documents)
    assert [b for b, _d in ctx.produced_batches] == [_batch_id(d) for d in documents]


def test_no_setting_admits_no_worker(contexts: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(serving.IMPORT_WORKERS_TOTAL_ENV, raising=False)
    document = _doc(_panel("unset"))
    with pytest.raises(ParallelImportRefused, match=serving.IMPORT_WORKERS_TOTAL_ENV):
        contexts(2).submit_grift_batches([document], on_rejection="abort")
    assert not _in_grid(document)
    assert os.environ.get(serving.IMPORT_WORKERS_TOTAL_ENV) is None


def test_a_total_smaller_than_the_declared_workers_refuses(contexts: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(serving.IMPORT_WORKERS_TOTAL_ENV, "2")
    document = _doc(_panel("too-many"))
    with pytest.raises(ParallelImportRefused, match="more than this instance's"):
        contexts(3).submit_grift_batches([document], on_rejection="abort")
    assert not _in_grid(document)


def _written(document: dict[str, Any]) -> dict[str, Any]:
    """What the grid records about who wrote a document's batch, and its stamp."""
    from tap_grid.models import Batch

    [row] = cast("Any", Batch).all_objects.filter(entity_id=_batch_id(document)).values(
        "actor_id", "write_identity", "metadata", "source", "status"
    )
    return dict(row)


@pytest.mark.spec("req-tap-cares-collector-parallel-5")
def test_a_workers_batch_is_written_as_the_runs_own_process_writes_it(room: None) -> None:
    """The actor, the write and derivation scopes and the stamp cross to the worker (rule 8)."""
    one_run = fake_config()
    key = "tap_cares.tests.parallel:crossing"

    def context(workers: int) -> CollectionContext:
        return CollectionContext(one_run, collector_class=_Parallel, registry_key=key, import_workers=workers)

    inline, pooled = context(1), context(2)
    pooled.account_identity = inline.account_identity = "account-7"
    own = _doc(_panel("written-in-process"))
    theirs = [_doc(_panel(f"written-by-a-worker-{i}")) for i in range(2)]
    try:
        assert inline.submit_grift_batches([own], on_rejection="abort").all_landed
        assert pooled.submit_grift_batches(theirs, on_rejection="abort").all_landed
    finally:
        pooled.close_import_pool()
    expected = _written(own)
    assert expected["actor_id"] is not None
    assert expected["write_identity"]["collector"] == "crossing"
    assert expected["metadata"]["run_configuration"]["account_identity"] == "account-7"
    for document in theirs:
        assert _written(document) == expected


def test_the_pool_lives_for_the_run_and_ends_with_it(room: None, contexts: Any) -> None:
    ctx = contexts(2)
    assert ctx._import_pool is None, "no worker is started before a call needs one"
    ctx.submit_grift_batches([_doc(_panel("first-call"))], on_rejection="abort")
    pool = ctx._import_pool
    assert pool is not None
    ctx.submit_grift_batches([_doc(_panel("second-call"))], on_rejection="abort")
    assert ctx._import_pool is pool, "the run's second call reuses its workers"
    ctx.close_import_pool()
    assert ctx._import_pool is None
    with pytest.raises(RuntimeError, match="shutdown"):
        pool.submit(int)


@pytest.mark.spec("req-tap-cares-collector-parallel-6")
def test_workers_are_never_forked(room: None, contexts: Any) -> None:
    ctx = contexts(2)
    ctx.submit_grift_batches([_doc(_panel("start-method"))], on_rejection="abort")
    assert ctx._import_pool._mp_context.get_start_method() in ("forkserver", "spawn")


def test_a_worker_checks_for_a_lost_client(room: None, contexts: Any) -> None:
    """Each worker sets client_connection_check_interval to 5 s on its connection (rule 9, Q145c)."""
    ctx = contexts(2)
    ctx.submit_grift_batches([_doc(_panel("warm"))], on_rejection="abort")
    assert ctx._import_pool.submit(_interval).result() == "5s"


def _interval() -> str:
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("SHOW client_connection_check_interval")
        return str(cursor.fetchone()[0])


def test_an_import_that_raises_in_a_worker_propagates_with_the_outcomes(room: None, contexts: Any) -> None:
    """A reserved key set by the document is refused by the stamp, in the worker; the error crosses back."""
    from tap_cares.run_record import ReservedBatchKeyError

    good = _doc(_panel("lands"))
    bad = _doc(_panel("sets-a-reserved-key"))
    bad["batches"][0].setdefault("batch_node", {}).setdefault("metadata", {})["collector"] = {"forged": True}
    with pytest.raises(ReservedBatchKeyError) as raised:
        contexts(2).submit_grift_batches([good, bad], on_rejection="return")
    outcomes = raised.value.submit_grift_batches_outcomes  # type: ignore[attr-defined]
    assert [o.disposition for o in outcomes] == ["committed"], "the document that raised gets no outcome"
    assert outcomes.stopped_early and outcomes.stop_reason == "import_error"
    assert _in_grid(good) and not _in_grid(bad)


def test_a_malformed_document_ends_the_call_after_the_ones_in_flight(room: None, contexts: Any) -> None:
    good = _doc(_panel("before-the-malformed"))
    with pytest.raises(ParallelImportRefused, match="carries 0 batch") as raised:
        contexts(2).submit_grift_batches([good, {"batches": []}], on_rejection="return")
    outcomes = cast("Any", raised.value.outcomes)
    assert [o.disposition for o in outcomes] == ["committed"]
    assert outcomes.stop_reason == "malformed_document"
    assert _in_grid(good)
