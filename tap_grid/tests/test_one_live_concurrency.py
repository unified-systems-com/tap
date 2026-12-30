"""Concurrent first writes from one source serialise (req-grid-edge-one-live-per-source-3).

Two transactions each create the first live pointer of a declared-true type from one source, to
different targets. The second writer blocks on the first's row lock on the source entity
(``SELECT ... FOR NO KEY UPDATE`` in the write pipeline), held until the first commits; it then
counts the committed edge and is refused. This pins the outcome: one commits, one is refused with
the one-live violation, one live edge remains. The claim-level proof of serialisation on
``one-live:<type>:<source>`` (``tap_grid.one_live``) is in ``tap_grid/tests/test_identity_lock.py``.
The writers run on two real connections; the block is observed by backend pid
(``pg_blocking_pids``), never by a sleep.

Spec: ``tap_grid/specs/spec-grid-edge.md`` → ``req-grid-edge-one-live-per-source-3``.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest
from django.db import transaction

from tap_grid.cascade_corpus.timing import JOIN_SECONDS, finish, in_thread, wait_until_blocked_by
from tap_grid.constraints import _ONE_LIVE_PER_SOURCE, register_edge_one_live_per_source
from tap_grid.one_live import VIOLATION_CODE
from tap_grid.tests.test_one_live import _codes, _create, _live_count, _node, _write

TYPE = "ONE_LIVE_CONCURRENT_TEST"


@pytest.fixture
def declared_true() -> Any:
    """Declare TYPE true for the test and restore the registry afterwards."""
    before = dict(_ONE_LIVE_PER_SOURCE)
    register_edge_one_live_per_source(TYPE, True)
    yield
    _ONE_LIVE_PER_SOURCE.clear()
    _ONE_LIVE_PER_SOURCE.update(before)


@pytest.mark.spec("req-grid-edge-one-live-per-source-3")
@pytest.mark.django_db(transaction=True)
def test_two_first_writes_from_one_source_serialise(declared_true: Any) -> None:
    """The holder's batch passes its count, then keeps its transaction open. The contender blocks
    on the holder's lock of the source entity row, which the pipeline takes before the claim.
    Released, the holder commits; the contender counts the committed edge and is refused, so
    exactly one live edge remains. This pins the outcome; the claim's own serialisation is proven
    by test_identity_lock."""
    source, first, second = _node("s"), _node("a"), _node("b")
    held, go = threading.Event(), threading.Event()

    def holder() -> Any:
        with transaction.atomic():
            result = _write([_create(source, first, TYPE)], name="holder")
            held.set()
            assert go.wait(JOIN_SECONDS), "the contender never blocked on the holder"
            return result

    def contender() -> Any:
        with transaction.atomic():
            return _write([_create(source, second, TYPE)], name="contender")

    holder_thread = in_thread(holder)
    assert held.wait(JOIN_SECONDS), "the holder never reached its count"
    contender_thread = in_thread(contender)
    try:
        wait_until_blocked_by(contender_thread[1], holder_thread[1])
    finally:
        go.set()
        finish(holder_thread, contender_thread)

    holder_result = holder_thread[1].value
    contender_result = contender_thread[1].value
    assert holder_result.success, _codes(holder_result)
    assert not contender_result.success
    assert any(VIOLATION_CODE in code for code in _codes(contender_result)), _codes(contender_result)
    assert _live_count(source, TYPE) == 1
