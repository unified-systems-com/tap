"""The staged queue start (req-tap-aws-runtime-8, tap#1488)."""

from __future__ import annotations

import importlib
import os
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from tap import serving
from tap_cares.models import CollectionJobRunMode
from tap_cares.services import run_collection
from tap_cares.tests.fakes import HappyCollector
from tap_cares.tests.test_collection_lifecycle_batch import _register_and_fetch


def _steady_queue_for(supervisor: str) -> Any:
    import tap.settings as tap_settings

    try:
        with mock.patch.dict(os.environ, {serving.QUEUE_SUPERVISOR_ENV: supervisor}):
            return importlib.reload(tap_settings).STEADY_QUEUE
    finally:
        importlib.reload(tap_settings)


def _queues(options: Any) -> set[str]:
    return {q for w in options.workers for q in w.queues}


@pytest.mark.spec("req-tap-aws-runtime-8")
def test_stage_two_runs_only_the_preflight_worker_and_nothing_scheduled() -> None:
    options = _steady_queue_for(serving.QUEUE_SUPERVISOR_PREFLIGHT)
    assert _queues(options) == {serving.PREFLIGHT_QUEUE}
    assert options.dispatchers == [] and options.only_work and options.skip_recurring


@pytest.mark.spec("req-tap-aws-runtime-8")
def test_stage_three_runs_everything_but_the_preflight_worker() -> None:
    options = _steady_queue_for(serving.QUEUE_SUPERVISOR_FULL)
    assert _queues(options) == {"scheduler", "default", serving.WORKFLOW_QUEUE}
    assert len(options.dispatchers) == serving.QUEUE_DISPATCHERS
    assert not options.only_work and not options.skip_recurring


def test_an_unknown_supervisor_is_refused() -> None:
    from django.core.exceptions import ImproperlyConfigured

    with pytest.raises(ImproperlyConfigured, match=serving.QUEUE_SUPERVISOR_ENV):
        _steady_queue_for("everything")


def test_the_connection_budget_counts_both_supervisors_and_the_preflight_worker() -> None:
    # One formula, at the declared pool: the supervisors plus one process per worker config, the workflow queue included.
    assert serving.queue_processes(4) == serving.QUEUE_SUPERVISORS + len(serving.queue_threads(4)) == 6
    assert serving.QUEUE_THREADS[serving.PREFLIGHT_QUEUE] == 1


class _Recorder:
    """Stands in for the run_collector task: records which queue each enqueue went to."""

    def __init__(self) -> None:
        self.queue_names: list[str | None] = []
        self._pending: str | None = None

    def using(self, *, queue_name: str) -> _Recorder:
        self._pending = queue_name
        return self

    def enqueue(self, *args: Any, **kwargs: Any) -> Any:
        self.queue_names.append(self._pending)
        self._pending = None
        return mock.Mock(id="")


@pytest.mark.django_db
@pytest.mark.spec("req-tap-aws-runtime-8")
@pytest.mark.parametrize(
    "run_mode,expected",
    [(CollectionJobRunMode.SELF_TEST_ONLY, serving.PREFLIGHT_QUEUE), (CollectionJobRunMode.FULL, None)],
)
def test_only_a_self_test_goes_to_the_preflight_queue(isolate_collector_registry, monkeypatch, run_mode, expected):
    col = _register_and_fetch(f"stage-{run_mode}", HappyCollector)
    recorder = _Recorder()
    monkeypatch.setattr("tap_cares.services.run_collector", recorder)
    run_collection(col, run_mode=run_mode)
    assert recorder.queue_names == [expected]


def _process(kind: str, queues: str = "", hostname: str | None = None) -> None:
    import socket

    from steady_queue.models.process import Process

    Process.objects.create(
        kind=kind,
        name=f"{kind}-{queues or 'x'}-{hostname or 'here'}",
        pid=1,
        hostname=hostname or socket.gethostname(),
        last_heartbeat_at=timezone.now(),
        metadata={"queues": queues} if queues else {},
    )


