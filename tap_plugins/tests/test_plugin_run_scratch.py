"""Run scratch placement, staging, the sizing hint and the adoption note.

`tap_plugins/specs/spec-tap-plugin-data-directory.md`: `req-tap-plugin-datadir-scratch` (placement and
report criteria), `-staging`, `-scratch-hint` and `-scratch-adoption`; owner rulings PS1-PS4, 2026-12-07.
The criteria that need a real run are in ``tap_cares/tests/test_run_scratch.py``.
"""

from __future__ import annotations

import fcntl
import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tap import volume_mount
from tap.jsonfiles import load_json_file, validate_json
from tap_plugins.datadir import (
    ScratchUnavailable,
    _facts,
    _lock,
    _placement,
    _provision,
    _report,
    data_dir_stage,
    run_scratch_dir,
    sweep_staging,
)
from tap_plugins.datadir._scratch import RUNS_DIRNAME, STAGING_DIRNAME
from tap_plugins.manifest import DataDirectoryDeclaration, PluginManifestError, ScratchDeclaration, load_manifest

_REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def pd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: Any) -> Iterator[Any]:
    """A temporary volume and ephemeral root and a controllable set of declaring plugins (as the datadir tests)."""
    volume = tmp_path / "volume"
    volume.mkdir()
    ephemeral = tmp_path / "home" / "ephemeral"
    monkeypatch.setattr(_placement, "EPHEMERAL_ROOT", ephemeral)
    monkeypatch.setattr(volume_mount, "root_device", lambda: -1)
    settings.TAP_PLUGIN_DATA_ROOT = ""
    settings.TAP_FILES_ROOT = ""
    declared: dict[str, tuple[DataDirectoryDeclaration, str]] = {}
    monkeypatch.setattr(_placement, "declared_directories", lambda: dict(sorted(declared.items())))
    _placement.reset_verdicts()
    _lock.release_all()

    def enable() -> Path:
        settings.TAP_PLUGIN_DATA_ROOT = str(volume)
        _placement.reset_verdicts()
        return volume

    def declare(slug: str) -> Path:
        declaration = DataDirectoryDeclaration(purpose="Datasets.", durability="state", max_bytes=4096, executes=False)
        declared[slug] = (declaration, "1.0.0")
        _provision.provision(volume, slug, declaration, "1.0.0", ephemeral=False)
        return volume / slug

    yield SimpleNamespace(volume=volume, ephemeral=ephemeral, enable=enable, declare=declare)
    _placement.reset_verdicts()
    _lock.release_all()


# --------------------------------------------------------------------------- placement


@pytest.mark.spec("req-tap-plugin-datadir-scratch-6")
def test_without_a_volume_scratch_is_ephemeral_and_reported_so(pd: Any) -> None:
    run = uuid.uuid4()
    path = run_scratch_dir("acme", run)
    assert path == (pd.ephemeral / RUNS_DIRNAME / "acme" / str(run)).resolve()
    section = _report.scratch_section("acme", None)
    assert section["location"] == "ephemeral" and section["runs"] == 1 and section["peak_bytes"] is None


