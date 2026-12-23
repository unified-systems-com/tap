"""The promote's road follows the caller's GitHub permission (tap#2118, req-dev-multisession-promote-script-4b).

`scripts/promote-road` is exercised through a fake `gh` on PATH, so no network is needed. The contributor road's
shape is pinned at the text it must keep: it never pushes to the repository, never arms or polls a merge, and never
takes the bootstrap direct push. The fork marker must not satisfy the maintainer marker check.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ROAD = REPO / "scripts" / "promote-road"
PROMOTE = (REPO / "scripts" / "promote-to-main.sh").read_text(encoding="utf-8")
BODY = (REPO / "scripts" / "promote-pr-body").read_text(encoding="utf-8")


def _fake_gh(bin_dir: Path, *, permission: str | None, fail: bool = False) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    gh = bin_dir / "gh"
    if fail:
        body = "exit 1\n"
    else:
        body = f"printf '%s' '{permission or ''}'\n"
    gh.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    gh.chmod(0o755)


def _road(tmp_path: Path, *, permission: str | None, fail: bool = False) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    _fake_gh(bin_dir, permission=permission, fail=fail)
    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
    return subprocess.run(["bash", str(ROAD)], capture_output=True, text=True, env=env, check=False)


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
@pytest.mark.parametrize("permission", ["ADMIN", "MAINTAIN", "WRITE"])
def test_a_push_capable_account_takes_the_maintainer_road(tmp_path: Path, permission: str) -> None:
    result = _road(tmp_path, permission=permission)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "maintainer"


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
@pytest.mark.parametrize("permission", ["READ", "TRIAGE"])
def test_an_account_without_push_takes_the_contributor_road(tmp_path: Path, permission: str) -> None:
    result = _road(tmp_path, permission=permission)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "contributor"


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_an_unrecognised_permission_stops_the_promote_rather_than_guessing(tmp_path: Path) -> None:
    result = _road(tmp_path, permission="SOMETHING_NEW")
    assert result.returncode == 2
    assert result.stdout.strip() == ""
    assert "refusing to choose a road" in result.stderr


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_a_failed_permission_read_stops_the_promote(tmp_path: Path) -> None:
    result = _road(tmp_path, permission=None, fail=True)
    assert result.returncode == 2
    assert result.stdout.strip() == ""


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_the_contributor_road_never_pushes_to_the_repository_or_merges(tmp_path: Path) -> None:
    start = PROMOTE.index("contributor_road() {")
    end = PROMOTE.index("\n}\n", start)
    road = PROMOTE[start:end]
    assert "git push origin" not in road
    assert "--auto" not in road
    assert "gh pr merge" not in road
    assert "--disable-auto" not in road
    assert "git push --atomic" not in road
    assert "tap-fork" in road
    assert '--head "$LOGIN:$BRANCH"' in road


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_the_contributor_road_refuses_the_bootstrap_direct_push_when_the_gate_is_absent() -> None:
    start = PROMOTE.index("contributor_road() {")
    road = PROMOTE[start : PROMOTE.index("\n}\n", start)]
    assert "git cat-file -e" in road and "never pushes directly" in road


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_skip_local_is_refused_on_the_maintainer_road() -> None:
    assert '[[ "$SKIP_LOCAL" -eq 1 && "$ROAD" != "contributor" ]]' in PROMOTE
    assert "--skip-local) SKIP_LOCAL=1" in PROMOTE


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_the_fork_marker_is_distinct_from_the_maintainer_marker() -> None:
    from_body = BODY.split('FORK_OPENED_BY_MARKER = "', 1)[1].split('"', 1)[0]
    maintainer = "<!-- tap:opened-by=promote-to-main -->"
    assert from_body == "<!-- tap:opened-by=promote-to-main/fork -->"
    # check-pr-opened-by looks for the maintainer marker as a substring: a fork marker must not satisfy it.
    assert maintainer not in from_body


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_the_maintainer_road_still_arms_auto_merge() -> None:
    assert "gh pr merge \"$PR_NUM\" --auto --merge --match-head-commit" in PROMOTE
    assert 'TAP_TEST_JOBS="${TAP_TEST_JOBS:-3}" scripts/test --fast-relevant' in PROMOTE


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_the_contributor_road_takes_any_branch_name_and_has_no_branch_switch() -> None:
    """Q317b: no CONTRIBUTOR_BRANCH switch; the branch check refuses a non-session branch only on the maintainer road."""
    assert "CONTRIBUTOR_BRANCH" not in PROMOTE
    assert '[[ "$OTHER_BRANCH" -eq 1 ]]' in PROMOTE
    assert '[[ "$ROAD" == "maintainer" ]]' in PROMOTE


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_the_contributor_road_title_has_no_attribution_suffix_and_the_maintainer_keeps_it() -> None:
    start = PROMOTE.index("contributor_road() {")
    road = PROMOTE[start : PROMOTE.index("\n}\n", start)]
    assert '_via=""' in road
    assert "scripts/pr-via" not in road
    assert "scripts/pr-via" in PROMOTE and "[via %s]" in PROMOTE
