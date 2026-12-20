"""Ratchet-baseline ownership (`req-dev-validation-baseline-owner`, tap#2070).

The header check and the harvest are pure reads, tested here offline. The nightly's GitHub loop is
a workflow step, run under a stub `gh` in `tap/tests/test_ci_shared_actions.py`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest

from tap.baseline_owners import harvest, header_owner, header_problems, is_citation, module_citations
from tap.guards.base import CeilingRatchet
from tap.guards.baseline_owners import BaselineOwnersGuard, core_ratchet_baselines

REPO_ROOT = Path(__file__).resolve().parents[2]


# --- -1: every baseline carries an owner header ----------------------------------------------


@pytest.mark.spec("req-dev-validation-baseline-owner-1")
def test_every_committed_baseline_carries_a_well_formed_owner() -> None:
    BaselineOwnersGuard().check()


@pytest.mark.spec("req-dev-validation-baseline-owner-1")
@pytest.mark.parametrize(
    ("text", "owner", "problem"),
    [
        ("# head\n# Baseline-owner: o/r#1  (free text)\nentry\n", "o/r#1", None),
        ("# head\n# Baseline-owner: none  (empty)\n", None, None),
        ("# head only\nentry\n", None, "it has 0"),
        ("# head\n# Baseline-owner: o/r#1\n# Baseline-owner: o/r#2\nentry\n", None, "it has 2"),
        ("# head\n\n# Baseline-owner: o/r#1\nentry\n", None, "outside the leading comment block"),
        ("# head\nentry\n# Baseline-owner: o/r#1\n", None, "outside the leading comment block"),
        ("# Baseline-owner: tap#1\nentry\n", None, "neither `none` nor a full"),
        ("# Baseline-owner: per-entry\nentry\n", None, "neither `none` nor a full"),
        ("# Baseline-owner:\nentry\n", None, "neither `none` nor a full"),
        ("# Baseline-owner: none\nentry\n", None, "freezes 1 entr"),
        ("# Baseline-owner: o/r#1\n# no entries\n", None, "is drained"),
    ],
)
def test_the_owner_header(text: str, owner: str | None, problem: str | None) -> None:
    got_owner, got_problem = header_owner(text)
    assert got_owner == owner
    assert (got_problem is None) if problem is None else (problem in (got_problem or ""))


@pytest.mark.spec("req-dev-validation-baseline-owner-1")
def test_a_baseline_that_does_not_exist_fails(tmp_path: Path) -> None:
    (tmp_path / "ok.txt").write_text("# Baseline-owner: none\n")
    assert header_problems([tmp_path / "ok.txt", tmp_path / "gone.txt"], tmp_path) == ["gone.txt: does not exist"]


class _CoreRatchet:
    baseline_path = Path("/elsewhere/core.txt")


class _PluginRatchet:
    baseline_path = Path("/elsewhere/plugin.txt")


_PluginRatchet.__module__ = "json"  # defined by a module outside this repository


@pytest.mark.spec("req-dev-validation-baseline-owner-1")
def test_a_core_ratchet_baseline_is_checked_wherever_it_lives() -> None:
    ratchets = cast(list[CeilingRatchet], [_CoreRatchet(), _PluginRatchet()])
    assert core_ratchet_baselines(ratchets) == [Path("/elsewhere/core.txt")]


# --- -2: citations are full ------------------------------------------------------------------


@pytest.mark.spec("req-dev-validation-baseline-owner-2")
@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("unified-systems-com/tap#2070", True),
        ("tap#2070", False),
        ("#2070", False),
        ("unified-systems-com/tap#0", False),
        ("unified-systems-com/tap#12 and more", False),
        (None, False),
    ],
)
def test_a_citation_is_a_full_owner_repo_number(text: Any, ok: bool) -> None:
    assert is_citation(text) is ok


# --- -3: in-code owners are harvested, no registry --------------------------------------------


@pytest.mark.spec("req-dev-validation-baseline-owner-3")
def test_skip_and_xfail_reasons_and_module_constants_are_harvested() -> None:
    # Local to this function, so the harvest of this very file does not cite these made-up issues.
    module = '''"""Docstring citing o/docstring#1 is not harvested."""
import pytest

FROZEN_OWNER = "o/constant#2"
LABEL: str = f"see o/fstring#3 for {FROZEN_OWNER}"
# o/comment#4 is not harvested


@pytest.mark.xfail(strict=True, reason="o/xfail#5: why")
def test_a() -> None:
    local = "o/local#6"
    pytest.skip(f"o/skip#7 {local}")


@pytest.mark.skipif(True, reason="tap#8 shorthand is not a citation")
@pytest.mark.parametrize("x", [pytest.param(1, marks=pytest.mark.xfail(reason="o/param#9"))])
def test_b(x: int) -> None:
    pass
