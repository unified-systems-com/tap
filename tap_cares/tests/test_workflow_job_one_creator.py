"""Only the start call creates a WorkflowJob (spec-tap-cares-workflow, "First Creator Checklist").

The inert guard this replaces refused every reference to the model until the first creator landed. `run_workflow`
(tap_cares/services/workflow.py) is that creator, so the rule is now the narrower one that stays true: a workflow run
is opened in one place, with its configuration, its admission and its lifecycle batch. Any other non-test code that
creates one fails here.
"""

from __future__ import annotations

import os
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
CREATOR = "tap_cares/services/workflow.py"
# Every shape that makes a row: the run opener, the service create by type slug, a batch op by type slug, the
# constructor, and a manager create. Structural, so a new call shape elsewhere has to name the model or its slug.
CREATION = re.compile(
    r"open_run\(\s*WorkflowJob\b"
    r"|_create_node_internal\(\s*[\"']workflow_job[\"']"
    r"|type_slug\s*=\s*[\"']workflow_job[\"']"
    r"|\bWorkflowJob\s*\("
    r"|\bWorkflowJob\.(objects|all_objects|_default_manager)\.(create|bulk_create|get_or_create|update_or_create)\("
)


def _non_test_sources() -> Iterator[Path]:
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


def creations_in(text: str) -> list[str]:
    """Each place `text` creates a WorkflowJob, as the source from the start of its first line to the end of its
    last, on one line; the model's own class statement is not one. Matched over the whole text, so a call whose
    arguments start on the next line is found too."""
    found: list[str] = []
    for match in CREATION.finditer(text):
        start = text.rfind("\n", 0, match.start()) + 1
        end = text.find("\n", match.end())
        source = text[start : len(text) if end == -1 else end]
        if not source.startswith("class WorkflowJob("):
            found.append(" ".join(source.split()))
    return found


def test_only_the_start_call_creates_a_workflow_job() -> None:
    found: dict[str, list[str]] = {}
    for path in _non_test_sources():
        rel = path.relative_to(REPO).as_posix()
        lines = creations_in(path.read_text(encoding="utf-8", errors="replace"))
        if lines:
            found[rel] = lines
    assert set(found) == {CREATOR}, f"a WorkflowJob is created outside {CREATOR}: {found}"
    # Both of its paths: the admitted run through the one opener, and the record of a start refused at its limit.
    assert any("open_run(" in line for line in found[CREATOR])
    assert any("_create_node_internal(" in line for line in found[CREATOR])


@pytest.mark.parametrize(
    "line",
    [
        "job_id = open_run(WorkflowJob, owner_job_id=SELF).run_id",
        "job_id = open_run(\n    WorkflowJob,\n    owner_job_id=SELF,\n).run_id",
        'created = _create_node_internal(\n    "workflow_job",\n    payload,\n)',
        'created = _create_node_internal("workflow_job", payload)',
        'WriteOperation(verb="create_node", type_slug="workflow_job", payload={})',
        "row = WorkflowJob(status='running')",
        "WorkflowJob.objects.create(entity_id=x)",
        "WorkflowJob.all_objects.bulk_create([])",
    ],
)
def test_each_creation_shape_is_caught(line: str) -> None:
    assert creations_in(line)


@pytest.mark.parametrize(
    "line",
    [
        "job = WorkflowJob.objects.get(entity_id=job_id)",
        "with attach_run(\n    WorkflowJob, job_id\n) as run:",
        "with attach_run(WorkflowJob, job_id) as run:",
        "class WorkflowJob(BaseModel, RunMixin, ParentLinkMixin):",
        "def _workflow_jobs(text): ...",
    ],
)
def test_a_read_is_not_a_creation(line: str) -> None:
    assert not creations_in(line)
