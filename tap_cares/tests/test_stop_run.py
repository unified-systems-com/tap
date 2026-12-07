"""Force-stop a run by killing the worker that holds it (req-tap-cares-cancel-stop, Issue# 1833 - tap).

Builds steady-queue's own rows (`Job`, `Process`, `ClaimedExecution`) as `test_reaper` does, and
points the `Process` at a real throwaway child process so the kill is observed, not assumed.
"""

from __future__ import annotations

import os
import signal
import socket
import time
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


class _Child:
    """A real forked process standing in for a steady-queue worker fork; it only sleeps."""

    def __init__(self) -> None:
        pid = os.fork()
        if pid == 0:  # the child: sleep until signalled, never return into the test runner
            try:
                time.sleep(120)
            finally:
                os._exit(0)
        self.pid = pid
        self.status: int | None = None

    def poll(self) -> int | None:
        if self.status is None:
            done, status = os.waitpid(self.pid, os.WNOHANG)
            if done:
                self.status = status
        return self.status

    def wait(self, timeout: float) -> int:
        deadline = time.monotonic() + timeout
        while self.poll() is None:
            if time.monotonic() > deadline:
                raise TimeoutError(f"child {self.pid} still running")
            time.sleep(0.05)
        assert self.status is not None
        return -os.WTERMSIG(self.status) if os.WIFSIGNALED(self.status) else os.WEXITSTATUS(self.status)

    def kill(self) -> None:
        if self.poll() is None:
            os.kill(self.pid, signal.SIGKILL)
            self.wait(timeout=10)


@pytest.fixture
def worker() -> Iterator[_Child]:
    child = _Child()
    try:
        yield child
    finally:
        child.kill()


@pytest.fixture(autouse=True)
def looks_like_steady_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    """The stand-in child runs the test interpreter, not steady_queue; the command-line read says it does."""
    from tap_cares.services import stop as stop_module

    monkeypatch.setattr(stop_module, "_command_line", lambda pid: "python manage.py steady_queue")


@pytest.fixture
def operator(django_user_model: Any) -> Any:
    user = django_user_model.objects.create_user(username="stop-operator", password="x")
    user.groups.add(Group.objects.get(name="tap_admin"))
    return user


