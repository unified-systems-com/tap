"""The write matrix, areas B and C (Issue# 1600 - tap): scenarios that wait on features not built.

Area B is parallel import inside a run (``ctx.submit_grift_batches``,
req-tap-cares-collector-parallel). Area C is a cancel or a deadline during that call, and what a
component's own threads may learn of it (req-tap-cares-cancel-parallel-import,
req-tap-cares-cancel-threads). Their scenarios are data in ``tap_cares/write_matrix``, in the
format of ``tap_grid/write_matrix`` and read by its loader, and each carries ``pending`` with the
requirement it waits on.

Nothing here calls an interface that does not exist. Each scenario is one pytest case that is an
expected failure while the surface its requirement adds is absent from ``tap_cares``. The day that
surface is defined the case fails as a stale tag, which is the prompt to build the family's runner
on the scheduler kits and remove the tag. So the scenarios cannot be forgotten, and they cannot
read as coverage either.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

import pytest

import tap_cares
from tap_grid.write_matrix import loader
from tap_grid.write_matrix.loader import Scenario, load_corpus

CARES = Path(tap_cares.__file__).resolve().parent
CORPUS = load_corpus(CARES / "write_matrix")
#: The scenarios still waiting. A scenario with no `pending` is built and run by its family's runner
#: (`test_write_matrix_parallel_import.py`).
SCENARIOS = [s for s in CORPUS if s.pending is not None]
MATRIX = Path(loader.__file__).resolve().parent / "MATRIX.md"

#: What each awaited requirement adds to tap_cares, as the definitions its spec names. A scenario's
#: feature has landed when every one of them is defined somewhere in tap_cares outside its tests.
SURFACES: dict[str, tuple[str, ...]] = {
    "req-tap-cares-collector-parallel": ("submit_grift_batches",),
    "req-tap-cares-cancel-parallel-import": ("submit_grift_batches", "check_cancel"),
    "req-tap-cares-cancel-threads": ("check_cancel", "cancel_event"),
}


def _defined_names(source: str) -> set[str]:
    """Every function, class, assigned name and assigned attribute a module's code defines.

    Read from the syntax tree, so a name in a comment or a docstring does not count and a
    definition does however it is spaced.
    """
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.Assign | ast.AnnAssign | ast.AugAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
                elif isinstance(target, ast.Attribute):
                    names.add(target.attr)
    return names


def _defined_in_tap_cares(name: str) -> bool:
    for path in sorted(CARES.rglob("*.py")):
        relative = path.relative_to(CARES)
        if "tests" in relative.parts or "migrations" in relative.parts:
            continue
        if name in _defined_names(path.read_text(encoding="utf-8")):
            return True
    return False


def _params() -> list[Any]:
    return [pytest.param(s, id=f"{s.id} {s.family}: {s.name}") for s in SCENARIOS]


def test_the_scan_reads_tap_cares() -> None:
    """The probe that decides "not built" must be able to find something that is built."""
    assert _defined_in_tap_cares("submit_grift"), "the scan read nothing, so every scenario would stay pending"


def test_the_scan_counts_definitions_and_not_mentions() -> None:
    mentioned = '"""Calls submit_grift_batches one day."""\n# def submit_grift_batches(\nx = 1\n'
    assert "submit_grift_batches" not in _defined_names(mentioned)
    assert "submit_grift_batches" in _defined_names("class C:\n    def submit_grift_batches (self):\n        pass\n")
    assert "cancel_event" in _defined_names("class C:\n    def __init__(self):\n        self.cancel_event = None\n")


def test_every_scenario_waits_on_a_requirement_the_matrix_knows() -> None:
    assert {s.area for s in CORPUS} == {"B", "C"}
    assert {s.family for s in CORPUS} == {"parallel_import", "cancel"}
    for scenario in SCENARIOS:
        assert scenario.waits_on_a_feature, f"{scenario.id} must name the requirement it waits on"
        assert scenario.pending in SURFACES, f"{scenario.id} waits on {scenario.pending}, which names no surface here"


def test_the_ids_are_the_matrix_order_with_no_gap() -> None:
    for area in ("B", "C"):
        ids = sorted(s.id for s in CORPUS if s.area == area)
        assert ids == [f"{area}-{n:02d}" for n in range(1, len(ids) + 1)]


def test_the_most_likely_situations_come_first_in_every_file() -> None:
    order = {"common": 0, "occasional": 1, "rare": 2}
    for family in ("parallel_import", "cancel"):
        ranks = [order[s.likelihood] for s in CORPUS if s.family == family]
        assert ranks == sorted(ranks), f"{family}: a rarer situation is listed before a likelier one"


def test_the_matrix_document_lists_every_scenario_and_no_other() -> None:
    found = re.findall(r"^\| ([BC]-\d\d) \|.*\| (built|pending[^|]*) \|[^|]*\|$", MATRIX.read_text("utf-8"), re.M)
    assert len(found) == len({row_id for row_id, _status in found}), "a scenario has two rows in the table"
    rows = dict(found)
    assert set(rows) == {s.id for s in CORPUS}
    for scenario in CORPUS:
        status = "built" if scenario.pending is None else f"pending: {scenario.pending}"
        assert rows[scenario.id].strip() == status, scenario.id


def test_every_covers_entry_names_a_requirement_that_exists() -> None:
    known: set[str] = set()
    for name in ("spec-tap-cares-collector.md", "spec-tap-cares-run-cancel.md"):
        known |= set(re.findall(r"\| (req-[a-z0-9-]+) \|", (CARES / "specs" / name).read_text(encoding="utf-8")))
    assert {"req-tap-cares-collector-parallel-1", "req-tap-cares-cancel-threads-1"} <= known, "the scan read nothing"
    cited = {rid for s in CORPUS for rid in (*s.covers, *([s.pending] if s.pending else []))}
    assert sorted(cited - known) == [], "scenarios cite requirements the specs do not have"


def test_every_acceptance_criterion_of_the_awaited_requirements_has_a_scenario() -> None:
    """The matrix exists so no criterion of the three requirements is left without a situation."""
    # Read from the specs, so a criterion added to one of the three later is wanted at once.
    wanted: set[str] = set()
    for name in ("spec-tap-cares-collector.md", "spec-tap-cares-run-cancel.md"):
        text = (CARES / "specs" / name).read_text(encoding="utf-8")
        for requirement in SURFACES:
            wanted |= set(re.findall(rf"\| ({re.escape(requirement)}-\d+) \|", text))
    assert {"req-tap-cares-collector-parallel-9", "req-tap-cares-cancel-threads-2"} <= wanted, "the scan read nothing"
    covered = {rid for s in CORPUS for rid in s.covers}
    assert sorted(wanted - covered) == []


@pytest.mark.parametrize("scenario", _params())
def test_scenario(scenario: Scenario) -> None:
    wanted = (*SURFACES[scenario.pending or ""], *scenario.raw.get("needs", ()))
    waiting_on = [name for name in wanted if not _defined_in_tap_cares(name)]
    if waiting_on:
        pytest.xfail(f"pending {scenario.pending}: not built ({', '.join(waiting_on)} is not defined in tap_cares)")
    pytest.fail(
        f"{scenario.id} waits on {scenario.pending}, and everything it names is now defined in tap_cares: "
        "run the scenario for real in its family's runner, and remove the tag"
    )


def test_a_built_scenario_belongs_to_a_family_that_has_a_runner() -> None:
    """A row marked built and run nowhere would read as coverage. Only these families have a runner."""
    runners = {"parallel_import": "test_write_matrix_parallel_import.py"}
    for scenario in CORPUS:
        if scenario.pending is None:
            assert scenario.family in runners, f"{scenario.id} is marked built and no runner runs {scenario.family}"
            assert (CARES / "tests" / runners[scenario.family]).exists()


def test_a_pending_scenario_waits_on_something_that_does_not_exist_yet() -> None:
    """A requirement built in stages: each pending scenario must still name a definition to come."""
    for scenario in SCENARIOS:
        wanted = (*SURFACES[scenario.pending or ""], *scenario.raw.get("needs", ()))
        assert any(not _defined_in_tap_cares(name) for name in wanted), scenario.id
