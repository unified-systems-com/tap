"""Which migration checks a change triggers (tap.ci_triggers, tap#1420).

The from-zero and upgrade jobs are the only CI jobs that run the real migrations, and each runs
only on the change that could break what it proves. A trigger that misses a change leaves that
change unproven, so each trigger is pinned here, and so is the fail-closed answer for a change
that cannot be measured.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from tap import ci_triggers
from tap.ci_triggers import classify, lock_django_version, pyproject_django_requirement

pytestmark = pytest.mark.spec("req-boot-schema-from-models-5")


@pytest.mark.parametrize(
    "path",
    [
        "tap_grid/migrations/0002_x.py",
        "plugins/grid_fixtures/tap_plugin/grid_fixtures/migrations/0001_baseline.py",
        "tap_boot/shallow_reload.py",
        "tap_boot/management/commands/migrate.py",
        "tap_boot/management/commands/migrate_from_models.py",
        "tap_boot/model_schema.py",
        "tap/schema_parity.py",
    ],
)
def test_a_from_zero_trigger_fires_both_checks(path: str) -> None:
    found = classify([path])
    assert found.from_zero and found.upgrade


@pytest.mark.spec("req-boot-upgrade-parity-7")
@pytest.mark.parametrize(
    "path",
    [
        "tap_boot/upgrade_fixture.py",
        "tap_boot/upgrade_fixtures/v2.json",
        "tap/migration_transforms.py",
        "tap_boot/management/commands/upgrade_fixture.py",
        "tap_boot/management/commands/migration_transforms.py",
    ],
)
def test_the_fixtures_code_fires_upgrade_alone(path: str) -> None:
    found = classify([path])
    assert not found.from_zero and found.upgrade


@pytest.mark.parametrize(
    "path", ["tap_grid/migrations/__init__.py", "tap_grid/models.py", "docs/migrations/note.md", "README.md"]
)
def test_other_changes_fire_nothing(path: str) -> None:
    found = classify([path])
    assert not found.from_zero and not found.upgrade


def test_a_django_version_change_fires_both_and_a_plugin_scope_reads_only_migration_files() -> None:
    assert classify([], django_changed="the Django version in uv.lock (6.0.8 -> 6.0.9)").from_zero
    plugin = classify(["tap/schema_parity.py", "tap_plugin/x/migrations/0002_y.py"], scope="plugin")
    assert plugin.from_zero == ["migration file tap_plugin/x/migrations/0002_y.py"]
    assert classify(["tap_boot/upgrade_fixture.py"], scope="plugin").upgrade == []


def test_the_django_version_is_read_from_the_lock_and_the_requirement() -> None:
    lock = '[[package]]\nname = "django-ninja"\nversion = "1.5.0"\n\n[[package]]\nname = "django"\nversion = "6.0.8"\n'
    assert lock_django_version(lock) == "6.0.8"
    assert lock_django_version("") is None
    pyproject = '[project]\ndependencies = ["django-ninja>=1.5,<2", "django >= 6.0, <7"]\n'
    assert pyproject_django_requirement(pyproject) == "django>=6.0,<7"
    assert pyproject_django_requirement("[project]\n") is None


def _git(repo: Path, *argv: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *argv], check=True, capture_output=True
    )  # nosemgrep  # nosec B603 B607 — a temp repo the test made


@pytest.fixture(name="repo")
def _repo(tmp_path: Path) -> Path:
    if shutil.which("git") is None:
        pytest.skip("git is not on PATH")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    (repo / "uv.lock").write_text('[[package]]\nname = "django"\nversion = "6.0.8"\n', encoding="utf-8")
    (repo / "README.md").write_text("x\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "tag", "v0.1.0")
    return repo


def test_a_measured_change_reports_what_it_touched(repo: Path) -> None:
    (repo / "README.md").write_text("y\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "docs")
    assert ci_triggers.triggers(repo, "v0.1.0").lines()[:2] == ["from_zero=false", "upgrade=false"]
    (repo / "uv.lock").write_text('[[package]]\nname = "django"\nversion = "6.0.9"\n', encoding="utf-8")
    _git(repo, "commit", "-qam", "django")
    lines = ci_triggers.triggers(repo, "v0.1.0").lines()
    assert lines[:2] == ["from_zero=true", "upgrade=true"]
    assert any("6.0.8 -> 6.0.9" in line for line in lines)


def test_a_change_that_cannot_be_measured_fires_everything(repo: Path) -> None:
    found = ci_triggers.triggers(repo, "refs/tags/none")
    assert found.from_zero and found.upgrade
    assert "cannot be measured" in found.from_zero[0]


def test_the_cli_prints_the_two_outputs_first(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert ci_triggers.main(["--repo", str(repo), "--base", "v0.1.0"]) == 0
    assert capsys.readouterr().out.splitlines()[:2] == ["from_zero=false", "upgrade=false"]


@pytest.mark.parametrize("ref", ["--upload-pack=touch /tmp/x", "-c", "a..b", "", "main;rm"])
def test_a_revision_that_could_be_an_option_or_a_range_is_refused(tmp_path, ref: str) -> None:
    with pytest.raises(ci_triggers.RevisionError):
        ci_triggers.triggers(tmp_path, ref)


def test_main_refuses_a_bad_revision_with_exit_two(tmp_path, capsys) -> None:
    assert ci_triggers.main(["--repo", str(tmp_path), "--base=--output=/etc/x"]) == 2
    assert "not a plain git revision" in capsys.readouterr().err


def test_an_unreadable_manifest_fires_the_django_trigger(tmp_path, monkeypatch) -> None:
    """A failed `git show` is not "no change": a partial clone without the blob must still run."""
    monkeypatch.setattr(ci_triggers, "_show", lambda repo, ref, path: None)
    reason = ci_triggers.django_change(tmp_path, "aaaa", "bbbb")
    assert reason is not None and "could not be read" in reason
