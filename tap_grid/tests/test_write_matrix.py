"""The write matrix, area A, run (Issue# 1600 - tap): the buffered write engine against ``per_row``.

One pytest case per single-connection scenario of ``tap_grid/write_matrix/scenarios``. A scenario
passes when (a) the reference run under ``TAP_GRID_WRITE_ENGINE=per_row`` reports what the
scenario's hand-authored expectation and the reference model say it must, and (b) the run under
``auto``, from the same starting grid, reports the same results, lets every hook and receiver read
the same grid, and leaves the same rows in every table, generated ids and write-time timestamps
excepted. The two-writer scenarios need real commits and run in
``test_write_matrix_concurrency.py``.

A scenario marked ``pending`` on a named issue is an expected failure only when those assertions
mismatch; a scenario file the loader refuses is a collection error, and a pending scenario that
holds fails as a stale tag.

The corpus and what it must hold are specified by req-grid-service-batch-matrix. No test here
carries a spec marker yet: the criteria stay Proposed until each is marked on the test that holds it.
"""

from __future__ import annotations

import ast
import logging
import re
from pathlib import Path
from typing import Any

import pytest

import tap_grid
from tap.jsonfiles import JsonFileError
from tap_grid.tests import write_matrix_kit as kit
from tap_grid.write_matrix import loader
from tap_grid.write_matrix.loader import MatrixError, Scenario, load_corpus, load_file

SCENARIOS = load_corpus()
SINGLE_CONNECTION = [s for s in SCENARIOS if s.writers is None]
FAMILIES = {"load", "repeats", "windows", "behaviour", "failures", "dry_run", "chunks", "grift", "writers"}
MATRIX = Path(loader.__file__).resolve().parent / "MATRIX.md"


def _params(scenarios: list[Scenario]) -> list[Any]:
    return [pytest.param(s, id=f"{s.id} {s.family}: {s.name}") for s in scenarios]


def test_the_corpus_is_area_a_with_every_family_present() -> None:
    assert {s.area for s in SCENARIOS} == {"A"}, "areas B and C live with tap_cares"
    assert {s.family for s in SCENARIOS} == FAMILIES


def test_the_ids_are_the_matrix_order_with_no_gap() -> None:
    """The id is the row of MATRIX.md, and the files are read in the order the matrix lists them."""
    ids = sorted(s.id for s in SCENARIOS)
    assert ids == [f"A-{n:02d}" for n in range(1, len(ids) + 1)]


def test_the_matrix_document_lists_every_scenario_and_no_other() -> None:
    """A row that names no scenario reads as coverage: the table and the corpus must be the same set."""
    found = re.findall(r"^\| (A-\d\d) \|.*\| (built|pending[^|]*) \|[^|]*\|$", MATRIX.read_text("utf-8"), re.M)
    assert len(found) == len({row_id for row_id, _status in found}), "a scenario has two rows in the table"
    rows = dict(found)
    assert set(rows) == {s.id for s in SCENARIOS}
    for scenario in SCENARIOS:
        status = rows[scenario.id].strip()
        assert status == ("built" if scenario.pending is None else f"pending: {scenario.pending}"), scenario.id


def test_every_covers_entry_names_a_requirement_that_exists() -> None:
    """A citation that does not resolve reads as verification: every id a scenario serves must be a
    row of the batch spec, and the scan must have read it."""
    spec = Path(tap_grid.__file__).resolve().parent / "specs" / "spec-grid-service-batch.md"
    known = set(re.findall(r"\| (req-[a-z0-9-]+) \|", spec.read_text(encoding="utf-8")))
    assert "req-grid-service-batch-setbased-16" in known, "the scan read nothing"
    unknown = sorted({rid for s in SCENARIOS for rid in s.covers if rid not in known})
    assert unknown == [], f"scenarios cite requirements the spec does not have: {unknown}"


def test_the_most_likely_situations_come_first_in_every_file() -> None:
    order = {"common": 0, "occasional": 1, "rare": 2}
    for family in FAMILIES:
        ranks = [order[s.likelihood] for s in SCENARIOS if s.family == family]
        assert ranks == sorted(ranks), f"{family}: a rarer situation is listed before a likelier one"


def test_every_dimension_of_the_matrix_has_a_scenario() -> None:
    """The dimensions MATRIX.md crosses, each met by at least one scenario."""
    verbs = {op["verb"] for s in SCENARIOS for step in s.all_steps() for op in step["ops"]}
    assert verbs == {"create_node", "patch_node", "replace_node", "delete_node", "create_edge", "delete_edge"}
    ops = [op for s in SCENARIOS for step in s.all_steps() for op in step["ops"]]
    assert any(op.get("cascade") == "contained" for op in ops)
    assert any("collected" in op for op in ops)
    assert any("expected_version" in op for op in ops)
    assert {f["at"] for s in SCENARIOS for f in s.faults} == {"event_insert", "history_insert", "consistency"}
    assert {b["kind"] for s in SCENARIOS for b in s.behaviours} == {"receiver", "hook"}
    assert {b["on"].split(":")[0] for s in SCENARIOS for b in s.behaviours} >= {"batch_event", "history", "spine"}
    assert any(step.get("dry_run") for s in SCENARIOS for step in s.steps)
    assert any("chunk_rows" in s.settings for s in SCENARIOS)
    assert any(s.caller == "grift_import" for s in SCENARIOS)
    assert any(s.writers is not None and s.writers["must_block"] for s in SCENARIOS)
    assert any(s.writers is not None and not s.writers["must_block"] for s in SCENARIOS)


