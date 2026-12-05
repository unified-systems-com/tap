"""The guard that every declared model version has a migration applying it (Issue# 1717 - tap).

``req-grid-entity-model-version`` rule 35. The guard itself runs with the others in
``tap/tests/test_guards.py``; these show that it fails for the defect it exists for, and what it
can and cannot read.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tap.guards import model_version_applied as guard
from tap_grid.version_links import Break, Step, TypeLinks


def _unchanged(record: dict) -> dict:  # type: ignore[type-arg]
    return record


def _migrations(tmp_path: Path, **files: str) -> Path:
    for name, source in files.items():
        (tmp_path / f"{name}.py").write_text(source)
    return tmp_path


DIRECT = 'def forwards(apps, schema_editor):\n    apply_version(apps, schema_editor, "widget", to_version=2)\n'
TABLE = (
    '_VERSIONS = (("widget", 3, "an_app.0002_values"), ("gadget", 2, "an_app.0002_values"))\n'
    "def forwards(apps, schema_editor):\n"
    "    for slug, version, carried_by in _VERSIONS:\n"
    "        apply_version(apps, schema_editor, slug, to_version=version, carried_by=carried_by)\n"
)
COMPUTED = "def forwards(apps, schema_editor):\n    apply_version(apps, schema_editor, name(), to_version=latest())\n"


@pytest.mark.spec("req-grid-entity-model-version-35")
def test_a_version_with_no_applying_migration_fails_naming_the_type_and_the_version(tmp_path: Path) -> None:
    """The seeded defect: version 3 is declared and only version 2 is applied."""
    links = {"widget": TypeLinks({2: Step(_unchanged), 3: Step(_unchanged)})}
    problems = guard.app_problems("an_app", links, _migrations(tmp_path, **{"0002_widget": DIRECT}))
    assert len(problems) == 1
    assert "widget declares a step to version 3" in problems[0] and "to_version=3" in problems[0]


@pytest.mark.spec("req-grid-entity-model-version-35")
def test_both_forms_of_the_call_are_read(tmp_path: Path) -> None:
    links = {
        "widget": TypeLinks({2: Step(_unchanged), 3: Step(_unchanged)}),
        "gadget": TypeLinks({2: Step(_unchanged)}),
        # A break carries no stored row, so there is no migration to ask for.
        "retired": TypeLinks({2: Break("no step exists")}),
    }
    migrations = _migrations(tmp_path, **{"0002_widget": DIRECT, "0003_table": TABLE})
    assert guard.app_problems("an_app", links, migrations) == []


@pytest.mark.spec("req-grid-entity-model-version-35")
def test_a_call_the_guard_cannot_read_fails_it(tmp_path: Path) -> None:
    problems = guard.app_problems("an_app", {}, _migrations(tmp_path, **{"0002_computed": COMPUTED}))
    assert len(problems) == 1 and "cannot read" in problems[0] and "0002_computed.py" in problems[0]


@pytest.mark.spec("req-grid-entity-model-version-35")
def test_cores_own_versions_are_all_applied() -> None:
    assert guard.core_problems() == []