'''
    assert module_citations(module) == [
        (4, "o/constant#2"),
        (5, "o/fstring#3"),
        (9, "o/xfail#5"),
        (12, "o/skip#7"),
        (16, "o/param#9"),
    ]


@pytest.mark.spec("req-dev-validation-baseline-owner-3")
def test_the_tree_harvest_finds_the_in_code_owners() -> None:
    cited = {(c, where.rsplit(":", 1)[0]) for c, where in harvest(REPO_ROOT)}
    assert ("unified-systems-com/tap#1552", "tap_grid/tests/test_gryphon.py") in cited
    assert ("unified-systems-com/tap#1946", "tap_grid/tests/test_reverse_names.py") in cited
    assert ("unified-systems-com/tap#2076", "tap_viz/tests/test_models.py") in cited
    assert ("unified-systems-com/tap#2071", "tap/guards/baselines/mypy.txt (Baseline-owner)") in cited
    assert not [c for c, _ in cited if c.endswith("/tap#590")], "the closed tap#590 constant is gone"


def _repo(tmp_path: Path, entries: list[dict[str, str]]) -> Path:
    (tmp_path / "tap/guards/baselines").mkdir(parents=True)
    (tmp_path / "tap/tests").mkdir(parents=True)
    (tmp_path / "tap/tests/_json_file_baseline.txt").write_text("# Baseline-owner: none\n")
    (tmp_path / "tap_boot").mkdir()
    (tmp_path / "tap_boot/tap_boot.cold_boot_gate_known_broken.json").write_text(json.dumps({"entries": entries}))
    return tmp_path


@pytest.mark.spec("req-dev-validation-baseline-owner-1")
def test_a_malformed_header_fails_the_harvest_rather_than_dropping_its_owner(tmp_path: Path) -> None:
    repo = _repo(tmp_path, [])
    (repo / "tap/guards/baselines/x.txt").write_text("# Baseline-owner: tap#5\nentry\n")
    with pytest.raises(ValueError, match="x.txt"):
        harvest(repo)


@pytest.mark.spec("req-dev-validation-baseline-owner-5")
def test_a_core_ratchet_baseline_the_nightly_would_not_read_fails_the_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    import tap.guards.baseline_owners
    import tap.guards.discovery

    monkeypatch.setattr(tap.guards.discovery, "discover_guards", lambda: [_CoreRatchet()])
    monkeypatch.setattr(tap.guards.baseline_owners, "CeilingRatchet", _CoreRatchet)
    with pytest.raises(AssertionError, match="nightly would never check its owner"):
        BaselineOwnersGuard().check()


@pytest.mark.spec("req-dev-validation-baseline-owner-3")
def test_a_test_module_the_harvest_cannot_parse_fails_it(tmp_path: Path) -> None:
    repo = _repo(tmp_path, [])
    (repo / "tap/tests/test_broken.py").write_text("def broken(:\n")
    with pytest.raises(SyntaxError):
        harvest(repo)


# --- -4: known-broken entries cite their issue --------------------------------------------------


@pytest.mark.spec("req-dev-validation-baseline-owner-4")
def test_the_harvest_refuses_a_known_broken_entry_without_an_issue(tmp_path: Path) -> None:
    repo = _repo(tmp_path, [{"step": "health", "reason": "r", "issue": "tap#5"}])
    with pytest.raises(ValueError, match=r"entries\[0\]"):
        harvest(repo)


@pytest.mark.spec("req-dev-validation-baseline-owner-4")
def test_the_cold_boot_gate_refuses_a_known_broken_entry_without_an_issue(tmp_path: Path) -> None:
    from django.core.management.base import CommandError

    from tap_boot.management.commands.cold_boot_gate import Command

    manifest = tmp_path / "m.json"
    for issue in ({}, {"issue": "tap#5"}):
        manifest.write_text(json.dumps({"entries": [{"step": "health", "reason": "r", **issue}]}))
        with pytest.raises(CommandError, match="issue"):
            Command()._load_known_broken(manifest)
    manifest.write_text(json.dumps({"entries": [{"step": "health", "reason": "r", "issue": "o/r#5"}]}))
    assert Command()._load_known_broken(manifest) == {"health": "r"}


# --- -7: a sync keeps the owner ---------------------------------------------------------------


@pytest.mark.spec("req-dev-validation-baseline-owner-7")
def test_sync_mypy_keeps_the_owner_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import tap.guards.mypy as mypy_guard
    from tap_boot.management.commands.guards import Command

    path = tmp_path / "mypy.txt"
    path.write_text("# old\n# Baseline-owner: o/r#1  (why)\nx.py:a:1\n")
    monkeypatch.setattr(mypy_guard, "BASELINE_PATH", path)
    monkeypatch.setattr(mypy_guard, "mypy_error_counts", lambda: {"y.py:b": 2})
    Command()._sync_mypy()
    assert header_owner(path.read_text()) == ("o/r#1", None)
    assert path.read_text().splitlines()[-2:] == ["# Baseline-owner: o/r#1  (why)", "y.py:b:2"]