def _one_scenario_file(tmp_path: Path, scenario: str) -> Path:
    path = tmp_path / "probe.matrix.toml"
    path.write_text(
        'family = "probe"\narea = "A"\ndescription = "a file the loader must judge"\n\n[[scenarios]]\n'
        'id = "A-01"\nname = "probe"\nlikelihood = "common"\nwhy = "w"\nmust_hold = "m"\n'
        'covers = ["req-grid-service-batch-setbased-18"]\n' + scenario,
        encoding="utf-8",
    )
    return path


CREATE_A = '{ verb = "create_node", id = "a", type = "grid_fixtures__node", props = { name = "a", kind = "up" } }'


def test_the_loader_refuses_a_file_that_does_not_fit_the_schema(tmp_path: Path) -> None:
    path = _one_scenario_file(
        tmp_path,
        'steps = [{ batch = "b1", ops = [{ verb = "upsert_node", id = "a" }] }]\n'
        'expect = [{ success = true, ops = ["create"] }]\n',
    )
    with pytest.raises(JsonFileError, match="schema validation failed"):
        load_file(path)


def test_the_kit_and_the_tests_reach_the_engine_through_the_public_surface_only() -> None:
    """The write buffer's internals are still moving, and a test that read them would pin them."""
    here = Path(__file__).resolve().parent
    files = [here / "write_matrix_kit.py", here / "test_write_matrix.py", here / "test_write_matrix_concurrency.py"]
    imported: set[str] = set()
    for path in files:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
                imported.update(f"{node.module}.{alias.name}" for alias in node.names)
            elif isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
    assert "tap_grid.services.write_batch" in imported and "tap_grid.grift.grift_import" in imported
    private = sorted(name for name in imported if name.startswith("tap_grid.write_buffer") or "._" in name)
    assert private == [], f"the matrix reads the pipeline's internals: {private}"


def test_the_loader_accepts_an_expectation_the_model_agrees_with(tmp_path: Path) -> None:
    path = _one_scenario_file(
        tmp_path,
        f'steps = [{{ batch = "b1", ops = [{CREATE_A}, {{ verb = "patch_node", id = "a", props = {{ kind = "up" }} }}] }}]\n'
        'expect = [{ success = true, ops = ["create", "observe"] }]\n',
    )
    (scenario,) = load_file(path)
    assert scenario.model is not None and scenario.model.state("a") == "live"


@pytest.mark.parametrize(
    ("body", "complaint"),
    [
        pytest.param(
            f'steps = [{{ batch = "b1", ops = [{CREATE_A}, {{ verb = "patch_node", id = "a", props = {{ kind = "up" }} }}] }}]\n'
            'expect = [{ success = true, ops = ["create", "update"] }]\n',
            "disagree",
            id="an unchanged patch written down as a change",
        ),
        pytest.param(
            f'steps = [{{ batch = "b1", ops = [{CREATE_A}, {{ verb = "patch_node", id = "ghost", props = {{ kind = "x" }} }}] }}]\n'
            'expect = [{ success = true, ops = ["create", "update"] }]\n',
            "disagree",
            id="a failed batch written down as a success",
        ),
        pytest.param(
            f'steps = [{{ batch = "b1", ops = [{CREATE_A}] }}]\nexpect = []\n',
            "expect has 0 entries for 1 calls",
            id="a call with no expectation",
        ),
        pytest.param(
            f'steps = [{{ batch = "b1", ops = [{CREATE_A}, {{ verb = "create_edge", id = "e", from = "a", to = "nowhere" }}] }}]\n'
            'expect = [{ success = true, ops = ["create", "link"] }]\n',
            "names no node",
            id="an edge onto a node the scenario never wrote",
        ),
        pytest.param(
            f'steps = [{{ batch = "b1", ops = [{CREATE_A}] }}]\n'
            'faults = [{ at = "event_insert", entity = "zz" }]\n'
            'expect = [{ success = true, ops = ["create"] }]\n',
            "names nothing the scenario writes",
            id="a fault on an object the scenario never writes",
        ),
        pytest.param(
            "call = { workers = 2, documents = [] }\noutcome = {}\n",
            "area A scenario",
            id="an area B shape in an area A file",
        ),
        pytest.param(
            f'pending = "req-grid-service-batch-setbased"\nsteps = [{{ batch = "b1", ops = [{CREATE_A}] }}]\n'
            'expect = [{ success = true, ops = ["create"] }]\n',
            "not on a requirement",
            id="an area A scenario excused by a requirement tag",
        ),
    ],
)
def test_the_loader_refuses_a_scenario_it_cannot_stand_behind(tmp_path: Path, body: str, complaint: str) -> None:
    with pytest.raises(MatrixError, match=complaint):
        load_file(_one_scenario_file(tmp_path, body))


@pytest.mark.django_db
@pytest.mark.parametrize("scenario", _params(SINGLE_CONNECTION))
def test_scenario(scenario: Scenario) -> None:
    reference = kit.run_and_undo(scenario, kit.REFERENCE)
    candidate = kit.run_and_undo(scenario, kit.UNDER_TEST)
    kit.judge(scenario, reference, candidate)


@pytest.mark.django_db
def test_the_fallback_is_seen_however_logging_was_left(monkeypatch: pytest.MonkeyPatch) -> None:
    """Issue# 1843 - tap: a test that left ``tap_grid`` not propagating, as production's logging config
    does, failed A-29/31/46 in every later test on that worker, because the kit listened on the root."""
    monkeypatch.setattr(logging.getLogger("tap_grid"), "propagate", False)
    (scenario,) = [s for s in SINGLE_CONNECTION if s.id == "A-29"]
    reference = kit.run_and_undo(scenario, kit.REFERENCE)
    candidate = kit.run_and_undo(scenario, kit.UNDER_TEST)
    assert candidate.fallback_logged
    kit.judge(scenario, reference, candidate)
