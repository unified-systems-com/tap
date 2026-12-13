"""WorkflowJob is inert in PR 4: nothing in tap creates one outside tests (spec-tap-cares-workflow).

The first code that creates a WorkflowJob (PR 5's start call) must, in the same PR, wire it into
run_lifecycle's sweep and abandonment, run-configuration status, model_links and the apps.py target
lists. This guard fails the moment any non-test code creates one, so that wiring cannot be skipped.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.spec("req-tap-cares-workflow-kind")

REPO = Path(__file__).resolve().parents[2]
SCAN_ROOTS = (
    "tap",
    "tap_api",
    "tap_auth",
    "tap_boot",
    "tap_cares",
    "tap_files",
    "tap_grid",
    "tap_plugins",
    "tap_viz",
    "tap_web",
    "tap_ai",
)
# Creation of a WorkflowJob row, or a constructor call that would be saved: `WorkflowJob(` not after `class `.
CREATE = re.compile(
    r"WorkflowJob\.objects\.(create|get_or_create|update_or_create|bulk_create)\b|(?<!class )\bWorkflowJob\("
)


def _non_test_sources() -> Iterator[Path]:
    """Python source outside tests, migrations and fixtures. Walks around `specs` directories (not spec reads)."""
    import os

    skip = {"tests", "migrations", "fixtures", "specs", "static", "templates", "__pycache__"}
    for root in SCAN_ROOTS:
        base = REPO / root
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in skip]
            for name in filenames:
                if name.endswith(".py") and not name.startswith("test_"):
                    yield Path(dirpath) / name


def test_nothing_in_tap_creates_a_workflow_job_outside_tests():
    offenders = []
    for path in _non_test_sources():
        for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
            if CREATE.search(line):
                offenders.append(f"{path.relative_to(REPO)}:{lineno}: {line.strip()}")
    assert offenders == [], "PR 5 must wire WorkflowJob before creating one:\n" + "\n".join(offenders)


def test_the_guard_would_catch_a_creation():
    assert CREATE.search("WorkflowJob.objects.create(entity_id=x)")
    assert CREATE.search("job = WorkflowJob(status='running')")
    assert not CREATE.search("class WorkflowJob(BaseModel, RunMixin):")
