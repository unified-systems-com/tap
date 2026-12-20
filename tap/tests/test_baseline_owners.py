"""Ratchet-baseline ownership (`req-dev-validation-baseline-owner`, tap#2070).

The offline half is a pure parse. The nightly half takes the GitHub lookup as an argument, so
every verdict, including a lookup that could not be made, is decided here with no network.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from tap.baseline_owners import (
    PER_ENTRY,
    Citation,
    IssueRef,
    IssueState,
    LookupFailed,
    collect,
    main,
    parse_in_code_baseline,
    parse_issue_ref,
    parse_json_manifest,
    parse_text_baseline,
    resolve,
    text_baselines,
)
from tap.ratchet import read_baseline_set, split_baseline_line

REPO_ROOT = Path(__file__).resolve().parents[2]
TAP_2070 = IssueRef("unified-systems-com", "tap", 2070)


def _text(owner: str | None, *entries: str) -> str:
    head = ["# a baseline"] + ([f"# Baseline-owner: {owner}  (free text after the owner)"] if owner else [])
    return "\n".join(head + list(entries)) + "\n"


# --- -1: every baseline declares its owner ---------------------------------------------------


@pytest.mark.spec("req-dev-validation-baseline-owner-1")
def test_the_committed_baselines_all_declare_a_well_formed_owner():
    citations, problems = collect(REPO_ROOT)
    assert problems == []
    assert citations, "the tree carries owned baselines; an empty citation set means the registry read nothing"


@pytest.mark.spec("req-dev-validation-baseline-owner-1")
def test_a_text_baseline_with_no_owner_line_fails():
    _, problems = parse_text_baseline("b.txt", "# header only\nsome-entry\n")
    assert len(problems) == 1 and "declares no owner" in problems[0].message


@pytest.mark.spec("req-dev-validation-baseline-owner-1")
def test_an_empty_baseline_still_declares_its_owner():
    _, problems = parse_text_baseline("b.txt", "# header only\n")
    assert "declares no owner" in problems[0].message


@pytest.mark.spec("req-dev-validation-baseline-owner-1")
def test_two_owner_lines_fail():
    text = "# Baseline-owner: per-entry\n# Baseline-owner: unified-systems-com/tap#1\n"
    _, problems = parse_text_baseline("b.txt", text)
    assert "more than one owner" in problems[0].message


@pytest.mark.spec("req-dev-validation-baseline-owner-1")
def test_a_per_entry_baseline_names_each_entry_without_a_citation():
    text = _text(PER_ENTRY, "a::x  # unified-systems-com/tap#2070", "b::y", "c::z  # see the thread")
    citations, problems = parse_text_baseline("b.txt", text)
    assert [c.entry for c in citations] == ["a::x"]
    assert [(p.line, "`b::y`" in p.message, "`c::z`" in p.message) for p in problems] == [
        (4, True, False),
        (5, False, True),
    ]


@pytest.mark.spec("req-dev-validation-baseline-owner-1")
def test_a_known_broken_entry_needs_an_issue():
    good = {"step": "health", "reason": "r", "issue": "unified-systems-com/tap#2070"}
    bad = {"step": "collector:cycle", "reason": "r"}
    citations, problems = parse_json_manifest("m.json", json.dumps({"entries": [good, bad]}))
    assert [c.entry for c in citations] == ["health"]
    assert len(problems) == 1 and "collector:cycle" in problems[0].message


@pytest.mark.spec("req-dev-validation-baseline-owner-1")
def test_the_cold_boot_gate_refuses_a_known_broken_entry_without_an_issue(tmp_path):
    from django.core.management.base import CommandError

    from tap_boot.management.commands.cold_boot_gate import Command

    manifest = tmp_path / "m.json"
    manifest.write_text(json.dumps({"entries": [{"step": "health", "reason": "r"}]}))
    with pytest.raises(CommandError, match="issue"):
        Command()._load_known_broken(manifest)
    manifest.write_text(json.dumps({"entries": [{"step": "health", "reason": "r", "issue": "tap#5"}]}))
    with pytest.raises(CommandError, match="issue"):
        Command()._load_known_broken(manifest)
    manifest.write_text(
        json.dumps({"entries": [{"step": "health", "reason": "r", "issue": "unified-systems-com/tap#5"}]})
    )
    assert Command()._load_known_broken(manifest) == {"health": "r"}


@pytest.mark.spec("req-dev-validation-baseline-owner-1")
def test_an_in_code_baseline_needs_its_owner_constant():
    with_owner = 'FROZEN_OWNER = "unified-systems-com/tap#1946"\nFROZEN = frozenset({"a"})\n'
    citations, problems = parse_in_code_baseline("t.py", "FROZEN", with_owner)
    assert problems == [] and citations[0].issue == IssueRef("unified-systems-com", "tap", 1946)

    _, problems = parse_in_code_baseline("t.py", "FROZEN", 'FROZEN = frozenset({"a"})\n')
    assert "FROZEN_OWNER" in problems[0].message

    _, problems = parse_in_code_baseline("t.py", "FROZEN", "FROZEN_OWNER = OTHER\nFROZEN = set()\n")
    assert "string literal" in problems[0].message

    _, problems = parse_in_code_baseline("t.py", "GONE", "FROZEN = set()\n")
    assert "IN_CODE_BASELINES" in problems[0].message


# --- -2: citations are full and well formed --------------------------------------------------


@pytest.mark.spec("req-dev-validation-baseline-owner-2")
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("unified-systems-com/tap#2070", TAP_2070),
        ("  unified-systems-com/tap#2070  ", TAP_2070),
        ("some-org/some.repo_x#7", IssueRef("some-org", "some.repo_x", 7)),
        ("tap#2070", None),
        ("#2070", None),
        ("2070", None),
        ("unified-systems-com/tap#0", None),
        ("unified-systems-com/tap#2070 trailing", None),
        ("https://github.com/unified-systems-com/tap/issues/2070", None),
    ],
)
def test_parse_issue_ref(text, expected):
    assert parse_issue_ref(text) == expected


@pytest.mark.spec("req-dev-validation-baseline-owner-2")
def test_a_shorthand_or_malformed_owner_fails():
    for owner in ("tap#2070", "nobody", "unified-systems-com/tap"):
        _, problems = parse_text_baseline("b.txt", _text(owner, "entry"))
        assert "neither" in problems[0].message, owner


@pytest.mark.spec("req-dev-validation-baseline-owner-2")
def test_a_per_entry_shorthand_citation_fails():
    _, problems = parse_text_baseline("b.txt", _text(PER_ENTRY, "entry  # tap#2070"))
    assert "does not start with one" in problems[0].message


# --- -3: citations never move the key --------------------------------------------------------


@pytest.mark.spec("req-dev-validation-baseline-owner-3")
@pytest.mark.parametrize(
    ("line", "entry", "comment"),
    [
        ("a/b.py::f::getLogger::getlogger-arg#b409fd660ff1", "a/b.py::f::getLogger::getlogger-arg#b409fd660ff1", None),
        (
            "a/b.py::f::getLogger::getlogger-arg#b409  # unified-systems-com/tap#1 why",
            "a/b.py::f::getLogger::getlogger-arg#b409",
            "unified-systems-com/tap#1 why",
        ),
        ("req-x-y\t# o/r#3", "req-x-y", "o/r#3"),
        ("  tap/x.py:attr-defined:2  ", "tap/x.py:attr-defined:2", None),
    ],
)
def test_split_baseline_line(line, entry, comment):
    assert split_baseline_line(line) == (entry, comment)


@pytest.mark.spec("req-dev-validation-baseline-owner-3")
def test_read_baseline_set_strips_the_citation(tmp_path):
    path = tmp_path / "b.txt"
    path.write_text(_text(PER_ENTRY, "a.py::f::x#1a  # unified-systems-com/tap#2070", "a.py::g::x#2b"))
    assert read_baseline_set(path) == {"a.py::f::x#1a", "a.py::g::x#2b"}


# --- -4: a file-wide owner only while entries remain ------------------------------------------


@pytest.mark.spec("req-dev-validation-baseline-owner-4")
def test_a_file_wide_owner_covers_every_entry():
    citations, problems = parse_text_baseline("b.txt", _text("unified-systems-com/tap#2071", "r1", "r2", "r3"))
    assert problems == []
    assert citations == [Citation("b.txt", 2, None, IssueRef("unified-systems-com", "tap", 2071), covers=3)]


@pytest.mark.spec("req-dev-validation-baseline-owner-4")
def test_a_drained_baseline_may_not_keep_a_file_wide_owner():
    _, problems = parse_text_baseline("b.txt", _text("unified-systems-com/tap#2071"))
    assert "drained" in problems[0].message and "per-entry" in problems[0].message


@pytest.mark.spec("req-dev-validation-baseline-owner-4")
def test_a_file_wide_baseline_has_one_owner():
    _, problems = parse_text_baseline("b.txt", _text("unified-systems-com/tap#2071", "r1  # o/r#9"))
    assert "owns the whole file" in problems[0].message


# --- -5: no baseline escapes the registry ----------------------------------------------------


@pytest.mark.spec("req-dev-validation-baseline-owner-5")
def test_every_file_in_the_baselines_directory_is_registered():
    on_disk = {p.relative_to(REPO_ROOT).as_posix() for p in (REPO_ROOT / "tap/guards/baselines").iterdir()}
    assert on_disk <= set(text_baselines(REPO_ROOT))


@pytest.mark.spec("req-dev-validation-baseline-owner-5")
def test_a_new_baseline_file_is_held_to_the_rule(tmp_path):
    (tmp_path / "tap/guards/baselines").mkdir(parents=True)
    (tmp_path / "tap/guards/baselines/new.txt").write_text("unowned-entry\n")
    rels = text_baselines(tmp_path)
    assert "tap/guards/baselines/new.txt" in rels
    _, problems = collect(tmp_path)
    assert any(p.baseline == "tap/guards/baselines/new.txt" and "declares no owner" in p.message for p in problems)


@pytest.mark.spec("req-dev-validation-baseline-owner-5")
def test_every_core_ceiling_ratchet_reads_a_registered_baseline():
    from tap.guards import CeilingRatchet, discover_guards

    registered = set(text_baselines(REPO_ROOT))
    for guard in discover_guards():
        if isinstance(guard, CeilingRatchet):
            try:
                rel = guard.baseline_path.resolve().relative_to(REPO_ROOT).as_posix()
            except ValueError:
                continue
            assert rel.startswith("plugins/") or rel in registered, guard.slug


# --- -6: syncs keep the owner ----------------------------------------------------------------


@pytest.mark.spec("req-dev-validation-baseline-owner-6")
def test_sync_mypy_carries_the_owner_line(tmp_path, monkeypatch):
    import tap.guards.mypy as mypy_guard
    from tap_boot.management.commands.guards import Command

    path = tmp_path / "mypy.txt"
    path.write_text("# old header\n# Baseline-owner: unified-systems-com/tap#2071  (file-wide)\nx.py:a:1\n")
    monkeypatch.setattr(mypy_guard, "BASELINE_PATH", path)
    monkeypatch.setattr(mypy_guard, "mypy_error_counts", lambda: {"y.py:b": 2})
    Command()._sync_mypy()
    text = path.read_text()
    assert "# Baseline-owner: unified-systems-com/tap#2071  (file-wide)" in text.splitlines()
    assert read_baseline_set(path) == {"y.py:b:2"}
    assert parse_text_baseline("mypy.txt", text)[1] == []


@pytest.mark.spec("req-dev-validation-baseline-owner-6")
def test_sync_mypy_never_invents_an_owner(tmp_path, monkeypatch):
    import tap.guards.mypy as mypy_guard
    from tap_boot.management.commands.guards import Command

    path = tmp_path / "mypy.txt"
    path.write_text("# no owner\nx.py:a:1\n")
    monkeypatch.setattr(mypy_guard, "BASELINE_PATH", path)
    monkeypatch.setattr(mypy_guard, "mypy_error_counts", lambda: {"y.py:b": 2})
    Command()._sync_mypy()
    assert "Baseline-owner" not in path.read_text()


@pytest.mark.spec("req-dev-validation-baseline-owner-6")
def test_check_rids_sync_keeps_each_surviving_citation():
    source = (REPO_ROOT / "scripts/check-rids").read_text(encoding="utf-8")
    sync = source.split('if mode == "--sync":', 1)[1].split("sys.exit(0)", 1)[0]
    assert "split_baseline_line" in sync and "kept.get(key, key)" in sync


# --- -7: nightly, every cited issue is open --------------------------------------------------


def _citations() -> list[Citation]:
    return [
        Citation("tap/guards/baselines/log_site.txt", 23, "a::b#1", IssueRef("o", "r", 1)),
        Citation("tap/guards/baselines/log_site.txt", 24, "a::c#2", IssueRef("o", "r", 1)),
        Citation("tap/guards/baselines/mypy.txt", 6, None, IssueRef("o", "r", 2), covers=175),
        Citation("tap/tests/_json_file_baseline.txt", 20, "x.json", IssueRef("o", "r", 3)),
    ]


@pytest.mark.spec("req-dev-validation-baseline-owner-7")
def test_every_open_issue_passes_and_each_issue_is_asked_once():
    asked: list[IssueRef] = []

    def lookup(issue: IssueRef) -> IssueState:
        asked.append(issue)
        return IssueState(exists=True, state="open")

    assert resolve(_citations(), lookup) == []
    assert asked == [IssueRef("o", "r", 1), IssueRef("o", "r", 2), IssueRef("o", "r", 3)]


@pytest.mark.spec("req-dev-validation-baseline-owner-7")
def test_a_closed_issue_names_every_entry_it_owned_and_when_it_closed():
    states = {
        1: IssueState(exists=True, state="closed", closed_at="2026-10-26T12:00:00Z"),
        2: IssueState(exists=True, state="open"),
        3: IssueState(exists=True, state="open"),
    }
    failures = resolve(_citations(), lambda issue: states[issue.number])
    assert failures == [
        "tap/guards/baselines/log_site.txt:23 entry `a::b#1` cites o/r#1, which is closed, closed 2026-10-26T12:00:00Z.",
        "tap/guards/baselines/log_site.txt:24 entry `a::c#2` cites o/r#1, which is closed, closed 2026-10-26T12:00:00Z.",
    ]


@pytest.mark.spec("req-dev-validation-baseline-owner-7")
def test_a_file_wide_owner_failure_says_how_many_entries_it_owned():
    states = {
        1: IssueState(exists=True, state="open"),
        2: IssueState(exists=False),
        3: IssueState(exists=True, state="open", is_pull_request=True),
    }
    failures = resolve(_citations(), lambda issue: states[issue.number])
    assert failures == [
        "tap/guards/baselines/mypy.txt:6 file-wide owner of 175 entr(y/ies) cites o/r#2, which does not exist.",
        "tap/tests/_json_file_baseline.txt:20 entry `x.json` cites o/r#3, which is a pull request, not an issue.",
    ]


@pytest.mark.spec("req-dev-validation-baseline-owner-7")
def test_a_lookup_that_could_not_be_made_fails():
    def lookup(issue: IssueRef) -> IssueState:
        if issue.number == 3:
            raise LookupFailed("HTTP 502")
        return IssueState(exists=True, state="open")

    failures = resolve(_citations(), lookup)
    assert failures == [
        "tap/tests/_json_file_baseline.txt:20 entry `x.json` cites o/r#3, which could not be looked up: HTTP 502."
    ]


@pytest.mark.spec("req-dev-validation-baseline-owner-7")
def test_main_resolve_exit_codes_and_report(tmp_path, capsys):
    (tmp_path / "tap/guards/baselines").mkdir(parents=True)
    (tmp_path / "tap/guards/baselines/a.txt").write_text(_text(PER_ENTRY, "k1  # o/r#1"))
    (tmp_path / "tap/tests").mkdir(parents=True)
    (tmp_path / "tap/tests/_json_file_baseline.txt").write_text(_text(PER_ENTRY))
    (tmp_path / "tap_boot").mkdir()
    (tmp_path / "tap_boot/tap_boot.cold_boot_gate_known_broken.json").write_text('{"entries": []}')
    for rel, name in (
        ("tap_grid/tests/test_reverse_names.py", "FROZEN_BARE"),
        ("tap_viz/tests/test_models.py", "_PROJECTION_V1_DEBT"),
    ):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(f'{name}_OWNER = "o/r#2"\n{name} = None\n')

    def lookup(issue: IssueRef) -> IssueState:
        if issue.number == 1:
            return IssueState(exists=True, state="closed", closed_at="2026-12-13T04:08:56Z")
        return IssueState(exists=True, state="open")

    assert main(["--check"], lookup=lookup, repo_root=tmp_path) == 0
    assert main(["--resolve"], lookup=lookup, repo_root=tmp_path) == 1
    err = capsys.readouterr().err
    assert "tap/guards/baselines/a.txt:3 entry `k1` cites o/r#1, which is closed, closed 2026-12-13T04:08:56Z." in err
    assert main(["--resolve"], lookup=lambda _: IssueState(exists=True, state="open"), repo_root=tmp_path) == 0
    assert main([], lookup=lookup, repo_root=tmp_path) == 2


@pytest.mark.spec("req-dev-validation-baseline-owner-7")
def test_main_resolve_fails_offline_problems_before_asking(tmp_path):
    (tmp_path / "tap/guards/baselines").mkdir(parents=True)
    (tmp_path / "tap/guards/baselines/a.txt").write_text("unowned\n")

    def lookup(issue: IssueRef) -> IssueState:
        raise AssertionError("must not ask GitHub while a baseline is unowned")

    assert main(["--resolve"], lookup=lookup, repo_root=tmp_path) == 1


@pytest.mark.spec("req-dev-validation-baseline-owner-7")
def test_gh_lookup_reads_state_404_and_errors(monkeypatch):
    import subprocess

    from tap.baseline_owners import gh_lookup

    asked: list[list[str]] = []

    def fake(returncode: int, stdout: str = "", stderr: str = ""):
        def run(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            asked.append(argv)
            # A test double: it builds a result object and runs nothing.
            return subprocess.CompletedProcess(argv, returncode, stdout, stderr)  # nosemgrep

        return run

    monkeypatch.setattr(subprocess, "run", fake(0, '{"state": "closed", "closed_at": "2026-10-26T00:00:00Z"}'))
    assert gh_lookup(TAP_2070) == IssueState(True, "closed", "2026-10-26T00:00:00Z", False)
    assert asked == [["gh", "api", "repos/unified-systems-com/tap/issues/2070"]]
    monkeypatch.setattr(subprocess, "run", fake(0, '{"state": "open", "pull_request": {}}'))
    assert gh_lookup(TAP_2070).is_pull_request
    monkeypatch.setattr(subprocess, "run", fake(1, stderr="gh: Not Found (HTTP 404)"))
    assert gh_lookup(TAP_2070) == IssueState(exists=False)
    monkeypatch.setattr(subprocess, "run", fake(1, stderr="gh: Bad credentials (HTTP 401)"))
    with pytest.raises(LookupFailed, match="401"):
        gh_lookup(TAP_2070)


# --- -8: least privilege ---------------------------------------------------------------------


@pytest.mark.spec("req-dev-validation-baseline-owner-8")
def test_the_nightly_runs_on_a_read_only_issues_token():
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/baseline-owners-nightly.yml").read_text())
    assert workflow["permissions"] == {"contents": "read"}
    (job,) = workflow["jobs"].values()
    assert job["permissions"] == {"contents": "read", "issues": "read"}
    run_steps = [step for step in job["steps"] if "run" in step]
    assert [step["run"] for step in run_steps] == ["python -m tap.baseline_owners --resolve"]
    assert run_steps[0]["env"] == {"GH_TOKEN": "${{ github.token }}"}
    triggers = workflow.get("on", workflow.get(True))
    assert set(triggers) == {"schedule", "workflow_dispatch"}
