"""A run carries the provenance of the request that started it into its worker (owner ruling 2026-12-06, Q13c).

`tap_cares.run_provenance`: the job records what the request had open; the task re-opens it, so a batch
the run creates later is stamped as the request's own are. Shown on actions, whose context submits
batches of its own; collector and emitter tasks carry the same decorator.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from tap_cares.action_run import run_action_job
from tap_cares.models import ActionJob
from tap_cares.tests import action_kit as kit
from tap_grid import batch_provenance as bp
from tap_grid.caller_context import _reserved_batch_metadata_keys
from tap_grid.models import Batch

KEY = "test_owner.request"
VALUE = {"kind": "oauth_bearer", "client_id": "client-1", "request_id": "req-1"}


@pytest.fixture(autouse=True)
def reserved() -> Iterator[None]:
    _reserved_batch_metadata_keys[KEY] = "test_owner"
    try:
        yield
    finally:
        _reserved_batch_metadata_keys.pop(KEY, None)


def _submitting(submitted: list[str]) -> Any:
    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        result = ctx.submit_grift(kit.doc(kit.note_node("from the run")))
        submitted.extend(str(b.batch_entity_id) for b in result.imported_batches)

    return body


def _metadata(batch_id: Any) -> dict[str, Any]:
    return dict(Batch.objects.get(entity_id=batch_id).metadata or {})


@pytest.mark.spec("req-grid-service-batch-request-provenance-4")
@pytest.mark.django_db(transaction=True)
def test_a_run_started_under_provenance_records_it_and_its_worker_stamps_its_batches(
    world: kit.ActionWorld, action_types: tuple[Any, Any, Any], held_enqueue: list[tuple[str, ...]]
) -> None:
    submitted: list[str] = []
    kit.BODIES["conf"] = _submitting(submitted)
    with bp.batch_provenance("test_owner", KEY, VALUE):
        job = world.run(world.configure("conf"))
    assert job.request_provenance == {KEY: VALUE}
    assert _metadata(job.entity.last_changed_batch_id)[KEY] == VALUE, "the lifecycle batch is the request's"
    # As a worker runs it: later, in another context, with nothing open.
    assert bp.current() == {}
    run_action_job.func(*held_enqueue[0])
    job = ActionJob.objects.get(entity_id=job.entity_id)
    assert (job.status, job.conclusion) == ("complete", "complete"), job.failure
    assert len(submitted) == 1
    assert _metadata(submitted[0])[KEY] == VALUE, "a batch the worker creates carries the request's provenance"
    assert bp.current() == {}, "the worker closes what it re-opened"


@pytest.mark.django_db(transaction=True)
def test_a_run_started_inside_its_request_runs_under_the_same_provenance(
    world: kit.ActionWorld, action_types: tuple[Any, Any, Any]
) -> None:
    """A synchronous backend runs the task inside the request: re-opening the same value is a no-op."""
    submitted: list[str] = []
    kit.BODIES["conf"] = _submitting(submitted)
    with bp.batch_provenance("test_owner", KEY, VALUE):
        job = world.run(world.configure("conf"))
    assert (job.status, job.conclusion) == ("complete", "complete"), job.failure
    assert _metadata(submitted[0])[KEY] == VALUE


@pytest.mark.spec("req-grid-service-batch-request-provenance-4")
@pytest.mark.django_db(transaction=True)
def test_a_run_no_request_started_records_nothing_and_stamps_nothing(
    world: kit.ActionWorld, action_types: tuple[Any, Any, Any]
) -> None:
    submitted: list[str] = []
    kit.BODIES["conf"] = _submitting(submitted)
    job = world.run(world.configure("conf"))
    assert (job.status, job.conclusion) == ("complete", "complete"), job.failure
    assert job.request_provenance == {}
    assert KEY not in _metadata(submitted[0])


def test_every_run_task_carries_the_request_provenance() -> None:
    """The three worker entry points re-open what their job recorded."""
    from tap_cares.emission import run_emitter
    from tap_cares.tasks import run_collector

    for task in (run_collector, run_emitter, run_action_job):
        assert getattr(task.func, "__wrapped__", None) is not None, task


@pytest.mark.spec("req-grid-service-batch-request-provenance-4")
@pytest.mark.django_db
def test_a_write_under_the_call_ceiling_carries_the_open_provenance() -> None:
    """A new thread inherits no ContextVar; the ceiling helper runs its callable in a copy of the caller's."""
    from tap_cares.collectors.timeout import run_with_ceiling

    seen = []
    with bp.reopened({KEY: VALUE}):
        run_with_ceiling(lambda: seen.append(bp.current()), 30)
    assert seen == [{KEY: VALUE}]