@pytest.fixture
def fired(tmp_path: Path, monkeypatch) -> Path:
    """This launch's stage-3 flag, written a second ago."""
    flag = tmp_path / "tap-queue" / "stage3"
    flag.parent.mkdir()
    flag.touch()
    then = timezone.now().timestamp() - 1
    os.utime(flag, (then, then))
    monkeypatch.setattr(serving, "QUEUE_STAGE3_FLAG", str(flag))
    return flag


_STAGE3 = (("Worker", "scheduler"), ("Worker", "default"), ("Dispatcher", ""), ("Scheduler", ""))


@pytest.mark.django_db
@pytest.mark.spec("req-tap-aws-runtime-8")
def test_confirm_fails_until_every_stage_three_process_is_alive(fired: Path) -> None:
    _process("Worker", "preflight")
    with pytest.raises(CommandError, match="scheduler worker, default worker, dispatcher, scheduler"):
        call_command("queue_stage", "confirm")
    _process("Worker", "scheduler")
    _process("Worker", "default")
    _process("Dispatcher")
    _process("Scheduler")
    call_command("queue_stage", "confirm")


@pytest.mark.django_db
def test_a_stale_heartbeat_does_not_confirm(fired: Path) -> None:
    import steady_queue
    from steady_queue.models.process import Process

    for kind, queues in (("Worker", "scheduler"), ("Worker", "default"), ("Dispatcher", ""), ("Scheduler", "")):
        _process(kind, queues)
    Process.objects.update(
        last_heartbeat_at=timezone.now() - steady_queue.process_alive_threshold - timedelta(seconds=1)
    )
    with pytest.raises(CommandError, match="not confirmed"):
        call_command("queue_stage", "confirm")


def test_fire_writes_the_flag(tmp_path: Path, monkeypatch) -> None:
    flag = tmp_path / "tap-queue" / "stage3"
    flag.parent.mkdir()
    monkeypatch.setattr(serving, "QUEUE_STAGE3_FLAG", str(flag))
    call_command("queue_stage", "fire")
    assert flag.exists()


def test_fire_refuses_without_the_staged_mount(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(serving, "QUEUE_STAGE3_FLAG", str(tmp_path / "missing" / "stage3"))
    with pytest.raises(CommandError, match="staged queues"):
        call_command("queue_stage", "fire")


@pytest.mark.django_db
@pytest.mark.spec("req-tap-aws-runtime-8")
def test_another_hosts_live_processes_never_confirm_this_one(fired: Path) -> None:
    """After an update the old container's rows stay inside the alive threshold for minutes."""
    for kind, queues in (("Worker", "scheduler"), ("Worker", "default"), ("Dispatcher", ""), ("Scheduler", "")):
        _process(kind, queues, hostname="old-container")
    with pytest.raises(CommandError, match="not confirmed"):
        call_command("queue_stage", "confirm")


@pytest.mark.django_db
@pytest.mark.spec("req-tap-aws-runtime-8")
def test_nothing_confirms_before_stage_three_is_fired(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(serving, "QUEUE_STAGE3_FLAG", str(tmp_path / "tap-queue" / "stage3"))
    for kind, queues in _STAGE3:
        _process(kind, queues)
    with pytest.raises(CommandError, match="stage 3 not fired"):
        call_command("queue_stage", "confirm")


@pytest.mark.django_db
@pytest.mark.spec("req-tap-aws-runtime-8")
def test_an_earlier_launch_on_this_host_never_confirms_this_one(fired: Path) -> None:
    """A same-container restart keeps the hostname, and the old rows can still be heartbeat-fresh."""
    from steady_queue.models.process import Process

    for kind, queues in _STAGE3:
        _process(kind, queues)
    Process.objects.update(created_at=timezone.now() - timedelta(seconds=30))
    with pytest.raises(CommandError, match="not confirmed"):
        call_command("queue_stage", "confirm")
