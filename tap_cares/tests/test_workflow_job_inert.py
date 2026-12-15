"""Nothing creates a WorkflowJob until the start call (PR 5b); spec-tap-cares-workflow, "Inert Job Model".

Any non-test code that references the model fails this guard, except the exact wiring lines PR 5a adds
in three files: the owner branch in run_lifecycle, the model-link version record, and the actor's
description. Those lines are allowed by exact text, so every other line of those files is still scanned
for a creation shape. PR 5b, the first creator, removes the allowance with the start call.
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
# PR 5a wiring, not creation, allowed by exact line only (Q113 condition 1). Each pattern is matched against
# the whole stripped line, so a creation added to one of these files is a different line and fails.
WIRING_ALLOWED: dict[str, tuple[re.Pattern[str], ...]] = {
    "tap_cares/run_lifecycle.py": (
        re.compile(r"from tap_cares\.models import ActionJob, CollectionJob, EmissionJob, ReceptionJob, WorkflowJob"),
        re.compile(r"elif model is WorkflowJob:"),
    ),
    "tap_cares/model_links.py": (re.compile(r'"workflow_job": TypeLinks\(\{2: Step\(_unchanged\), 3: Step\(_unchanged\)\}, oldest=1\),'),),
    # PR 5b-2a reads the parent row (the start call's parent check); it creates nothing. The runner (5b-2b) is the first
    # creator, and the wiring allowance for it is removed there, with the first-creator checklist.
    "tap_cares/workflows/context.py": (
        re.compile(r"from tap_cares\.models import WorkflowJob"),
        re.compile(r"return WorkflowJob\.all_objects\.filter\(entity_id=parent_run_id\)\.exists\(\)"),
    ),
    "tap_cares/workflows/admission.py": (
        re.compile(r"from tap_cares\.models import WorkflowJob"),
        re.compile(r"if not WorkflowJob\.all_objects\.filter\(entity_id=parent_run_id\)\.exists\(\):"),
    ),
    "tap_auth/sync.py": (
        re.compile(
            r"\"The shared workflow execution actor: a workflow run's own bookkeeping \(its WorkflowJob\) is written as \""
        ),
    ),
}
# Creation shapes on a line that names the model. Refused in every scanned file, wiring lines included.
CREATION = re.compile(
    r"\bWorkflowJob\s*\(|\.(objects|_default_manager)\.(create|bulk_create|get_or_create|update_or_create)\("
)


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


def offenders_in(rel: str, text: str) -> list[str]:
    """The lines of one file that reference the model outside its allowed wiring, or that create a row."""
    if rel == MODEL_FILE:
        text = _outside_the_class(text)  # only the WorkflowJob class definition is exempt
    allowed = WIRING_ALLOWED.get(rel, ())
    found = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not REFERENCE.search(line):
            continue
        if CREATION.search(line):
            found.append(f"{rel}:{lineno}: creates a WorkflowJob: {stripped}")
        elif not any(p.fullmatch(stripped) for p in allowed):
            found.append(f"{rel}:{lineno}: {stripped}")
    return found


def test_nothing_outside_the_model_references_a_workflow_job() -> None:
    offenders: list[str] = []
    for path in _non_test_sources():
        rel = path.relative_to(REPO).as_posix()
        offenders += offenders_in(rel, path.read_text(encoding="utf-8", errors="replace"))
    assert offenders == [], "only the PR 5a wiring lines may reference WorkflowJob until PR 5b:\n" + "\n".join(
        offenders
    )


def test_a_creation_seeded_into_a_wiring_file_fails_the_guard():
    # Condition 1: the three wiring files are scanned line by line, so a creation added to any of them fails.
    seeded = {
        "tap_cares/run_lifecycle.py": "def _x():\n    WorkflowJob.objects.create(entity_id=1)\n",
        "tap_cares/model_links.py": "_ = WorkflowJob.objects.bulk_create([])\n",
        "tap_auth/sync.py": "def sync():\n    WorkflowJob.objects.get_or_create(entity_id=1)\n",
    }
    for rel, text in seeded.items():
        assert offenders_in(rel, text), f"a WorkflowJob creation in {rel} must fail the guard"


def test_the_allowed_wiring_lines_pass_and_nothing_else_in_those_files_does():
    run_lifecycle = "    from tap_cares.models import ActionJob, CollectionJob, EmissionJob, ReceptionJob, WorkflowJob\n    elif model is WorkflowJob:\n"
    assert offenders_in("tap_cares/run_lifecycle.py", run_lifecycle) == []
    assert (
        offenders_in("tap_cares/model_links.py", '    "workflow_job": TypeLinks({2: Step(_unchanged), 3: Step(_unchanged)}, oldest=1),\n')
        == []
    )
    # A reference that is not the exact wiring line is refused, even in an allowed file.
    assert offenders_in("tap_cares/run_lifecycle.py", "    x = WorkflowJob\n")
    assert offenders_in("tap_cares/model_links.py", "    y = WorkflowJob\n")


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
