"""Force-stop a run by killing the worker that holds it (req-tap-cares-cancel-stop, Issue# 1833 - tap).

Builds steady-queue's own rows (`Job`, `Process`, `ClaimedExecution`) as `test_reaper` does, and
points the `Process` at a real throwaway child process so the kill is observed, not assumed.
"""

from __future__ import annotations

import socket
import subprocess
import sys
from collections.abc import Iterator
from io import StringIO
from typing import Any

import pytest
from django.contrib.auth.models import Group
from django.core.management import CommandError, call_command
from django.utils import timezone

from tap_auth.actors import acting_as
from tap_auth.errors import CapabilityDenied
from tap_cares.models import CollectionJob
from tap_cares.runs import FAILURE_STOPPED, ClosedBy, RunStatus
from tap_cares.services.stop import StopRefused, stop_run

pytestmark = pytest.mark.django_db


@pytest.fixture
def worker() -> Iterator[subprocess.Popen[bytes]]:
    """A real process standing in for a steady-queue worker fork."""
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        yield child
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=10)


@pytest.fixture
def operator(django_user_model: Any) -> Any:
    user = django_user_model.objects.create_user(username="stop-operator", password="x")
    user.groups.add(Group.objects.get(name="tap_admin"))
    return user


def _process(pid: int, hostname: str | None = None) -> Any:
    from steady_queue.models import Process

    return Process.objects.create(
        kind="Worker",
        last_heartbeat_at=timezone.now(),
        pid=pid,
        hostname=hostname if hostname is not None else socket.gethostname(),
        name=f"worker-{pid}",
    )


def _running_job(process: Any | None, *, status: str = RunStatus.RUNNING, **closed: Any) -> CollectionJob:
    from steady_queue.models import ClaimedExecution, Job

    task = Job.objects.create(
        queue_name="default", class_name="tap_cares.tasks.run_collector", arguments={"args": [], "kwargs": {}}
    )
    now = timezone.now()
    job: CollectionJob = CollectionJob.objects.create(
        name="stop fixture",
        description="",
        status=status,
        task_result_id=str(task.pk),
        started_at=now,
        task_started_at=now,
        **closed,
    )
    CollectionJob.objects.filter(pk=job.pk).update(owner_job_id=job.entity_id)  # type: ignore[misc]
    if process is not None:
        ClaimedExecution.objects.create(job=task, process=process)
    job.refresh_from_db()
    return job


def _still_running(child: subprocess.Popen[bytes]) -> bool:
    return child.poll() is None


@pytest.mark.spec("req-tap-cares-cancel-stop-2")
def test_a_run_that_is_not_running_is_refused(worker: Any, operator: Any) -> None:
    job = _running_job(
        _process(worker.pid),
        status=RunStatus.COMPLETE,
        conclusion="complete",
        finished_at=timezone.now(),
        report={"schema_version": "1"},
    )
    with acting_as(operator), pytest.raises(StopRefused, match="not running"):
        stop_run(str(job.entity_id), reason="test")
    assert _still_running(worker)


@pytest.mark.spec("req-tap-cares-cancel-stop-2")
def test_a_run_with_no_claimed_task_is_refused(worker: Any, operator: Any) -> None:
    job = _running_job(None)
    with acting_as(operator), pytest.raises(StopRefused, match="no claimed queue task"):
        stop_run(str(job.entity_id), reason="test")
    assert _still_running(worker)


@pytest.mark.spec("req-tap-cares-cancel-stop-2")
def test_a_run_held_on_another_host_is_refused(worker: Any, operator: Any) -> None:
    job = _running_job(_process(worker.pid, hostname="some-other-host"))
    with acting_as(operator), pytest.raises(StopRefused, match="not this host"):
        stop_run(str(job.entity_id), reason="test")
    assert _still_running(worker)
    job.refresh_from_db()
    assert job.status == RunStatus.RUNNING


