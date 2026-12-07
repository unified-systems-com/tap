"""Core-owned per-run scratch on real runs (`req-tap-plugin-datadir-scratch`; owner ruling PS1, 2026-12-07).

A run of the action kit asks for scratch with no `[data_directory]` declared; its directory goes when the
run closes, when the mop-up abandons it, and in the sweep, which spares every running run.
"""

from __future__ import annotations

import stat
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tap import volume_mount
from tap_cares import run_lifecycle
from tap_cares.models import ActionJob
from tap_cares.run_context import RunContext
from tap_cares.tests import action_kit as kit
from tap_plugins.datadir import ScratchUnavailable, _placement, run_scratch_dir
from tap_plugins.datadir._scratch import RUNS_DIRNAME

pytestmark = pytest.mark.django_db


@pytest.fixture
def ephemeral(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: Any) -> Iterator[Path]:
    """No plugin data volume: scratch lands under a temporary ephemeral root."""
    root = tmp_path / "ephemeral"
    monkeypatch.setattr(_placement, "EPHEMERAL_ROOT", root)
    monkeypatch.setattr(volume_mount, "root_device", lambda: -1)
    settings.TAP_PLUGIN_DATA_ROOT = ""
    _placement.reset_verdicts()
    yield root / RUNS_DIRNAME
    _placement.reset_verdicts()


def _run(world: Any, body: Any, capture: Any) -> Any:
    kit.BODIES["conf"] = body
    with capture(execute=True):
        return world.run(world.configure("conf"))


@pytest.mark.spec("req-tap-plugin-datadir-scratch-1")
@pytest.mark.spec("req-tap-plugin-datadir-scratch-3")
def test_a_run_gets_scratch_with_no_declaration_and_loses_it_at_its_close(
    world: Any, ephemeral: Path, django_capture_on_commit_callbacks: Any
) -> None:
    seen: dict[str, Any] = {}

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        path = ctx.scratch_dir()
        (path / "work.txt").write_text("in flight", encoding="utf-8")
        seen.update(path=path, again=ctx.scratch_dir(), mode=stat.S_IMODE(path.stat().st_mode), job=ctx.job_entity_id)

    job = _run(world, body, django_capture_on_commit_callbacks)
    assert job.status == "complete", job.failure
    assert seen["path"] == seen["again"] == (ephemeral / kit.SCOPE / str(seen["job"])).resolve()
    assert seen["mode"] == 0o700
    assert not seen["path"].exists(), "the close removes the run's scratch"


@pytest.mark.spec("req-tap-plugin-datadir-scratch-3")
def test_a_context_kept_past_its_runs_close_cannot_recreate_its_scratch(
    world: Any, ephemeral: Path, django_capture_on_commit_callbacks: Any
) -> None:
    """PR #1857 review: a context held after its run closed (an emitter that caught the exception its close
    raised, say) must not recreate the scratch the close removed."""
    seen: dict[str, Any] = {}

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        seen.update(ctx=ctx, path=ctx.scratch_dir())

    job = _run(world, body, django_capture_on_commit_callbacks)
    assert job.status == "complete", job.failure
    assert not seen["path"].exists()
    with pytest.raises(ScratchUnavailable, match="not running"):
        seen["ctx"].scratch_dir()
    assert not seen["path"].exists(), "a closed run's scratch is never recreated"


@pytest.mark.spec("req-tap-plugin-datadir-scratch-3")
def test_a_failed_run_loses_its_scratch_too(
    world: Any, ephemeral: Path, django_capture_on_commit_callbacks: Any
) -> None:
    seen: dict[str, Path] = {}

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        seen["path"] = ctx.scratch_dir()
        raise RuntimeError("the action fails")

    job = _run(world, body, django_capture_on_commit_callbacks)
    assert job.status == "failed"
    assert not seen["path"].exists()


@pytest.mark.spec("req-tap-plugin-datadir-scratch-4")
def test_a_run_abandoned_mid_way_loses_its_scratch(
    world: Any, ephemeral: Path, django_capture_on_commit_callbacks: Any
) -> None:
    """The run's process is as good as dead: the mop-up abandons it while its scratch is still there."""
    seen: dict[str, Any] = {}

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        path = ctx.scratch_dir()
        (path / "half.bin").write_bytes(b"x" * 16)
        with django_capture_on_commit_callbacks(execute=True):
            seen["abandoned"] = run_lifecycle.abandon(
                ActionJob, ctx.job_entity_id, "abandoned", "its worker died (test)"
            )
        seen["left"] = path.exists()
        seen["path"] = path

    job = _run(world, body, django_capture_on_commit_callbacks)
    assert seen["abandoned"] is True and job.status == "abandoned"
    assert seen["left"] is False, "the abandon removes the scratch at once"


@pytest.mark.spec("req-tap-plugin-datadir-scratch-5")
def test_the_sweep_spares_a_running_run_and_closing_one_spares_the_other(
    world: Any, ephemeral: Path, django_capture_on_commit_callbacks: Any
) -> None:
    seen: dict[str, Any] = {}
    gone_run = str(uuid.uuid4())  # a run that does not exist, as after a crash and a grid reset
    other_live = str(uuid.uuid4())

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        mine = ctx.scratch_dir()
        stale = run_scratch_dir(kit.SCOPE, gone_run)
        sibling = run_scratch_dir(kit.SCOPE, other_live)
        # Closing another run removes only that run's directory.
        from tap_plugins.datadir import remove_run_scratch

        assert remove_run_scratch(other_live) == 1
        seen["sibling_gone"] = not sibling.exists()
        seen["mine_after_sibling"] = mine.exists()
        swept = run_lifecycle.sweep_run_storage()
        seen.update(stale=stale, mine=mine, swept=swept)
        seen["mine_after_sweep"] = mine.exists()

    job = _run(world, body, django_capture_on_commit_callbacks)
    assert job.status == "complete", job.failure
    assert seen["sibling_gone"] and seen["mine_after_sibling"]
    assert seen["mine_after_sweep"], "the sweep never removes a running run's directory"
    assert str(seen["stale"]) in seen["swept"]["scratch"] and not seen["stale"].exists()


@pytest.mark.spec("req-tap-plugin-datadir-scratch-2")
def test_a_context_with_no_run_has_no_scratch(ephemeral: Path) -> None:
    ctx = RunContext(owner_slug=kit.SCOPE)
    with pytest.raises(ScratchUnavailable, match="no run behind it"):
        ctx.scratch_dir()
    assert not ephemeral.exists(), "nothing is created"


@pytest.mark.spec("req-tap-plugin-datadir-scratch-env-1")
def test_the_scratch_environment_lives_inside_the_run(
    world: Any, ephemeral: Path, django_capture_on_commit_callbacks: Any
) -> None:
    seen: dict[str, Any] = {}

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        env = ctx.scratch_env()
        seen.update(env=env, root=ctx.scratch_dir(), exist=all(Path(v).is_dir() for v in env.values()))

    _run(world, body, django_capture_on_commit_callbacks)
    env, root = seen["env"], seen["root"]
    assert seen["exist"], "every variable names a directory that exists while the run runs"
    assert set(env) == {"HOME", "TMPDIR", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"}
    for value in env.values():
        assert Path(value).is_relative_to(root)