def _process(pid: int, hostname: str | None = None, supervisor_pid: int | None = None) -> Any:
    """A steady-queue worker row whose recorded supervisor is the forking test process."""
    from steady_queue.models import Process

    supervisor = Process.objects.create(
        kind="Supervisor",
        last_heartbeat_at=timezone.now(),
        pid=supervisor_pid if supervisor_pid is not None else os.getpid(),
        hostname=socket.gethostname(),
        name=f"supervisor-{pid}-{time.monotonic_ns()}",
    )
    return Process.objects.create(
        kind="Worker",
        last_heartbeat_at=timezone.now(),
        pid=pid,
        hostname=hostname if hostname is not None else socket.gethostname(),
        name=f"worker-{pid}-{time.monotonic_ns()}",
        supervisor=supervisor,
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


def _still_running(child: _Child) -> bool:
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


@pytest.mark.spec("req-tap-cares-cancel-stop-2")
def test_a_process_with_no_recorded_host_is_refused(worker: Any, operator: Any) -> None:
    job = _running_job(_process(worker.pid, hostname=""))
    with acting_as(operator), pytest.raises(StopRefused, match="no recorded host"):
        stop_run(str(job.entity_id), reason="test")
    assert _still_running(worker)


@pytest.mark.spec("req-tap-cares-cancel-stop-7")
@pytest.mark.parametrize("pid", [0, 1])
def test_a_process_id_of_zero_or_one_is_refused(pid: int, operator: Any) -> None:
    job = _running_job(_process(pid))
    with acting_as(operator), pytest.raises(StopRefused, match="not one this command signals"):
        stop_run(str(job.entity_id), reason="test")
    job.refresh_from_db()
    assert job.status == RunStatus.RUNNING


@pytest.mark.spec("req-tap-cares-cancel-stop-7")
def test_a_process_that_is_not_the_recorded_supervisors_child_is_refused(worker: Any, operator: Any) -> None:
    """The number may have been reused: the process found is not the worker steady-queue recorded."""
    job = _running_job(_process(worker.pid, supervisor_pid=os.getpid() + 100000))
    with acting_as(operator), pytest.raises(StopRefused, match="not a child of steady-queue supervisor"):
        stop_run(str(job.entity_id), reason="test")
    assert _still_running(worker)
    job.refresh_from_db()
    assert job.status == RunStatus.RUNNING


@pytest.mark.spec("req-tap-cares-cancel-stop-4")
def test_a_signal_that_finds_the_process_gone_writes_nothing(
    worker: Any, operator: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = _running_job(_process(worker.pid))

    def gone(handle: int, sig: int) -> None:
        raise ProcessLookupError

    monkeypatch.setattr(signal, "pidfd_send_signal", gone)
    with acting_as(operator), pytest.raises(StopRefused, match="exited before the signal"):
        stop_run(str(job.entity_id), reason="test")
    job.refresh_from_db()
    assert job.status == RunStatus.RUNNING


@pytest.mark.spec("req-tap-cares-cancel-stop-3")
def test_a_run_the_worker_claims_while_the_stop_is_checked_is_named_and_refused(
    worker: Any, operator: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from steady_queue.models import ClaimedExecution, Job

    from tap_cares.services import stop as stop_module

    process = _process(worker.pid)
    target = _running_job(process)
    late = _running_job(None)  # running, its task not yet claimed by anyone
    real_open = stop_module._open_worker

    def open_then_claim(proc: Any) -> int:
        handle = real_open(proc)
        # The worker takes the late run's task after the first read and before the signal.
        ClaimedExecution.objects.create(job=Job.objects.get(pk=int(late.task_result_id)), process=process)
        return handle

    monkeypatch.setattr(stop_module, "_open_worker", open_then_claim)
    with acting_as(operator), pytest.raises(StopRefused, match="while the stop was checked"):
        stop_run(str(target.entity_id), reason="test")
    assert _still_running(worker)
    for job in (target, late):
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
    assert f"stopped {job.entity_id}: killed worker process {worker.pid}" in out.getvalue()
    assert worker.wait(timeout=10) == -9


@pytest.mark.spec("req-tap-cares-cancel-stop-3")
def test_the_command_refusal_names_the_sharing_runs(worker: Any, operator: Any) -> None:
    process = _process(worker.pid)
    target, neighbour = _running_job(process), _running_job(process)
    with pytest.raises(CommandError, match=str(neighbour.entity_id)):
        call_command("stop_run", str(target.entity_id), "--reason", "test", "--as", "stop-operator")
    assert _still_running(worker)


@pytest.mark.spec("req-tap-cares-cancel-stop-7")
def test_a_process_that_is_not_steady_queue_is_refused(
    worker: Any, operator: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tap_cares.services import stop as stop_module

    monkeypatch.setattr(stop_module, "_command_line", lambda pid: "python -c something-else")
    job = _running_job(_process(worker.pid))
    with acting_as(operator), pytest.raises(StopRefused, match="not a steady-queue worker"):
        stop_run(str(job.entity_id), reason="test")
    assert _still_running(worker)


@pytest.mark.spec("req-tap-cares-cancel-stop-2", "req-tap-cares-cancel-stop-7")
def test_a_run_whose_claim_ends_before_the_last_check_is_refused(
    worker: Any, operator: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run finished, or the number now belongs to a replacement worker: either way its claim is gone."""
    from steady_queue.models import ClaimedExecution

    from tap_cares.services import stop as stop_module

    job = _running_job(_process(worker.pid))
    real_open = stop_module._open_worker

    def open_then_release(proc: Any) -> int:
        handle = real_open(proc)
        ClaimedExecution.objects.filter(job_id=int(job.task_result_id)).delete()
        return handle

    monkeypatch.setattr(stop_module, "_open_worker", open_then_release)
    with acting_as(operator), pytest.raises(StopRefused, match="no longer held by worker process"):
        stop_run(str(job.entity_id), reason="test")
    assert _still_running(worker)


@pytest.mark.spec("req-tap-cares-cancel-stop-3")
def test_any_other_queue_task_on_the_worker_is_named_and_refused_without_force(worker: Any, operator: Any) -> None:
    from steady_queue.models import ClaimedExecution, Job

    process = _process(worker.pid)
    job = _running_job(process)
    other = Job.objects.create(
        queue_name="default",
        class_name="tap_cares.run_lifecycle.run_abort_cleanup",
        arguments={"args": [], "kwargs": {}},
    )
    ClaimedExecution.objects.create(job=other, process=process)
    with acting_as(operator), pytest.raises(StopRefused, match="run_abort_cleanup"):
        stop_run(str(job.entity_id), reason="test")
    assert _still_running(worker)


@pytest.mark.spec("req-tap-cares-cancel-stop-5")
def test_only_runs_this_stop_closed_are_reported_as_stopped(
    worker: Any, operator: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run that closed itself before the conditional close is not reported as stopped by this call."""
    from tap_cares import run_lifecycle

    process = _process(worker.pid)
    target, neighbour = _running_job(process), _running_job(process)
    real_abandon = run_lifecycle.abandon

    def neighbour_closed_itself(model: Any, run_id: Any, failure_kind: str, why: str) -> bool:
        if str(run_id) == str(neighbour.entity_id):
            return False  # its own close won the row lock first
        return real_abandon(model, run_id, failure_kind, why)

    monkeypatch.setattr(run_lifecycle, "abandon", neighbour_closed_itself)
    with acting_as(operator):
        stopped = stop_run(str(target.entity_id), reason="test", force=True)
    assert stopped.run_closed is True
    assert stopped.also_stopped == ()
    assert worker.wait(timeout=10) == -9
