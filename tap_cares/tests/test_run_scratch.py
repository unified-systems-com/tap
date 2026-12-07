"""Core-owned per-run scratch on real runs (`req-tap-plugin-datadir-scratch`; owner ruling PS1, 2026-12-07).

A run of the action kit asks for scratch with no `[data_directory]` declared; its directory goes when the
run closes, when the mop-up abandons it, and in the sweep, which spares every running run.
"""

from __future__ import annotations

import stat
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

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


# --- a real collector run (tap#1859 must-fix: every test above runs on the action kit) ---------------

COLLECTOR_SCOPE = "scratch_collector_kit"


class _ScratchCollector:
    """Records what scratch a real collection run is handed, and what a mid-run sweep leaves of it."""

    seen: ClassVar[dict[str, Any]] = {}

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        path = ctx.scratch_dir()
        env = ctx.scratch_env()
        swept = run_lifecycle.sweep_run_storage()
        type(self).seen.update(
            path=path,
            mode=stat.S_IMODE(path.stat().st_mode),
            env=env,
            env_dirs=all(Path(v).is_dir() and Path(v).is_relative_to(path) for v in env.values()),
            swept=swept,
            after_sweep=path.is_dir(),
        )


@pytest.mark.django_db(transaction=True)
@pytest.mark.spec("req-tap-plugin-datadir-scratch-8")
def test_a_real_collection_run_gets_scratch_keyed_by_its_job_and_loses_it_at_its_close(
    ephemeral: Path, isolate_collector_registry: None
) -> None:
    """tap#1859 must-fix: a collector's scratch comes from its CollectionJob (``tasks.py`` attach_run), the
    directory a mid-run sweep spares, and its close removes."""
    from tap_cares.collectors import CollectorBase
    from tap_cares.models import CollectionJob, Collector
    from tap_cares.registry import reconcile_collector_nodes, register_collector
    from tap_cares.services import run_collection
    from tap_cares.tests.fakes import NotConfigurable, seed_test_configurations

    cls = type("ScratchCollector", (NotConfigurable, _ScratchCollector, CollectorBase), {})
    _ScratchCollector.seen.clear()
    register_collector(
        key="scratch", cls=cls, scope=COLLECTOR_SCOPE, name="Scratch fixture", description="Uses run scratch."
    )
    reconcile_collector_nodes()
    seed_test_configurations()
    collector = Collector.objects.get(collector_registry=f"{COLLECTOR_SCOPE}:scratch")

    job = run_collection(collector)
    job = CollectionJob.objects.get(entity_id=job.entity_id)
    assert job.status == "complete", job.failure
    seen = _ScratchCollector.seen
    assert seen["path"] == (ephemeral / COLLECTOR_SCOPE / str(job.entity_id)).resolve()
    assert seen["mode"] == 0o700
    assert seen["env_dirs"], "every scratch_env variable is a directory inside the run's scratch"
    assert seen["after_sweep"] and str(seen["path"]) not in seen["swept"]["scratch"], (
        "a running run's scratch is spared"
    )
    assert not seen["path"].exists(), "the collection run's close removes its scratch"


@pytest.mark.spec("req-tap-plugin-datadir-scratch-9")
def test_a_run_that_ends_while_its_scratch_is_made_leaves_none(
    world: Any, ephemeral: Path, django_capture_on_commit_callbacks: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """tap#1859: the status is read again once the directory exists; a run that ended in between (a close or
    an abandon that committed after the first read) gets its new directory removed, not left for the sweep."""
    seen: dict[str, Any] = {}
    reads = {"n": 0}
    real = RunContext._scratch_run_status

    def flip(model: Any, run_id: Any) -> Any:
        reads["n"] += 1
        return "complete" if reads["n"] == 2 else real(model, run_id)

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        monkeypatch.setattr(RunContext, "_scratch_run_status", staticmethod(flip))
        try:
            ctx.scratch_dir()
        except ScratchUnavailable as exc:
            seen["refused"] = str(exc)
        finally:
            monkeypatch.setattr(RunContext, "_scratch_run_status", staticmethod(real))
        seen["dir"] = ephemeral / kit.SCOPE / str(ctx.job_entity_id)  # computed, never created here
        # Checked here, inside the still-running run, so the run's own close cannot be what removed it
        # (#1861 review, Codex 3): the refusing call itself must have.
        seen["gone_at_refusal"] = not seen["dir"].exists()

    _run(world, body, django_capture_on_commit_callbacks)
    assert "ended while its scratch was being made" in seen["refused"]
    assert reads["n"] == 2
    assert seen["gone_at_refusal"], "what the call made is removed by the call, not left for the close or the sweep"
