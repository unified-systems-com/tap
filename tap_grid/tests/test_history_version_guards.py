"""History is never pruned or backdated, and the checker reports drift.

Spec: tap_grid/specs/spec-grid-history.md, req-grid-history-version-4, -7, -8.
"""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from tap_grid.history_invariant import history_drift

REPO = Path(__file__).resolve().parents[2]


@pytest.mark.spec("req-grid-history-version-7")
@pytest.mark.parametrize("command", ["clean_duplicate_history", "clean_old_history"])
def test_simple_history_pruning_commands_are_refused(command: str) -> None:
    with pytest.raises(CommandError, match="never deletes or prunes history"):
        call_command(command)


@pytest.mark.spec("req-grid-history-version-7")
@pytest.mark.parametrize("command", ["clean_duplicate_history", "clean_old_history"])
def test_the_refusal_shadows_simple_history(command: str) -> None:
    from django.core.management import get_commands

    assert get_commands()[command] == "tap_grid"


# A history date set by hand. `history_date=now` in the version migration's own history insert is
# the current time, not a chosen one, so it cannot backdate; it is the one allowed site.
_SETS_A_DATE = re.compile(r"_history_date\b|history_date\s*=")
_SKIP_DIRS = (".venv/", "_dev-plugins/", "node_modules/", ".git/")
_ALLOWED = {("tap_grid/version_migration.py", "history_date=now,")}


@pytest.mark.spec("req-grid-history-version-8")
def test_no_code_sets_a_history_date() -> None:
    found = []
    for path in sorted(REPO.rglob("*.py")):
        rel = path.relative_to(REPO).as_posix()
        if "/tests/" in rel or "/migrations/" in rel or rel.startswith(_SKIP_DIRS):
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if _SETS_A_DATE.search(line) and (rel, line.strip()) not in _ALLOWED:
                found.append(f"{rel}: {line.strip()}")
    assert not found, "history dates are set by simple_history at write time, never by hand:\n" + "\n".join(found)


@pytest.mark.django_db
class TestHistoryDrift:
    """req-grid-history-version-4 and -8, on a core type (a panel)."""

    def _schedule(self) -> tuple[type[Any], Any]:
        import uuid

        from tap_grid.services import create_node
        from tap_web.models import Panel

        slug = f"hist-{uuid.uuid4().hex[:8]}"
        result = create_node(
            "panel",
            {"name": slug, "slug": slug, "description": "", "view": "tap_web/panel_error.html"},
            dimensions={"tap.graph": "web"},
        )
        assert result.success, result.errors
        return Panel, result.entity_id

    def test_a_clean_entity_reports_nothing(self) -> None:
        model, eid = self._schedule()
        assert history_drift(model, [eid]) == []

    def test_a_missing_history_row_is_reported(self) -> None:
        model, eid = self._schedule()
        model.history.model.objects.filter(entity_id=eid).delete()
        [drift] = history_drift(model, [eid])
        assert "0 history rows but version 1" in drift.problem

    def test_a_backdated_row_is_reported(self) -> None:
        from tap_grid.services import patch_node

        model, eid = self._schedule()
        assert patch_node(eid, {"description": "t"}).success
        rows = list(model.history.model.objects.filter(entity_id=eid).order_by("history_id"))
        model.history.model.objects.filter(pk=rows[1].pk).update(history_date=rows[0].history_date - timedelta(days=1))
        [drift] = history_drift(model, [eid])
        assert "req-grid-history-version-8" in drift.problem