@pytest.mark.spec("req-tap-cares-cancel-stop-3")
def test_runs_sharing_the_worker_are_named_and_refused_without_force(worker: Any, operator: Any) -> None:
    process = _process(worker.pid)
    target, neighbour = _running_job(process), _running_job(process)
    with acting_as(operator), pytest.raises(StopRefused, match=str(neighbour.entity_id)):
        stop_run(str(target.entity_id), reason="test")
    assert _still_running(worker)
    for job in (target, neighbour):
        job.refresh_from_db()
        assert job.status == RunStatus.RUNNING


@pytest.mark.spec("req-tap-cares-cancel-stop-4")
def test_force_closes_every_run_in_the_worker_then_kills_it(worker: Any, operator: Any) -> None:
    process = _process(worker.pid)
    target, neighbour = _running_job(process), _running_job(process)
    with acting_as(operator):
        stopped = stop_run(str(target.entity_id), reason="vendor is rate-limiting us", force=True)
    assert stopped.also_stopped == (str(neighbour.entity_id),)
    assert worker.wait(timeout=10) == -9
    target.refresh_from_db()
    neighbour.refresh_from_db()
    assert target.status == neighbour.status == RunStatus.ABANDONED
    assert "stop-operator" in neighbour.failure and str(target.entity_id) in neighbour.failure


@pytest.mark.spec("req-tap-cares-cancel-stop-4", "req-tap-cares-cancel-stop-5")
def test_a_lone_run_is_closed_naming_who_and_why_and_its_worker_is_killed(worker: Any, operator: Any) -> None:
    job = _running_job(_process(worker.pid))
    with acting_as(operator):
        stopped = stop_run(str(job.entity_id), reason="started by mistake")
    assert stopped.pid == worker.pid and stopped.also_stopped == ()
    assert worker.wait(timeout=10) == -9
    job.refresh_from_db()
    assert job.status == RunStatus.ABANDONED
    assert job.closed_by == ClosedBy.MOP_UP
    assert job.failure_kind == FAILURE_STOPPED
    assert "stopped by stop-operator: started by mistake" in job.failure


@pytest.mark.spec("req-tap-cares-cancel-stop-1")
def test_a_reason_is_required(worker: Any, operator: Any) -> None:
    job = _running_job(_process(worker.pid))
    with acting_as(operator), pytest.raises(StopRefused, match="reason"):
        stop_run(str(job.entity_id), reason="  ")
    assert _still_running(worker)


@pytest.mark.spec("req-tap-cares-cancel-stop-6")
def test_an_operator_without_the_capability_is_refused(worker: Any, django_user_model: Any) -> None:
    viewer = django_user_model.objects.create_user(username="stop-viewer", password="x")
    viewer.groups.add(Group.objects.get(name="tap_viewer"))
    job = _running_job(_process(worker.pid))
    with acting_as(viewer), pytest.raises(CapabilityDenied):
        stop_run(str(job.entity_id), reason="test")
    assert _still_running(worker)


@pytest.mark.spec("req-tap-cares-cancel-stop-1")
def test_the_command_stops_a_run_and_reports_the_process(worker: Any, operator: Any) -> None:
    job = _running_job(_process(worker.pid))
    out = StringIO()
    call_command("stop_run", str(job.entity_id), "--reason", "test", "--as", "stop-operator", stdout=out)
    assert f"killed worker process {worker.pid}" in out.getvalue()
    assert worker.wait(timeout=10) == -9


@pytest.mark.spec("req-tap-cares-cancel-stop-3")
def test_the_command_refusal_names_the_sharing_runs(worker: Any, operator: Any) -> None:
    process = _process(worker.pid)
    target, neighbour = _running_job(process), _running_job(process)
    with pytest.raises(CommandError, match=str(neighbour.entity_id)):
        call_command("stop_run", str(target.entity_id), "--reason", "test", "--as", "stop-operator")
    assert _still_running(worker)
