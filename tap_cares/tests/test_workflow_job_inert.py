"""WorkflowJob is inert in PR 4: nothing outside its own model file references it (spec-tap-cares-workflow).

The first code that refers to a WorkflowJob (PR 5's start call) must, in the same PR, wire it into
run_lifecycle's sweep and abandonment, run-configuration status, model_links and the apps.py target
lists, and add the owner branch the guard in test_run_type_owner_guard.py requires. This guard fails the
moment any non-test code outside the model's file references the model, by any path, so that wiring
cannot be skipped.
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
# Any reference to the model: its class name, its label (`tap_cares.workflowjob`), or its entity type as a
# quoted string. Structural, not a list of call shapes, so a manager, a bulk path, or a raw insert cannot
# pass by using a shape the guard did not list. Word boundaries keep unrelated names (GitHub's
# `_workflow_jobs`) out of it.
REFERENCE = re.compile(r"\bWorkflowJob\b|\bworkflowjob\b|[\"']workflow_job[\"']|\btap_cares_workflow_job\b")
MODEL_FILE = "tap_cares/models.py"
# PR 5a wiring, not creation: the owner branch in run_lifecycle._as_owner binds the workflow program actor
# to WorkflowJob; model_links registers the type's version; tap_auth/sync.py describes the actor's rows.
# PR 5b, the first creator, removes this allowance with the start call (Q113 conditions).
OWNER_BRANCH_WIRING = frozenset({"tap_cares/run_lifecycle.py", "tap_cares/model_links.py", "tap_auth/sync.py"})


def _outside_the_class(text: str) -> str:
    """The model file with the WorkflowJob class definition blanked, so the rest of models.py is scanned."""
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith("class WorkflowJob(")), None)
    if start is None:
        return text
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith(("class ", "def "))), len(lines))
    return "\n".join(lines[:start] + [""] * (end - start) + lines[end:])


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


def test_nothing_outside_the_model_references_a_workflow_job() -> None:
    offenders = []
    for path in _non_test_sources():
        text = path.read_text(encoding="utf-8", errors="replace")
        rel = path.relative_to(REPO).as_posix()
        if rel in OWNER_BRANCH_WIRING:
            continue  # PR 5a: the owner branch names the model to bind its actor; it creates nothing
        if rel == MODEL_FILE:
            text = _outside_the_class(text)  # only the WorkflowJob class definition is exempt
        for lineno, line in enumerate(text.splitlines(), start=1):
            if REFERENCE.search(line):
                offenders.append(f"{path.relative_to(REPO)}:{lineno}: {line.strip()}")
    assert offenders == [], "nothing may reference WorkflowJob until PR 5 wires it:\n" + "\n".join(offenders)


def test_only_the_workflow_job_class_is_exempt_from_the_model_file():
    text = "class WorkflowJob(BaseModel):\n    x = 1\n\nclass Other(BaseModel):\n    y = WorkflowJob\n"
    outside = _outside_the_class(text)
    assert "x = 1" not in outside
    assert REFERENCE.search(outside), "a reference in another class of models.py is not exempt"


def test_the_table_name_is_a_spelling():
    assert REFERENCE.search('db_table = "tap_cares_workflow_job"')


def test_the_guard_would_catch_any_reference():
    assert REFERENCE.search("WorkflowJob.objects.create(entity_id=x)")
    assert REFERENCE.search("cls = WorkflowJob")
    assert REFERENCE.search("apps.get_model('tap_cares.workflowjob')")
    assert REFERENCE.search('ENTITY = "workflow_job"')
    assert REFERENCE.search("_default_manager.bulk_create([WorkflowJob()])")
    assert not REFERENCE.search("def _workflow_jobs(text): ...")
