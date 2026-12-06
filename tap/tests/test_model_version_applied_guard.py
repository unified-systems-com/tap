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


#: What every migration ends with: the class whose operations name the function Django runs.
RUNS = "class Migration(migrations.Migration):\n    operations = [migrations.RunPython({})]\n"
DIRECT = (
    'def forwards(apps, schema_editor):\n    apply_version(apps, schema_editor, "widget", to_version=2)\n'
    + RUNS.format("forwards")
)
TABLE = (
    '_VERSIONS = (("widget", 3, "an_app.0002_values"), ("gadget", 2, "an_app.0002_values"))\n'
    "def forwards(apps, schema_editor):\n"
    "    for slug, version, carried_by in _VERSIONS:\n"
    "        apply_version(apps, schema_editor, slug, to_version=version, carried_by=carried_by)\n"
) + RUNS.format("forwards")
COMPUTED = (
    "def forwards(apps, schema_editor):\n    apply_version(apps, schema_editor, name(), to_version=latest())\n"
    + RUNS.format("forwards")
)
#: The call is written and nothing runs it: `operations` names no function.
NEVER_RUN = (
    'def forwards(apps, schema_editor):\n    apply_version(apps, schema_editor, "widget", to_version=2)\n'
    "class Migration(migrations.Migration):\n    operations = []\n"
)
#: The call is only in the reverse callable, which a migrating grid never runs.
ONLY_REVERSE = (
    "def forwards(apps, schema_editor):\n    pass\n"
    'def backwards(apps, schema_editor):\n    apply_version(apps, schema_editor, "widget", to_version=2)\n'
    + RUNS.format("forwards, backwards")
)
#: The call is in a helper the forward callable would have to call: the guard does not follow it.
IN_A_HELPER = (
    'def _carry(apps, schema_editor):\n    apply_version(apps, schema_editor, "widget", to_version=2)\n'
    "def forwards(apps, schema_editor):\n    _carry(apps, schema_editor)\n" + RUNS.format("forwards")
)
#: The call is in a function defined inside the forward callable, which nothing calls.
NESTED_UNCALLED = (
    "def forwards(apps, schema_editor):\n"
    "    def _later():\n"
    '        apply_version(apps, schema_editor, "widget", to_version=2)\n' + RUNS.format("forwards")
)
#: The same nested function, called: the guard does not trace calls, so it still does not count it.
NESTED_CALLED = (
    "def forwards(apps, schema_editor):\n"
    "    def _now():\n"
    '        apply_version(apps, schema_editor, "widget", to_version=2)\n'
    "    _now()\n" + RUNS.format("forwards")
)
#: The call is under a condition no reader of the source can settle.
CONDITIONAL = (
    "def forwards(apps, schema_editor):\n"
    "    if schema_editor.connection.vendor == 'sqlite':\n"
    '        apply_version(apps, schema_editor, "widget", to_version=2)\n' + RUNS.format("forwards")
)
#: The call follows a return: it is in the function and never runs.
AFTER_RETURN = (
    "def forwards(apps, schema_editor):\n"
    "    return\n"
    '    apply_version(apps, schema_editor, "widget", to_version=2)\n' + RUNS.format("forwards")
)
#: An early return under a condition: the call is a statement of the body and some runs never reach it.
AFTER_A_CONDITIONAL_RETURN = (
    "def forwards(apps, schema_editor):\n"
    "    if schema_editor.connection.vendor == 'sqlite':\n"
    "        return\n"
    '    apply_version(apps, schema_editor, "widget", to_version=2)\n' + RUNS.format("forwards")
)
#: A raise under a condition before the call.
AFTER_A_CONDITIONAL_RAISE = (
    "def forwards(apps, schema_editor):\n"
    "    if not apps:\n"
    "        raise RuntimeError('no')\n"
    '    apply_version(apps, schema_editor, "widget", to_version=2)\n' + RUNS.format("forwards")
)
#: A handler that returns: the try can leave the function before the call.
AFTER_A_TRY_THAT_RETURNS = (
    "def forwards(apps, schema_editor):\n"
    "    try:\n"
    "        apps.get_model('an_app', 'Widget')\n"
    "    except LookupError:\n"
    "        return\n"
    '    apply_version(apps, schema_editor, "widget", to_version=2)\n' + RUNS.format("forwards")
)
#: A loop before the call whose body returns.
AFTER_A_LOOP_THAT_RETURNS = (
    "def forwards(apps, schema_editor):\n"
    "    for name in ('a', 'b'):\n"
    "        if name == 'b':\n"
    "            return\n"
    '    apply_version(apps, schema_editor, "widget", to_version=2)\n' + RUNS.format("forwards")
)
#: A table loop that leaves a row out with `continue`, before the call.
LOOP_THAT_CONTINUES = (
    '_VERSIONS = (("widget", 2),)\n'
    "def forwards(apps, schema_editor):\n"
    "    for slug, version in _VERSIONS:\n"
    "        if slug.startswith('w'):\n"
    "            continue\n"
    "        apply_version(apps, schema_editor, slug, to_version=version)\n" + RUNS.format("forwards")
)
#: A table loop that stops after its first row.
LOOP_THAT_BREAKS = (
    '_VERSIONS = (("gadget", 2), ("widget", 2))\n'
    "def forwards(apps, schema_editor):\n"
    "    for slug, version in _VERSIONS:\n"
    "        apply_version(apps, schema_editor, slug, to_version=version)\n"
    "        break\n" + RUNS.format("forwards")
)
#: A table loop that names another type before the call.
LOOP_THAT_REBINDS = (
    '_VERSIONS = (("widget", 2),)\n'
    "def forwards(apps, schema_editor):\n"
    "    for slug, version in _VERSIONS:\n"
    "        slug = 'gadget'\n"
    "        apply_version(apps, schema_editor, slug, to_version=version)\n" + RUNS.format("forwards")
)
#: A forward callable that yields is a generator: Django calls it and nothing in it runs.
A_GENERATOR = (
    "def forwards(apps, schema_editor):\n"
    '    apply_version(apps, schema_editor, "widget", to_version=2)\n'
    "    yield\n" + RUNS.format("forwards")
)
#: The report kept under a name and said afterwards, directly and in a table loop: both still count.
REPORT_KEPT = (
    "def forwards(apps, schema_editor):\n"
    "    from tap_grid.version_migration import apply_version\n"
    '    report = apply_version(apps, schema_editor, "widget", to_version=2)\n'
    "    print(report)\n" + RUNS.format("forwards")
)
REPORT_KEPT_IN_A_TABLE_LOOP = (
    '_VERSIONS = (("widget", 3, "an_app.0002"), ("gadget", 2, "an_app.0002"))\n'
    "def forwards(apps, schema_editor):\n"
    "    for slug, version, carried_by in _VERSIONS:\n"
    "        report = apply_version(apps, schema_editor, slug, to_version=version, carried_by=carried_by)\n"
    "        if report.flip_unplaced:\n"
    "            print(slug, report.note)\n" + RUNS.format("forwards")
)
#: A return under a condition AFTER the call skips nothing before it.
RETURN_AFTER_THE_CALL = (
    "def forwards(apps, schema_editor):\n"
    '    apply_version(apps, schema_editor, "widget", to_version=2)\n'
    "    if not apps:\n"
    "        return\n" + RUNS.format("forwards")
)
#: A loop that can skip a row: the table names the version and the loop need not reach it.
LOOP_THAT_SKIPS = (
    '_VERSIONS = (("widget", 2),)\n'
    "def forwards(apps, schema_editor):\n"
    "    for slug, version in _VERSIONS:\n"
    "        if slug.startswith('g'):\n"
    "            apply_version(apps, schema_editor, slug, to_version=version)\n" + RUNS.format("forwards")
)
#: The forward callable is not a module-level function the guard can open.
A_LAMBDA = RUNS.format('lambda apps, schema_editor: apply_version(apps, schema_editor, "widget", to_version=2)')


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
    assert len(problems) == 1 and "cannot count" in problems[0] and "0002_computed.py" in problems[0]


