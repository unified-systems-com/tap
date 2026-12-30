"""tap is tagged last: a version's tag and GitHub release exist only once its gate has passed (tap#1683).

Until tap#1683 the org-bots release-please run tagged the release-please merge and the tag push
started `publish-release-tags.yml`; a version whose gate then failed stayed tagged and released
with no images (v0.6.5, v0.6.6). Now the merge itself starts the workflow, the gate runs on the
untagged commit, and the last job, the only one in tap holding `contents: write`, creates the tag
and the release (Q100, Q103a). The release-please PR is CVE-scanned on every update, through
`gate`, with the release gate's policy.

Neither workflow can run in PR CI (one runs on a release commit's push to main, the other's job
only on the release PR), so, as in test_release_gates.py, they are held two ways: structurally,
and by executing the committed `run:` bodies against stub `gh` (and a real or stub `git`).
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tap.guards.base import REPO_ROOT

WORKFLOWS = REPO_ROOT / ".github" / "workflows"
RELEASE = WORKFLOWS / "publish-release-tags.yml"
LINES = WORKFLOWS / "product-lines.yml"
LANES = ("core-ci-line", "core-ci-cold-boot", "core-ci-from-zero", "core-ci-upgrade")
#: Every job that must pass before the tag exists. release-cve-sarif only reports.
GATES = ("release-commit", *LANES, "candidate", "release-cve-scan", "retag")
REPO = "unified-systems-com/tap"

_SPEC = importlib.util.spec_from_file_location("release_candidate", REPO_ROOT / "scripts" / "release_candidate.py")
assert _SPEC and _SPEC.loader
candidate = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(candidate)


def _load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data


def _triggers(workflow: dict[str, Any]) -> dict[str, Any]:
    raw: Any = workflow  # PyYAML reads the bare `on:` key as the boolean True, not "on"
    triggers: dict[str, Any] = raw.get("on", raw.get(True)) or {}
    return triggers


def _needs(job: dict[str, Any]) -> list[str]:
    needs = job.get("needs") or []
    return [needs] if isinstance(needs, str) else list(needs)


def _body(path: Path, job: str, step_id_or_name: str) -> str:
    for step in _load(path)["jobs"][job]["steps"]:
        if step_id_or_name in (step.get("id"), step.get("name")):
            body = str(step["run"])
            assert "${{" not in body, f"{job}'s step interpolates an expression; it must take env: values only"
            return body
    raise AssertionError(f"no step {step_id_or_name!r} in {job}")


def _run(body: str, cwd: Path, bin_dir: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    full = {"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}", "HOME": str(cwd), **env}
    return subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — executing the committed workflow's own body under stub tools IS the test; argv list, no shell, PATH leads with a temp stub dir
        ["bash", "-c", body], cwd=cwd, env=full, capture_output=True, text=True, check=False
    )


def _stub(bin_dir: Path, name: str, source: str) -> None:
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / name).write_text(source, encoding="utf-8")
    (bin_dir / name).chmod(0o755)


# --------------------------------------------------------------------------- #
# The trigger, and the order: gate first, tag last
# --------------------------------------------------------------------------- #


@pytest.mark.spec("req-boot-release-tagged-last-1")
def test_the_release_commit_starts_the_gate_not_a_tag() -> None:
    triggers = _triggers(_load(RELEASE))
    assert triggers == {"push": {"branches": ["main"], "paths": [".release-please-manifest.json"]}}, triggers
    concurrency = _load(RELEASE)["concurrency"]
    assert concurrency["group"] == "publish-release-tags-${{ github.sha }}"
    assert concurrency["cancel-in-progress"] is False


@pytest.mark.spec("req-boot-release-tagged-last-1")
def test_every_lane_gates_the_resolved_release_commit() -> None:
    jobs = _load(RELEASE)["jobs"]
    for lane in LANES:
        assert _needs(jobs[lane]) == ["release-commit"], lane
        assert jobs[lane]["with"]["ref"] == "${{ needs.release-commit.outputs.commit }}", lane
    assert "release-commit" in _needs(jobs["candidate"])
    text = RELEASE.read_text(encoding="utf-8")
    assert "GITHUB_REF_NAME" not in text and "github.ref_name" not in text and "${{ github.ref }}" not in text, (
        "the release reads its commit and version from release-commit, never from a ref"
    )


@pytest.mark.spec("req-boot-release-tagged-last-2")
def test_the_tag_and_release_are_made_last_and_by_one_job() -> None:
    jobs = _load(RELEASE)["jobs"]
    publish = jobs["publish-release"]
    assert set(GATES) <= set(_needs(publish)), f"publish-release must wait for every gate: {_needs(publish)}"
    assert publish["permissions"] == {"contents": "write", "pull-requests": "write"}
    for name, job in jobs.items():
        if name == "publish-release":
            continue
        permissions = job.get("permissions") or {}
        assert permissions.get("contents") != "write" and permissions.get("pull-requests") != "write", name
    assert all("uses" not in step for step in publish["steps"]), "the writing job runs no action, first- or third-party"
    body = _body(RELEASE, "publish-release", publish["steps"][0]["name"])
    assert "make_latest=true" in body, "the release is made the latest explicitly"
    assert "${{ secrets.GITHUB_TOKEN }}" == publish["steps"][0]["env"]["GH_TOKEN"], "no App key in tap (Q103a)"


@pytest.mark.spec("req-boot-release-tagged-last-3")
def test_release_please_is_told_not_to_tag_tap() -> None:
    config = json.loads((REPO_ROOT / "release-please-config.json").read_text(encoding="utf-8"))
    assert config["skip-github-release"] is True
    assert all("skip-github-release" not in package for package in config["packages"].values()), (
        "the marker is top-level, where org-bots reads it"
    )


# --------------------------------------------------------------------------- #
# release_candidate.py
# --------------------------------------------------------------------------- #


@pytest.mark.spec("req-boot-release-tagged-last-1")
def test_the_version_is_the_manifest_the_commit_moved() -> None:
    assert candidate.released_version('{".": "0.6.9"}', '{".": "0.6.8"}') == "0.6.9"
    assert candidate.released_version('{".": "0.6.10"}', '{".": "0.6.9"}') == "0.6.10", "numeric, not text, order"
    assert candidate.released_version('{".": "1.0.0"}', '{".": "0.9.12"}') == "1.0.0"


@pytest.mark.spec("req-boot-release-tagged-last-6")
def test_a_release_candidate_is_a_version_and_sorts_below_its_release() -> None:
    """X.Y.Z-rc.N (tap#2202): later than every release before X.Y.Z and every earlier candidate of
    it, earlier than X.Y.Z itself. Numeric, not text, order for N too."""
    assert candidate.released_version('{".": "0.10.0-rc.1"}', '{".": "0.9.3"}') == "0.10.0-rc.1"
    assert candidate.released_version('{".": "0.10.0-rc.2"}', '{".": "0.10.0-rc.1"}') == "0.10.0-rc.2"
    assert candidate.released_version('{".": "0.10.0-rc.10"}', '{".": "0.10.0-rc.9"}') == "0.10.0-rc.10"
    assert candidate.released_version('{".": "0.10.0"}', '{".": "0.10.0-rc.2"}') == "0.10.0"
    assert candidate.released_version('{".": "0.10.1"}', '{".": "0.10.0"}') == "0.10.1"
    assert candidate.version_kind("0.10.0") == "release"
    assert candidate.version_kind("0.10.0-rc.1") == "candidate"


@pytest.mark.spec("req-boot-release-tagged-last-6")
@pytest.mark.parametrize(
    ("head", "parent", "says"),
    [
        # A release is never followed by a candidate of that same release, nor a candidate by an earlier one.
        ('{".": "0.10.0-rc.3"}', '{".": "0.10.0"}', "moved back from 0.10.0 to 0.10.0-rc.3"),
        ('{".": "0.10.0-rc.1"}', '{".": "0.10.0-rc.2"}', "moved back from 0.10.0-rc.2 to 0.10.0-rc.1"),
        ('{".": "0.10.0-rc.1"}', '{".": "0.10.1"}', "moved back from 0.10.1 to 0.10.0-rc.1"),
        ('{".": "0.10.0-rc.1"}', '{".": "0.10.0-rc.1"}', "releases nothing"),
    ],
)
def test_a_candidate_only_moves_forward(head: str, parent: str, says: str) -> None:
    with pytest.raises(candidate.NotARelease, match=says):
        candidate.released_version(head, parent)


@pytest.mark.spec("req-boot-release-tagged-last-6")
@pytest.mark.parametrize(
    "version",
    [
        "0.10.0-rc1",  # no dot
        "0.10.0-rc.0",  # candidates count from 1
        "0.10.0-rc.01",  # one spelling per candidate
        "0.10.0rc1",  # the PEP 440 spelling is not the manifest's or the tag's
        "0.10.0-beta.1",
        "0.10.0-rc.1+build",
        "0.10.0-rc.1-rc.2",
        "0.10-rc.1",
        "v0.10.0-rc.1",
        "0.10.0-rc.1\n0.10.0",
        "",
    ],
)
def test_no_other_pre_release_form_is_a_version(version: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(candidate.NotARelease):
        candidate.version_kind(version)
    with pytest.raises(candidate.NotARelease, match="not X.Y.Z or X.Y.Z-rc.N"):
        candidate.manifest_version(json.dumps({".": version}), "commit's")
    assert candidate.main(["kind", "--version", version]) == 1
    assert "not an X.Y.Z or X.Y.Z-rc.N version" in capsys.readouterr().err


@pytest.mark.spec("req-boot-release-tagged-last-6")
def test_the_kind_command_prints_one_word(capsys: pytest.CaptureFixture[str]) -> None:
    assert candidate.main(["kind", "--version", "0.10.0"]) == 0
    assert candidate.main(["kind", "--version", "0.10.0-rc.2"]) == 0
    assert capsys.readouterr().out == "release\ncandidate\n"


@pytest.mark.spec("req-boot-release-tagged-last-1")
@pytest.mark.parametrize(
    ("head", "parent", "says"),
    [
        ('{".": "0.6.8"}', '{".": "0.6.8"}', "releases nothing"),
        ('{".": "0.6.9", "x": "1.0.0"}', '{".": "0.6.8"}', "exactly one package"),
        ('{".": "0.6.9-rc1"}', '{".": "0.6.8"}', "not X.Y.Z"),
        ('{".": "0.6.9"}', "not json", "not JSON"),
        ("[]", '{".": "0.6.8"}', "exactly one package"),
        ('{".": "0.6.0"}', '{".": "0.6.9"}', "moved back from 0.6.9 to 0.6.0"),
        ('{".": "0.6.10"}', '{".": "0.7.0"}', "moved back from 0.7.0 to 0.6.10"),
    ],
)
def test_anything_but_a_version_bump_is_not_a_release(head: str, parent: str, says: str) -> None:
    with pytest.raises(candidate.NotARelease, match=says):
        candidate.released_version(head, parent)


_CHANGELOG = """# Changelog

## [0.6.9](https://github.com/x/y/compare/v0.6.8...v0.6.9) (2026-12-06)


### Bug Fixes

* **ci:** a fix ([abc1234](https://github.com/x/y/commit/abc1234))

## [0.6.8](https://github.com/x/y/compare/v0.6.7...v0.6.8) (2026-12-05)

### Features

* older
"""


@pytest.mark.spec("req-boot-release-tagged-last-2")
def test_the_notes_are_the_versions_changelog_section() -> None:
    notes = candidate.release_notes(_CHANGELOG, "0.6.9")
    assert notes.startswith("## [0.6.9](")
    assert "a fix" in notes and "0.6.8](" not in notes and "older" not in notes
    assert candidate.release_notes(_CHANGELOG, "0.6.8").rstrip().endswith("* older")
    with pytest.raises(candidate.NotARelease, match="no section for 0.6.10"):
        candidate.release_notes(_CHANGELOG, "0.6.10")
    with pytest.raises(candidate.NotARelease, match="is empty"):
        candidate.release_notes("## [1.0.0](x) (d)\n\n## [0.9.0](x)\n* y\n", "1.0.0")


@pytest.mark.spec("req-boot-release-tagged-last-6")
def test_a_candidates_notes_are_its_own_section_not_its_releases() -> None:
    changelog = (
        "# Changelog\n\n## [0.10.0](x) (d)\n\n* final\n\n## [0.10.0-rc.2](x) (d)\n\n* second\n\n"
        "## [0.10.0-rc.1](x) (d)\n\n* first\n"
    )
    assert candidate.release_notes(changelog, "0.10.0-rc.1") == "## [0.10.0-rc.1](x) (d)\n\n* first\n"
    assert candidate.release_notes(changelog, "0.10.0-rc.2") == "## [0.10.0-rc.2](x) (d)\n\n* second\n"
    assert candidate.release_notes(changelog, "0.10.0") == "## [0.10.0](x) (d)\n\n* final\n"
    with pytest.raises(candidate.NotARelease, match="no section for 0.10.0-rc.3"):
        candidate.release_notes(changelog, "0.10.0-rc.3")


@pytest.mark.spec("req-boot-release-tagged-last-1")
@pytest.mark.parametrize("commit", ["HEAD", "../../etc/passwd", "a" * 39, "A" * 40, "a" * 40 + ":x"])
def test_the_only_input_is_a_full_commit_id(commit: str, capsys: pytest.CaptureFixture[str]) -> None:
    """No command-line value names a file: anything but a full 40-hex id is refused before git runs."""
    assert candidate.main(["version", "--commit", commit]) == 1
    assert candidate.main(["notes", "--commit", commit, "--version", "0.6.9"]) == 1
    assert "not a full 40-hex commit id" in capsys.readouterr().err


def test_the_real_changelog_has_notes_for_the_current_version() -> None:
    manifest = json.loads((REPO_ROOT / ".release-please-manifest.json").read_text(encoding="utf-8"))
    notes = candidate.release_notes((REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), manifest["."])
    assert notes.startswith(f"## [{manifest['.']}](")


# --------------------------------------------------------------------------- #
# release-commit: run its body over a real merge, with gh stubbed
# --------------------------------------------------------------------------- #


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — git on a temp repo the test made; argv list, no shell
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _release_merge(tmp_path: Path, bump: bool = True, version: str = "0.6.9") -> tuple[Path, str]:
    """main at 0.6.8, then the release-please merge to `version` (or a merge that moves nothing)."""
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(REPO_ROOT / "scripts" / "release_candidate.py", repo / "scripts" / "release_candidate.py")
    _git(repo, "init", "-q")
    (repo / ".release-please-manifest.json").write_text('{\n  ".": "0.6.8"\n}\n')
    (repo / "CHANGELOG.md").write_text("# Changelog\n\n## [0.6.8](https://github.com/x/y) (2026-12-05)\n\n* older\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "checkout", "-q", "-b", "release-please--branches--main--components--tap")
    changelog = _CHANGELOG.replace("[0.6.9]", f"[{version}]")
    if bump:
        (repo / ".release-please-manifest.json").write_text(f'{{\n  ".": "{version}"\n}}\n')
        (repo / "CHANGELOG.md").write_text(changelog)
    else:
        (repo / "CHANGELOG.md").write_text(changelog)
    _git(repo, "commit", "-q", "-am", f"chore(main): release {version}")
    _git(repo, "checkout", "-q", "main")
    _git(
        repo, "merge", "-q", "--no-ff", "-m", "Merge pull request #7", "release-please--branches--main--components--tap"
    )
    return repo, _git(repo, "rev-parse", "HEAD")


def _resolve(
    tmp_path: Path,
    *,
    bump: bool = True,
    pr: str = "7",
    labels: str = "autorelease: pending",
    tag_at: str = "",
    version: str = "0.6.9",
) -> tuple[subprocess.CompletedProcess[str], dict[str, str], str]:
    repo, commit = _release_merge(tmp_path, bump, version)
    bin_dir = tmp_path / "bin"
    # gh evaluates its own --jq; the stub answers as the filter would, and records the call.
    _stub(
        bin_dir,
        "gh",
        "#!/bin/sh\n"
        'echo "$*" >> "$STUB_CALLS"\n'
        'case "$2" in */pulls) printf \'%s\\n\' "$STUB_PR" ;; */labels) printf \'%s\\n\' "$STUB_LABELS" ;; *) exit 9 ;; esac\n',
    )
    real = shutil.which("git")
    assert real
    refs = f"{tag_at}\\trefs/tags/v{version}\\n" if tag_at else ""
    _stub(bin_dir, "git", f'#!/bin/sh\ncase "$1" in ls-remote) printf \'{refs}\' ;; *) exec {real} "$@" ;; esac\n')
    (tmp_path / "runner").mkdir()
    out = tmp_path / "out"
    out.write_text("")
    env = {
        "COMMIT": commit,
        "REPO": REPO,
        "GH_TOKEN": "x",
        "RUNNER_TEMP": str(tmp_path / "runner"),
        "GITHUB_OUTPUT": str(out),
        "STUB_CALLS": str(tmp_path / "calls"),
        "STUB_PR": pr,
        "STUB_LABELS": labels,
    }
    done = _run(_body(RELEASE, "release-commit", "resolve"), repo, bin_dir, env)
    return (
        done,
        {"text": out.read_text(), "calls": (tmp_path / "calls").read_text() if (tmp_path / "calls").exists() else ""},
        commit,
    )


def _outputs(text: str) -> dict[str, str]:
    """GITHUB_OUTPUT as GitHub reads it: `key=value`, or `key<<DELIM` up to a line `DELIM`."""
    values: dict[str, str] = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if "<<" in line and "=" not in line.split("<<", 1)[0]:
            key, delimiter = line.split("<<", 1)
            end = lines.index(delimiter, i + 1)
            values[key] = "\n".join(lines[i + 1 : end])
            i = end + 1
        else:
            key, value = line.split("=", 1)
            values[key] = value
            i += 1
    return values


@pytest.mark.spec("req-boot-release-tagged-last-1")
def test_a_release_merge_resolves_to_its_version_pr_and_notes(tmp_path: Path) -> None:
    done, got, commit = _resolve(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    values = _outputs(got["text"])
    assert values["commit"] == commit and values["version"] == "0.6.9" and values["tag"] == "v0.6.9"
    assert values["kind"] == "release"
    assert values["pr"] == "7"
    assert values["notes"].startswith("## [0.6.9](") and "a fix" in values["notes"] and "older" not in values["notes"]
    assert f"repos/{REPO}/commits/{commit}/pulls" in got["calls"]
    assert f"repos/{REPO}/issues/7/labels" in got["calls"]


@pytest.mark.spec("req-boot-release-tagged-last-6")
def test_a_candidate_merge_resolves_as_a_candidate_with_its_own_tag_and_notes(tmp_path: Path) -> None:
    done, got, commit = _resolve(tmp_path, version="0.7.0-rc.1")
    assert done.returncode == 0, done.stdout + done.stderr
    values = _outputs(got["text"])
    assert values["commit"] == commit and values["version"] == "0.7.0-rc.1" and values["tag"] == "v0.7.0-rc.1"
    assert values["kind"] == "candidate"
    assert values["notes"].startswith("## [0.7.0-rc.1](") and "a fix" in values["notes"]


@pytest.mark.spec("req-boot-release-tagged-last-6")
def test_a_candidate_is_gated_by_every_job_a_release_is() -> None:
    """One workflow, one set of jobs: nothing but the publish step reads the kind, so a candidate
    cannot reach its tag by a shorter road than a release."""
    text = RELEASE.read_text()
    jobs = _load(RELEASE)["jobs"]
    assert jobs["release-commit"]["outputs"]["kind"] == "${{ steps.resolve.outputs.kind }}"
    readers = [name for name, job in jobs.items() if "release-commit.outputs.kind" in yaml.safe_dump(job)]
    assert readers == ["publish-release"], readers
    assert text.count("needs.release-commit.outputs.kind") == 1
    for job in jobs.values():
        assert "kind" not in str(job.get("if", "")), "no job is skipped or chosen by the kind"


def test_the_pr_filter_names_the_merge_and_a_release_please_branch_of_this_repository() -> None:
    body = _body(RELEASE, "release-commit", "resolve")
    for clause in (
        ".merged_at != null",
        '.merge_commit_sha == \\"${COMMIT}\\"',
        '.base.ref == \\"main\\"',
        '.head.repo.full_name == \\"${REPO}\\"',
        'startswith(\\"release-please--\\")',
        "if length == 1",
    ):
        assert clause in body, clause


@pytest.mark.spec("req-boot-release-tagged-last-1")
@pytest.mark.parametrize(
    ("kwargs", "says"),
    [
        ({"bump": False}, "is not a release commit"),
        ({"pr": ""}, "is not the merge of exactly one release-please PR"),
        ({"labels": "bug"}, "is not a release-please release PR"),
        ({"tag_at": "d" * 40}, f"v0.6.9 already names {'d' * 40}"),
    ],
)
def test_anything_but_an_untagged_release_please_merge_is_refused(
    tmp_path: Path, kwargs: dict[str, Any], says: str
) -> None:
    done, got, _ = _resolve(tmp_path, **kwargs)
    assert done.returncode == 1 and says in done.stdout, done.stdout + done.stderr
    assert got["text"] == "", "a refused commit outputs nothing a later job could act on"


@pytest.mark.spec("req-boot-release-tagged-last-2")
def test_a_rerun_after_tagging_resolves_again(tmp_path: Path) -> None:
    done, got, commit = _resolve(tmp_path, labels="autorelease: tagged")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "already marked tagged" in done.stdout
    assert _outputs(got["text"])["commit"] == commit


# --------------------------------------------------------------------------- #
# publish-release: run its body with git ls-remote and gh stubbed
# --------------------------------------------------------------------------- #

_COMMIT = "c" * 40

# ls-remote answers from $STUB_TAG_<n>, n = how many times it has been asked, else $STUB_TAG_LAST.
_LS_REMOTE = r"""#!/bin/sh
[ "$1" = ls-remote ] || exit 9
n=$(( $(cat "$STUB_DIR/ls" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$STUB_DIR/ls"
eval "at=\${STUB_TAG_$n-\$STUB_TAG_LAST}"
[ -n "$at" ] && printf '%s\t%s\n' "$at" "$3"
exit 0
"""

_GH = r"""#!/bin/sh
echo "gh $*" >> "$STUB_DIR/calls"
case "$*" in
  *"/labels --jq"*) printf '%s\n' "${STUB_LABELS-autorelease: pending}"; exit 0 ;;
  *"-X POST repos/"*"/git/refs"*) [ "${STUB_REF_RC:-0}" = 0 ] && exit 0; echo "gh: Reference already exists (HTTP ${STUB_REF_HTTP:-422})" >&2; exit 1 ;;
  *"-X POST repos/"*"/releases -f"*) exit "${STUB_CREATE_RC:-0}" ;;
  *"/releases/tags/"*) [ "$STUB_RELEASE" = yes ] && { printf '%s\t%s\t%s\n' "$STUB_TAG" "${STUB_DRAFT:-false}" "${STUB_PRERELEASE:-false}"; exit 0; }; echo "gh: Not Found (HTTP 404)" >&2; exit 1 ;;
  *"-X POST repos/"*"/labels"*) exit 0 ;;
  *"-X DELETE"*) [ "$STUB_PENDING" = yes ] && exit 0; echo "gh: Label does not exist (HTTP 404)" >&2; exit 1 ;;
