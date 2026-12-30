"""Record every join a test's writes make into an existing batch, with both identities.

A run's record is written under the identity its lifecycle batch was opened with (tap#1173 step 2):
the tests that run a collector, an action and a reception end to end use this to show that every
join their record primitives made carried the batch's own identity, and that they made some.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest


@dataclass(frozen=True)
class Join:
    batch_id: str
    recorded: Any
    writer: Any
    how: str


def record_joins(monkeypatch: pytest.MonkeyPatch) -> list[Join]:
    """Wrap the join check where it is called; the returned list fills as the test writes."""
    from tap_grid import write_identity
    from tap_grid.grift import importer

    seen: list[Join] = []
    real = write_identity.assert_may_join

    def spy(batch: Any, actor: Any, *, how: str) -> None:
        writer = write_identity.resolve_write_identity(actor)
        seen.append(Join(str(batch.entity_id), getattr(batch, "write_identity", None), writer, how))
        real(batch, actor, how=how)

    monkeypatch.setattr(write_identity, "assert_may_join", spy)
    monkeypatch.setattr(importer, "assert_may_join", spy)
    return seen


def assert_joins_kept_identity(seen: list[Join], lifecycle_batch_id: str) -> None:
    """Every join matched its batch's identity, and the run's lifecycle batch was joined."""
    mismatched = [join for join in seen if join.recorded != join.writer]
    assert not mismatched, mismatched
    assert any(join.batch_id == lifecycle_batch_id for join in seen), (lifecycle_batch_id, seen)