@pytest.mark.spec("req-grid-entity-model-version-35")
@pytest.mark.parametrize(
    "source",
    [
        NEVER_RUN,
        ONLY_REVERSE,
        IN_A_HELPER,
        A_LAMBDA,
        NESTED_UNCALLED,
        NESTED_CALLED,
        CONDITIONAL,
        AFTER_RETURN,
        LOOP_THAT_SKIPS,
        AFTER_A_CONDITIONAL_RETURN,
        AFTER_A_CONDITIONAL_RAISE,
        AFTER_A_TRY_THAT_RETURNS,
        AFTER_A_LOOP_THAT_RETURNS,
        LOOP_THAT_CONTINUES,
        LOOP_THAT_BREAKS,
        LOOP_THAT_REBINDS,
        A_GENERATOR,
    ],
    ids=[
        "operations-do-not-run-it",
        "only-in-the-reverse",
        "in-a-helper",
        "forward-is-a-lambda",
        "nested-function-never-called",
        "nested-function-called",
        "under-a-condition",
        "after-a-return",
        "loop-that-can-skip-a-row",
        "after-a-conditional-return",
        "after-a-conditional-raise",
        "after-a-try-whose-handler-returns",
        "after-a-loop-that-returns",
        "table-loop-that-continues",
        "table-loop-that-breaks",
        "table-loop-that-rebinds-the-type",
        "forward-is-a-generator",
    ],
)
def test_a_call_django_does_not_run_forwards_applies_nothing(tmp_path: Path, source: str) -> None:
    """A call that exists is not a call that runs: the version stays unapplied, and the file is named."""
    links = {"widget": TypeLinks({2: Step(_unchanged)})}
    problems = guard.app_problems("an_app", links, _migrations(tmp_path, **{"0002_widget": source}))
    assert any("widget declares a step to version 2" in p for p in problems), problems
    assert any("0002_widget.py" in p and "cannot count" in p for p in problems), problems


@pytest.mark.spec("req-grid-entity-model-version-35")
def test_a_call_whose_report_is_kept_still_counts(tmp_path: Path) -> None:
    """The report under a name, statements after the call, a return after it: every run reached the call."""
    links = {
        "widget": TypeLinks({2: Step(_unchanged), 3: Step(_unchanged)}),
        "gadget": TypeLinks({2: Step(_unchanged)}),
    }
    migrations = _migrations(tmp_path, **{"0002_widget": REPORT_KEPT, "0003_table": REPORT_KEPT_IN_A_TABLE_LOOP})
    assert guard.app_problems("an_app", links, migrations) == []
    only = {"widget": TypeLinks({2: Step(_unchanged)})}
    later = tmp_path / "later"
    later.mkdir()
    assert guard.app_problems("an_app", only, _migrations(later, **{"0002_widget": RETURN_AFTER_THE_CALL})) == []


@pytest.mark.spec("req-grid-entity-model-version-35")
def test_cores_own_versions_are_all_applied() -> None:
    assert guard.core_problems() == []