esac
exit 9
"""


def _publish(tmp_path: Path, **env: str) -> tuple[subprocess.CompletedProcess[str], str]:
    bin_dir = tmp_path / "bin"
    _stub(bin_dir, "git", _LS_REMOTE)
    _stub(bin_dir, "gh", _GH)
    (tmp_path / "runner").mkdir()
    base = {
        "GH_TOKEN": "x",
        "REPO": REPO,
        "COMMIT": _COMMIT,
        "TAG": "v0.6.9",
        "KIND": "release",
        "PR": "7",
        "NOTES": "## [0.6.9](x) (d)\n\n* a fix",
        "RUNNER_TEMP": str(tmp_path / "runner"),
        "STUB_DIR": str(tmp_path),
        "STUB_TAG": "v0.6.9",
        # No tag before; the commit once the tag ref is made.
        "STUB_TAG_1": "",
        "STUB_TAG_LAST": _COMMIT,
        "STUB_RELEASE": "no",
        "STUB_PENDING": "yes",
    }
    publish = _load(RELEASE)["jobs"]["publish-release"]
    done = _run(_body(RELEASE, "publish-release", publish["steps"][0]["name"]), tmp_path, bin_dir, {**base, **env})
    calls = (tmp_path / "calls").read_text() if (tmp_path / "calls").exists() else ""
    return done, calls


@pytest.mark.spec("req-boot-release-tagged-last-2")
def test_a_gated_commit_is_tagged_released_as_latest_and_its_pr_marked_tagged(tmp_path: Path) -> None:
    done, calls = _publish(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    create = next(
        line for line in calls.splitlines() if "-X POST repos/" in line and line.rstrip().endswith("make_latest=true")
    )
    for field in ("tag_name=v0.6.9", "name=v0.6.9", "draft=false", "prerelease=false"):
        assert field in create, field
    assert "target_commitish" not in create, "the release is published on the tag already made, never told where to make one"
    ref = next(line for line in calls.splitlines() if "/git/refs" in line)
    assert "ref=refs/tags/v0.6.9" in ref and f"sha={_COMMIT}" in ref
    assert (tmp_path / "runner" / "release-notes.md").read_text() == "## [0.6.9](x) (d)\n\n* a fix\n"
    order = calls.splitlines()
    add = next(i for i, line in enumerate(order) if "labels[]=autorelease: tagged" in line)
    remove = next(i for i, line in enumerate(order) if "-X DELETE" in line and "autorelease:%20pending" in line)
    assert order.index(ref) < order.index(create) < add < remove, "tag, release, then tagged, then no longer pending"


@pytest.mark.spec("req-boot-release-tagged-last-6")
def test_a_gated_candidate_is_tagged_and_published_as_a_prerelease_that_is_not_latest(tmp_path: Path) -> None:
    """Everything that asks which release is supported reads GitHub's latest, so a candidate must
    never become it (tap#2202)."""
    done, calls = _publish(
        tmp_path,
        TAG="v0.7.0-rc.1",
        KIND="candidate",
        STUB_TAG="v0.7.0-rc.1",
        NOTES="## [0.7.0-rc.1](x) (d)\n\n* a fix",
    )
    assert done.returncode == 0, done.stdout + done.stderr
    create = next(line for line in calls.splitlines() if "-X POST repos/" in line and "/releases -f" in line)
    for field in ("tag_name=v0.7.0-rc.1", "name=v0.7.0-rc.1", "draft=false", "prerelease=true"):
        assert field in create, field
    assert create.rstrip().endswith("make_latest=false"), create
    assert "make_latest=true" not in calls and "prerelease=false" not in calls
    ref = next(line for line in calls.splitlines() if "/git/refs" in line)
    assert "ref=refs/tags/v0.7.0-rc.1" in ref and f"sha={_COMMIT}" in ref
    order = calls.splitlines()
    add = next(i for i, line in enumerate(order) if "labels[]=autorelease: tagged" in line)
    assert order.index(ref) < order.index(create) < add, "tag, prerelease, then the release PR marked tagged"


@pytest.mark.spec("req-boot-release-tagged-last-6")
@pytest.mark.parametrize(
    ("tag", "kind", "says"),
    [
        ("v0.7.0-rc.1", "release", "not a vX.Y.Z tag for a release"),  # a candidate must not publish as latest
        ("v0.7.0", "candidate", "not a vX.Y.Z-rc.N tag for a candidate"),
        ("v0.7.0-rc.0", "candidate", "not a vX.Y.Z-rc.N tag for a candidate"),
        ("v0.7.0-beta.1", "candidate", "not a vX.Y.Z-rc.N tag for a candidate"),
        ("v0.7.0", "", "neither release nor candidate"),
        ("v0.7.0", "latest", "neither release nor candidate"),
    ],
)
def test_a_kind_that_does_not_match_its_tag_publishes_nothing(tmp_path: Path, tag: str, kind: str, says: str) -> None:
    done, calls = _publish(tmp_path, TAG=tag, KIND=kind, STUB_TAG=tag)
    assert done.returncode == 1 and says in done.stdout, done.stdout + done.stderr
    assert calls == "", "refused before the forge is asked anything"


@pytest.mark.spec("req-boot-release-tagged-last-2")
def test_a_rerun_with_tag_and_release_in_place_creates_nothing(tmp_path: Path) -> None:
    done, calls = _publish(tmp_path, STUB_TAG_1=_COMMIT, STUB_RELEASE="yes", STUB_PENDING="no")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "already exists" in done.stdout
    assert "/releases -f" not in calls
    assert "/git/refs" not in calls, "a tag already naming the commit is not made again"


@pytest.mark.spec("req-boot-release-tagged-last-6")
def test_a_rerun_with_a_candidate_prerelease_in_place_creates_nothing(tmp_path: Path) -> None:
    done, calls = _publish(
        tmp_path,
        TAG="v0.7.0-rc.1",
        KIND="candidate",
        STUB_TAG="v0.7.0-rc.1",
        STUB_TAG_1=_COMMIT,
        STUB_RELEASE="yes",
        STUB_PRERELEASE="true",
        STUB_PENDING="no",
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "already exists" in done.stdout and "/releases -f" not in calls
    assert "labels[]=autorelease: tagged" in calls


@pytest.mark.spec("req-boot-release-tagged-last-6")
@pytest.mark.parametrize(
    ("tag", "kind", "found", "says"),
    [
        # A candidate already published as an ordinary release could be GitHub's latest.
        ("v0.7.0-rc.1", "candidate", {"STUB_PRERELEASE": "false"}, "already exists with prerelease=false"),
        ("v0.7.0", "release", {"STUB_PRERELEASE": "true"}, "already exists with prerelease=true"),
        ("v0.7.0-rc.1", "candidate", {"STUB_PRERELEASE": "true", "STUB_DRAFT": "true"}, "already exists as a draft"),
        ("v0.7.0", "release", {"STUB_DRAFT": "true"}, "already exists as a draft"),
        ("v0.7.0", "release", {"STUB_TAG": "v0.6.9"}, "is on the tag 'v0.6.9'"),
    ],
)
def test_an_existing_release_that_is_not_what_this_job_publishes_marks_nothing_tagged(
    tmp_path: Path, tag: str, kind: str, found: dict[str, str], says: str
) -> None:
    """PR# 2210 - tap review: the re-run path read only the tag name, so a release already on a
    candidate's tag with the wrong flags was left in place and the release PR marked tagged."""
    env = {"TAG": tag, "KIND": kind, "STUB_TAG": tag, "STUB_TAG_1": _COMMIT, "STUB_RELEASE": "yes", **found}
    done, calls = _publish(tmp_path, **env)
    assert done.returncode == 1 and says in done.stdout, done.stdout + done.stderr
    assert "labels" not in calls.replace("/labels --jq", ""), "the release PR's labels are not touched"
    assert "/releases -f" not in calls and "-X DELETE" not in calls


@pytest.mark.parametrize("labels", ["", "bug"])
@pytest.mark.parametrize("tag_made", [False, True])
def test_an_abandoned_release_is_neither_tagged_nor_published(tmp_path: Path, labels: str, tag_made: bool) -> None:
    # tap#1782: Recovery abandons a version by removing `autorelease: pending`; a later re-run of
    # the failed jobs must not then tag it or publish it as latest. That holds when an earlier run
    # made the tag and failed before the release, too.
    env = {"STUB_LABELS": labels, **({"STUB_TAG_1": _COMMIT} if tag_made else {})}
    done, calls = _publish(tmp_path, **env)
    assert done.returncode == 1 and "is neither 'autorelease: pending' nor" in done.stdout, done.stdout + done.stderr
    assert "/git/refs" not in calls and "/releases -f" not in calls and "autorelease: tagged" not in calls


def test_a_rerun_after_a_finished_release_carries_on(tmp_path: Path) -> None:
    done, calls = _publish(
        tmp_path, STUB_TAG_1=_COMMIT, STUB_RELEASE="yes", STUB_PENDING="no", STUB_LABELS="autorelease: tagged"
    )
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.spec("req-boot-release-tagged-last-2")
def test_a_tag_that_appears_mid_job_at_the_gated_commit_is_used(tmp_path: Path) -> None:
    done, calls = _publish(tmp_path, STUB_REF_RC="1")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "appeared while this job ran" in done.stdout


@pytest.mark.spec("req-boot-release-tagged-last-2")
@pytest.mark.parametrize(
    ("env", "says"),
    [
        ({"STUB_TAG_1": "d" * 40}, f"v0.6.9 already names {'d' * 40}"),
        ({"STUB_TAG_LAST": "e" * 40}, f"names '{'e' * 40}', not the gated {_COMMIT}; nothing published"),
        ({"STUB_REF_RC": "1", "STUB_TAG_LAST": "e" * 40}, f"names '{'e' * 40}', not the gated {_COMMIT}; nothing published"),
        ({"STUB_REF_RC": "1", "STUB_REF_HTTP": "403"}, "creating the tag v0.6.9"),
        ({"STUB_CREATE_RC": "1"}, "creating the release v0.6.9"),
        ({"TAG": "0.6.9"}, "not a vX.Y.Z tag"),
        ({"NOTES": ""}, "no release notes"),
    ],
)
def test_a_tag_elsewhere_or_a_failed_create_marks_nothing_tagged(
    tmp_path: Path, env: dict[str, str], says: str
) -> None:
    done, calls = _publish(tmp_path, **env)
    assert done.returncode == 1 and says in done.stdout, done.stdout + done.stderr
    assert "autorelease: tagged" not in calls, "the PR is marked tagged only once the tag names the gated commit"
    if "nothing published" in says:
        assert "/releases -f" not in calls, "no release is published on a tag naming another commit"


# --------------------------------------------------------------------------- #
# The release PR's CVE gate (product-lines.yml)
# --------------------------------------------------------------------------- #


@pytest.mark.spec("req-boot-release-tagged-last-5")
def test_the_release_pr_is_scanned_with_the_release_gates_policy() -> None:
    jobs = _load(LINES)["jobs"]
    job = jobs["release-pr-cve"]
    assert job["if"] == "needs.setup.outputs.release_pr == 'true'"
    assert job["permissions"] == {"contents": "read"}
    assert sorted(leg["image"] for leg in job["strategy"]["matrix"]["include"]) == ["tap-db", "tap-nginx", "tap-web"]
    steps = job["steps"]
    build = next(s for s in steps if str(s.get("uses", "")).startswith("docker/build-push-action@"))
    assert build["with"]["push"] is False and build["with"]["load"] is True
    assert "TAP_FIPS=1" in build["with"]["build-args"] and "cache-to" not in build["with"]
    scan = next(s for s in steps if s.get("uses") == "./.github/actions/trivy-image-scan")
    assert scan["with"]["mode"] == "release-gate" and scan.get("continue-on-error") is True
    assert scan["with"]["image-ref"] == build["with"]["tags"], "the scan reads the image the build loaded"
    verdict = next(s for s in steps if "release_cve_gate.py" in str(s.get("run", "")))
    assert verdict["env"]["OUTCOME"] == "${{ steps.trivy.outcome }}"
    # Same scanner policy, same classifier as the release gate's own scan.
    release = next(
        s
        for s in _load(RELEASE)["jobs"]["release-cve-scan"]["steps"]
        if s.get("uses") == "./.github/actions/trivy-image-scan"
    )
    assert release["with"]["mode"] == scan["with"]["mode"]


@pytest.mark.spec("req-boot-release-tagged-last-5")
def test_gate_requires_the_release_pr_scan_and_excuses_it_only_off_a_release_pr() -> None:
    gate = _load(LINES)["jobs"]["gate"]
    assert "release-pr-cve" in _needs(gate)
    run = "\n".join(str(step.get("run", "")) for step in gate["steps"])
    arm = run[run.index('case "$R_RELEASE_PR_CVE" in') :]
    arm = arm[: arm.index("esac")]
    assert '[ "$RELEASE_PR" = "false" ] || die' in arm


@pytest.mark.spec("req-boot-release-tagged-last-5")
@pytest.mark.parametrize(
    ("event", "head_ref", "head_repo", "expected"),
    [
        ("pull_request", "release-please--branches--main--components--tap", REPO, "true"),
        ("pull_request", "release-please--branches--main--components--tap", "someone/tap", "false"),
        ("pull_request", "session/aws-box", REPO, "false"),
        ("schedule", "", "", "false"),
        ("merge_group", "", "", "false"),
    ],
)
def test_setup_names_the_release_pr_positively(
    tmp_path: Path, event: str, head_ref: str, head_repo: str, expected: str
) -> None:
    out = tmp_path / "out"
    out.write_text("")
    body = _body(LINES, "setup", "release-pr")
    env = {"EVENT_NAME": event, "HEAD_REF": head_ref, "HEAD_REPO": head_repo, "REPO": REPO, "GITHUB_OUTPUT": str(out)}
    done = _run(body, tmp_path, tmp_path, env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert out.read_text() == f"release_pr={expected}\n"
