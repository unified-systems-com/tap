"""The write matrix's two-writer scenarios (Issue# 1600 - tap), on the real database.

Each scenario of the ``writers`` family is a fixed schedule of two transactions on two
connections, made deterministic with the cascade corpus's harness
(``tap_grid.cascade_corpus.timing``): the holder takes one row's lock in an open transaction, the
contender is observed blocked on it by backend pid (or finishes without touching it), and only
then does the holder write and commit. No sleep orders anything.

The schedule is run twice, once with ``TAP_GRID_WRITE_ENGINE=per_row`` and once with ``auto``. The
writes commit, so the two runs cannot be undone and rerun on the same ids: each takes its own id
namespace, and the comparison is made by the scenario's names. A scenario passes when the
reference run reports what its hand-authored expectation says and the buffered run reports the same
results and leaves the same rows. After every case the tombstone invariant is asserted: no live
edge has a retired endpoint.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from tap_grid.cascade_corpus.timing import live_edges_onto_tombstones
from tap_grid.tests import write_matrix_kit as kit
from tap_grid.write_matrix.loader import Scenario, load_corpus

pytestmark = pytest.mark.django_db(transaction=True)

TWO_WRITERS = [s for s in load_corpus() if s.writers is not None]


def _params() -> list[Any]:
    return [pytest.param(s, id=f"{s.id} {s.family}: {s.name}") for s in TWO_WRITERS]


@pytest.fixture(autouse=True)
def _no_live_edge_onto_a_tombstone() -> Iterator[None]:
    yield
    onto = live_edges_onto_tombstones()
    assert onto == [], f"live edges onto tombstones after the case: {onto}"


@pytest.mark.parametrize("scenario", _params())
def test_scenario(scenario: Scenario) -> None:
    reference = kit.run(scenario, kit.REFERENCE, namespace=1)
    candidate = kit.run(scenario, kit.UNDER_TEST, namespace=2)
    kit.judge(scenario, reference, candidate)