@pytest.mark.spec("req-tap-plugin-datadir-scratch-6")
def test_with_a_volume_scratch_is_on_it_and_a_broken_volume_refuses(pd: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    pd.enable()
    run = uuid.uuid4()
    assert run_scratch_dir("acme", run) == (pd.volume / RUNS_DIRNAME / "acme" / str(run)).resolve()
    assert _report.scratch_section("acme", None)["location"] == "volume"
    monkeypatch.setattr(volume_mount, "root_device", lambda: os.stat(pd.volume).st_dev)  # now "not mounted"
    _placement.reset_verdicts()
    with pytest.raises(ScratchUnavailable, match="failed the mount test"):
        run_scratch_dir("acme", uuid.uuid4())
    assert not (pd.ephemeral / RUNS_DIRNAME).exists(), "never falls back to the ephemeral root"


@pytest.mark.spec("req-tap-plugin-datadir-scratch-2")
@pytest.mark.parametrize(
    ("slug", "run"), [("acme", "not-a-run"), ("../etc", "0193a7c2-0000-7000-8000-000000000001"), ("acme", None)]
)
def test_a_bad_slug_or_run_id_is_refused(pd: Any, slug: str, run: Any) -> None:
    with pytest.raises(ScratchUnavailable):
        run_scratch_dir(slug, run)


@pytest.mark.spec("req-tap-plugin-datadir-scratch-7")
def test_the_report_carries_scratch_and_the_runs_tree_is_never_a_stray(pd: Any) -> None:
    pd.enable()
    run_scratch_dir("acme", uuid.uuid4())
    run_scratch_dir("acme", uuid.uuid4())
    classified = _facts.classify_root(pd.volume, set())
    assert RUNS_DIRNAME not in classified["orphans"] + classified["strays"]
    section = _report.scratch_section("acme", ScratchDeclaration(peak_bytes=1024))
    assert section["runs"] == 2 and section["peak_bytes"] == 1024 and section["measurement"]["available"]
    schema = load_json_file(_REPO / "tap_plugins" / "schemas" / "plugin-report.schema.json")
    scratch_schema = {**schema["$defs"]["scratch"], "$defs": schema["$defs"]}
    validate_json(section, scratch_schema)


# --------------------------------------------------------------------------- staging


@pytest.mark.spec("req-tap-plugin-datadir-staging-1")
def test_a_stage_is_cleaned_at_exit_and_what_it_published_stays(pd: Any) -> None:
    pd.enable()
    home = pd.declare("acme")
    with data_dir_stage("acme") as stage:
        (stage / "build").mkdir()
        (stage / "build" / "db.sqlite").write_bytes(b"new")
        os.replace(stage / "build", home / "current")
        (stage / "leftover").write_bytes(b"x")
    assert (home / "current" / "db.sqlite").read_bytes() == b"new"
    assert list((home / STAGING_DIRNAME).iterdir()) == []
    with pytest.raises(RuntimeError), data_dir_stage("acme") as stage:
        (stage / "half").write_bytes(b"x")
        raise RuntimeError("the refresh fails")
    assert list((home / STAGING_DIRNAME).iterdir()) == []


@pytest.mark.spec("req-tap-plugin-datadir-staging-4")
def test_a_cleanup_failure_never_replaces_the_blocks_outcome(
    pd: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """tap#1859: a block that published returns normally when its leftover cannot be removed, and a block that
    raised re-raises its own exception, not the cleanup's; the stage and its lock stay for the sweep."""
    import logging

    from tap_plugins.datadir import _scratch

    pd.enable()
    home = pd.declare("acme")

    def _fails(path: Path) -> bool:
        raise PermissionError("leftover not writable")

    monkeypatch.setattr(_scratch, "_remove_tree", _fails)
    with caplog.at_level(logging.WARNING, logger="tap_plugins.datadir._scratch"):
        with data_dir_stage("acme") as stage:
            (stage / "built").write_bytes(b"new")
            os.replace(stage / "built", home / "current")
        assert (home / "current").read_bytes() == b"new", "the publication stands"
        with pytest.raises(RuntimeError, match="the refresh fails"), data_dir_stage("acme"):
            raise RuntimeError("the refresh fails")
    records = [r.getMessage() for r in caplog.records if "[5c27]" in r.getMessage()]
    assert len(records) == 2 and all("PermissionError" in r and "leftover not writable" not in r for r in records)
    assert len(list((home / STAGING_DIRNAME).glob("*.lock"))) == 2, "each stage keeps its lock for the sweep"


@pytest.mark.spec("req-tap-plugin-datadir-scratch-10")
def test_automatic_removal_never_crosses_a_mount(pd: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """tap#1859: a directory on another device beneath a tree core removes (a mount) is never entered."""
    from tap_plugins.datadir import _scratch

    pd.enable()
    home = pd.declare("acme")
    tree = home / STAGING_DIRNAME / uuid.uuid4().hex
    (tree / "mounted").mkdir(parents=True)
    (tree / "mounted" / "theirs").write_bytes(b"keep")
    (tree / "ours").write_bytes(b"x")
    mounted = str(tree / "mounted")
    real_stat = os.stat

    def _stat(path: Any, *args: Any, dir_fd: Any = None, **kwargs: Any) -> Any:
        st = real_stat(path, *args, dir_fd=dir_fd, **kwargs)
        if path == "mounted":  # the walk stats entries by name relative to their directory's descriptor
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev + 1, *tuple(st)[3:]))
        return st

    monkeypatch.setattr(os, "stat", _stat)  # the purge walker's own os.stat
    assert _scratch._remove_tree(tree) is False
    assert (tree / "mounted" / "theirs").read_bytes() == b"keep", "nothing on the other device is touched"
    assert os.path.isdir(mounted)


@pytest.mark.spec("req-tap-plugin-datadir-scratch-10")
def test_automatic_removal_never_empties_a_tree_that_is_itself_a_mount(pd: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1861 review: when the tree to remove is itself a mount point, nothing in it is touched."""
    from tap_plugins.datadir import _scratch

    pd.enable()
    home = pd.declare("acme")
    tree = home / STAGING_DIRNAME / uuid.uuid4().hex
    tree.mkdir(parents=True)
    (tree / "theirs").write_bytes(b"keep")
    real_fstat = os.fstat
    calls = {"n": 0}

    def _fstat(fd: int) -> Any:
        st = real_fstat(fd)
        calls["n"] += 1
        if calls["n"] == 2:  # the parent's, read after the tree's: a different device, as above a mount
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev + 1, *tuple(st)[3:]))
        return st

    monkeypatch.setattr(os, "fstat", _fstat)
    assert _scratch._remove_tree(tree) is False
    assert (tree / "theirs").read_bytes() == b"keep"


@pytest.mark.spec("req-tap-plugin-datadir-scratch-9")
def test_scratch_env_never_recreates_a_run_directory_removed_while_it_works(
    pd: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1861 review: the run's scratch removed between scratch_env's mkdirs is refused, never recreated."""
    from tap_plugins.datadir import _scratch

    run_dir = run_scratch_dir("acme", uuid.uuid4())
    real_mkdir = os.mkdir
    calls = {"n": 0}

    def _mkdir(path: Any, mode: int = 0o777, *, dir_fd: Any = None) -> None:
        calls["n"] += 1
        if calls["n"] == 2:  # the run ends and its scratch is removed between two of the mkdirs
            _scratch._remove_tree(run_dir)
        real_mkdir(path, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "mkdir", _mkdir)
    with pytest.raises(_scratch.ScratchUnavailable, match="its run has ended"):
        _scratch.scratch_env(run_dir)
    assert not run_dir.exists(), "the removed run directory is not recreated"


@pytest.mark.spec("req-tap-plugin-datadir-staging-2")
@pytest.mark.spec("req-tap-plugin-datadir-staging-3")
def test_the_sweep_takes_only_stages_whose_holder_is_gone(pd: Any) -> None:
    pd.enable()
    home = pd.declare("acme")
    (home / ".keep-me").mkdir()  # the plugin's own dot-named entry: never core's to touch
    (home / "data.db").write_bytes(b"live")
    staging = home / STAGING_DIRNAME
    staging.mkdir(mode=0o700)
    # An orphan: a stage whose lock file exists and nobody holds (its process was killed).
    dead, busy = uuid.uuid4().hex, uuid.uuid4().hex
    orphan = staging / dead
    orphan.mkdir()
    (orphan / "partial").write_bytes(b"x" * 64)
    (staging / f"{dead}.lock").touch()
    # A live stage: held exclusive by this process for the duration.
    live = staging / busy
    live.mkdir()
    fd = os.open(staging / f"{busy}.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        # Taken from another descriptor, as another process would: the held lock refuses it.
        removed = sweep_staging(["acme"])
    finally:
        os.close(fd)
    assert removed == [str(orphan)]
    assert not orphan.exists() and not (staging / f"{dead}.lock").exists()
    assert live.exists() and (staging / f"{busy}.lock").exists()
    assert (home / ".keep-me").is_dir() and (home / "data.db").read_bytes() == b"live"


@pytest.mark.spec("req-tap-plugin-datadir-staging-3")
def test_the_sweep_ignores_a_lock_name_it_did_not_make_and_a_lock_with_no_stage(pd: Any) -> None:
    """PR #1857 review: a malformed lock name never becomes a path to delete (an empty or ".." stem would
    point at the staging root or the plugin's own directory), and a lock whose stage does not exist yet
    (its creator between publishing and taking it) is never unlinked."""
    pd.enable()
    home = pd.declare("acme")
    (home / "data.db").write_bytes(b"live")
    staging = home / STAGING_DIRNAME
    staging.mkdir(mode=0o700)
    (staging / "keep").mkdir()
    (staging / "keep" / "sentinel").write_bytes(b"s")
    for odd in (".lock", "...lock", "keep.lock", "NOT-HEX.lock"):
        (staging / odd).touch()
    fresh = uuid.uuid4().hex
    (staging / f"{fresh}.lock").touch()  # published, not yet held, no stage yet
    assert sweep_staging(["acme"]) == []
    assert (home / "data.db").read_bytes() == b"live"
    assert (staging / "keep" / "sentinel").read_bytes() == b"s"
    assert all((staging / odd).exists() for odd in (".lock", "...lock", "keep.lock", "NOT-HEX.lock"))
    assert (staging / f"{fresh}.lock").exists()


# --------------------------------------------------------------------------- the sizing hint

_BASE = 'manifest_version = "0"\nplugin_version = "0.1.0"\nslug = "acme"\nname = "Acme"\n'


def _load(tmp_path: Path, body: str) -> Any:
    (tmp_path / "tap-plugin.toml").write_text(_BASE + body, encoding="utf-8")
    return load_manifest(tmp_path)


@pytest.mark.spec("req-tap-plugin-datadir-scratch-hint-1")
@pytest.mark.parametrize(
    ("body", "error"),
    [
        ("[scratch]\n", "scratch.peak_bytes is required"),
        ("[scratch]\npeak_bytes = 0\n", "positive integer"),
        ("[scratch]\npeak_bytes = -3\n", "positive integer"),
        ("[scratch]\npeak_bytes = 1.5\n", "positive integer"),
        ('[scratch]\npeak_bytes = "1024"\n', "positive integer"),
        ("[scratch]\npeak_bytes = true\n", "positive integer"),
        ("[scratch]\npeak_bytes = 10\nquota = 5\n", "unknown keys \\['quota'\\]"),
    ],
)
def test_the_scratch_table_is_optional_and_strict(tmp_path: Path, body: str, error: str) -> None:
    assert _load(tmp_path, "").scratch is None
    assert _load(tmp_path, "[scratch]\npeak_bytes = 402653184\n").scratch == ScratchDeclaration(402653184)
    with pytest.raises(PluginManifestError, match=error):
        _load(tmp_path, body)


@pytest.mark.spec("req-tap-plugin-datadir-scratch-hint-2")
@pytest.mark.spec("req-tap-plugin-datadir-scratch-adoption-1")
def test_validate_plugin_reports_the_hint_and_notes_own_temporary_files(tmp_path: Path) -> None:
    from tap_plugins.validate.service import ValidationResult, _check_scratch

    (tmp_path / "work.py").write_text("import tempfile\n\nWHERE = tempfile.mkdtemp()\n", encoding="utf-8")
    (tmp_path / "other.py").write_text(
        "from tempfile import NamedTemporaryFile as ntf\n\nntf(delete=False)\n", encoding="utf-8"
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text("import tempfile\ntempfile.mkdtemp()\n", encoding="utf-8")
    manifest = _load(tmp_path, "[scratch]\npeak_bytes = 1024\n")
    result = ValidationResult(ok=True, level="structure", plugin_path=str(tmp_path), strict=False)
    _check_scratch(tmp_path, manifest, result)
    check = result.checks[-1]
    assert check.status == "pass", "a note, never a refusal"
    assert check.details == {"peak_bytes": 1024}
    noted = sorted((str(m.path), m.text.split(":", 1)[0]) for m in check.messages if m.path)
    assert noted == [("other.py", "calls tempfile.NamedTemporaryFile"), ("work.py", "calls tempfile.mkdtemp")]