@pytest.mark.django_db
def test_a_missing_job_reopens_nothing_and_says_so(caplog: pytest.LogCaptureFixture) -> None:
    import uuid

    from tap_cares.run_provenance import recorded_provenance

    assert recorded_provenance(ActionJob, str(uuid.uuid4())) == {}
    assert "[c7e2]" in caplog.text


def test_the_abort_clean_up_reopens_the_run_it_undoes() -> None:
    """The clean-up task re-opens the provenance of the run it undoes (a source check: its batches come from hooks)."""
    import inspect

    from tap_cares import run_lifecycle

    source = inspect.getsource(run_lifecycle.run_abort_cleanup.func)
    assert "reopened(recorded_provenance(" in source


@pytest.mark.django_db
def test_a_read_under_the_call_ceiling_runs_as_the_callers_actor() -> None:
    """The helper's thread inherits the caller's actor: a grid read there is checked as the collector actor, and passes.

    Before the thread copied the caller's context, the read ran with no caller context at all, so it passed under
    the read guard's infrastructure exemption without any check. A collector bound to an actor without grid.read
    now fails here, loudly, in CI.
    """
    from tap_auth.actors import COLLECTOR, acting_as, get_builtin_actor
    from tap_cares.collectors.timeout import run_with_ceiling
    from tap_grid.caller_context import get_caller_context

    actor = get_builtin_actor(COLLECTOR)
    with acting_as(actor):
        seen = run_with_ceiling(lambda: (get_caller_context(), ActionJob.objects.count()), 30)
    context, count = seen
    assert context is not None and context.user == actor
    assert count >= 0


@pytest.mark.django_db
@pytest.mark.spec("req-grid-service-batch-request-provenance-4")
def test_an_admitted_collection_run_records_the_request_provenance(
    isolate_collector_registry: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run `open_run` opens records it, not only a run refused at its limit (PR #1815 review)."""
    from tap_cares.models import CollectionJob
    from tap_cares.services import run_collection
    from tap_cares.tests.fakes import HappyCollector
    from tap_cares.tests.test_collection_lifecycle_batch import _register_and_fetch

    class _Queue:
        @staticmethod
        def using(**kw: Any) -> Any:
            return _Queue

        @staticmethod
        def enqueue(*args: Any, **kw: Any) -> Any:
            return type("Queued", (), {"id": ""})()

    monkeypatch.setattr("tap_cares.services.run_collector", _Queue)
    collector = _register_and_fetch("provenance", HappyCollector)
    with bp.batch_provenance("test_owner", KEY, VALUE):
        job = run_collection(collector)
    stored = CollectionJob.objects.get(entity_id=job.entity_id)
    assert stored.status == "running" and stored.request_provenance == {KEY: VALUE}


@pytest.mark.django_db
@pytest.mark.spec("req-grid-service-batch-request-provenance-4")
def test_an_admitted_emission_run_records_the_request_provenance() -> None:
    from tap_cares.models import EmissionJob
    from tap_cares.tests import emitter_kit

    with emitter_kit.emitter_world() as world:
        config = world.configure("serial")
        with bp.batch_provenance("test_owner", KEY, VALUE):
            job = world.run(config, dry_run=True)
    stored = EmissionJob.objects.get(entity_id=job.entity_id)
    assert stored.failure_kind != "overlap_refused" and stored.request_provenance == {KEY: VALUE}


@pytest.mark.django_db
def test_the_call_ceiling_thread_carries_the_callers_token_ceiling_and_nothing_else() -> None:
    """The thread gets the caller's CallerContext (ceiling included) and provenance, never its other context."""
    import contextvars

    from tap_auth.actors import COLLECTOR, get_builtin_actor
    from tap_cares.collectors.timeout import run_with_ceiling
    from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context

    other: contextvars.ContextVar[str] = contextvars.ContextVar("unrelated_state", default="absent")
    ceiling = frozenset({"grid.read"})
    prior = get_caller_context()
    set_caller_context(CallerContext(user=get_builtin_actor(COLLECTOR), scope_ceiling=ceiling))
    marker = other.set("present")
    try:
        seen = run_with_ceiling(lambda: (get_caller_context(), other.get()), 30)
    finally:
        other.reset(marker)
        set_caller_context(prior)
    context, unrelated = seen
    assert context is not None and context.scope_ceiling == ceiling
    assert unrelated == "absent"
