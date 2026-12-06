"""The `open_run` helper (req-tap-cares-run-helper, spec-tap-cares-run.md).

A plugin-style run type and a run-minted node type are declared here, for these tests only: no
installed plugin ships either yet. Their tables are created committed and dropped on the way out
(the pattern ``run_inspect_kit.minted_types`` uses), because the abandon race needs two real
connections and so a transactional test.

The owner job is a real `CollectionJob`, opened through the same helper with `owner_job_id=SELF`,
the way `run_collection` opens one.
"""

from __future__ import annotations

import inspect
import operator
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, ClassVar

import pytest
from django.db import close_old_connections, connection, models

from tap.pytest_harness import isolated_registry
from tap_auth.actors import COLLECTOR, acting_as, get_builtin_actor
from tap_cares import run_lifecycle
from tap_cares.collectors import CollectorBase
from tap_cares.models import CollectionJob, Collector
from tap_cares.registry import reconcile_collector_nodes, register_collector
from tap_cares.runs import (
    RUN_FIELD_CRUD_SCHEMA,
    SELF,
    ForeignRunIdRefused,
    RunMixin,
    RunNotRunning,
    RunOpenRefused,
    RunOverlapRefused,
    attach_run,
    open_run,
)
from tap_cares.tests.fakes import NotConfigurable
from tap_cares.tests.run_inspect_kit import forget_models
from tap_grid.models import BaseModel, Batch
from tap_grid.natural_key import KEYLESS, Keyless
from tap_grid.registry import _entity_model_registry

pytestmark = pytest.mark.django_db(transaction=True)

FINDING_TYPE = "tap_grid__open_run_finding"
PROBE_TYPE = "tap_grid__open_run_probe"
SCOPE = "tap_cares.tests.openrun"


@pytest.fixture
def types(transactional_db: Any) -> Iterator[tuple[type[Any], type[Any]]]:
    """(the run-minted node type, the plugin-style run type), their tables created committed."""
    saved = _entity_model_registry.all()
    created: list[type[Any]] = []
    try:

        class OpenRunFinding(BaseModel):
            ENTITY_TYPE: ClassVar[str] = FINDING_TYPE
            ENTITY_NAME: ClassVar[str] = "Open Run Finding"
            NATURAL_KEY: ClassVar[tuple[str, ...]] = ("run_id", "name")
            TRACK_HISTORY: ClassVar[bool] = False
            FIELD_CRUD_SCHEMA: ClassVar[dict[str, Any]] = {
                "name": {"type": "string", "minLength": 1},
                "run_id": {"type": "string", "format": "uuid"},
            }
            CREATE_REQUIRED: ClassVar[list[str]] = ["name", "run_id"]

            name = models.CharField(max_length=255, blank=True, default="")
            run_id = models.UUIDField(db_index=True)

            class Meta(BaseModel.Meta):
                app_label = "tap_grid"
                db_table = FINDING_TYPE

            def get_name(self) -> str:
                return self.name

        class OpenRunProbe(BaseModel, RunMixin):
            ENTITY_TYPE: ClassVar[str] = PROBE_TYPE
            ENTITY_NAME: ClassVar[str] = "Open Run Probe"
            NATURAL_KEY: ClassVar[Keyless] = KEYLESS
            NATURAL_KEY_REASON: ClassVar[str] = "a run: an act of this grid"
            TRACK_HISTORY: ClassVar[bool] = False
            RUN_COUNTS: ClassVar[tuple[str, ...]] = ("findings",)
            FIELD_CRUD_SCHEMA: ClassVar[dict[str, Any]] = {
                **RUN_FIELD_CRUD_SCHEMA,
                "name": {"type": "string", "minLength": 1},
                "findings": {"type": "integer", "minimum": 0},
            }

            name = models.CharField(max_length=255, blank=True, default="")
            findings = models.PositiveIntegerField(default=0)

            class Meta(BaseModel.Meta):
                app_label = "tap_grid"
                db_table = PROBE_TYPE

            def get_name(self) -> str:
                return self.name

        with connection.schema_editor() as editor:
            for model in (OpenRunFinding, OpenRunProbe):
                editor.create_model(model)
                created.append(model)
        yield OpenRunFinding, OpenRunProbe
    finally:
        if created:
            with connection.schema_editor() as editor:
                for model in created:
                    editor.delete_model(model)
        run_lifecycle._REGISTERED.difference_update(created)
        forget_models("OpenRunFinding", "OpenRunProbe")
        _entity_model_registry._reset_for_testing(saved)


def _owner() -> uuid.UUID:
    """A live owner job, opened as `run_collection` opens one: its own owner, in one write."""
    with acting_as(get_builtin_actor(COLLECTOR), batch_name="owner", batch_description="test owner job"):
        return open_run(CollectionJob, owner_job_id=SELF, name="owner", description="test owner job").run_id


def _finding(name: str, run_id: str | None = None) -> dict[str, Any]:
    node: dict[str, Any] = {"name": name}
    if run_id is not None:
        node["run_id"] = run_id
    return {
        "entity": {"entity_id": str(uuid.uuid4()), "entity_type": FINDING_TYPE, "name": name, "dimensions": {}},
        "node": node,
    }


def _doc(*nodes: dict[str, Any]) -> dict[str, Any]:
    from tap_grid.tests.test_grift import _batch_container, _batch_entity_id, _minimal_doc

    return _minimal_doc([_batch_container(_batch_entity_id(), nodes=list(nodes))])


def _collector_actor() -> Any:
    return acting_as(get_builtin_actor(COLLECTOR), batch_name="open_run test", batch_description="test run bookkeeping")


# ---------------------------------------------------------------------------
# -helper-1: open, stamp, count, close
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-run-helper-1")
def test_two_batches_close_complete_counted_and_stamped(types: Any) -> None:
    finding, probe = types
    owner = _owner()
    with _collector_actor():
        with open_run(probe, owner_job_id=owner, name="probe") as run:
            run.report.declare_no_scopes()
            first = run.submit_grift(_doc(_finding("a"), _finding("b")))
            second = run.submit_grift(_doc(_finding("c")))
            assert first.success and second.success, (first.errors, second.errors)
    row = probe.objects.get(entity_id=run.run_id)
    assert (row.status, row.conclusion, row.closed_by, row.owner_job_id) == ("complete", "complete", "run", owner)
    assert row.results_written == 3 == finding.objects.count()
    assert set(finding.objects.values_list("run_id", flat=True)) == {run.run_id}
    assert row.started_at is not None and row.finished_at is not None
    assert row.entity_id.version == 7  # minted UUIDv7 at open (req-tap-cares-run-lifecycle-1)
    # A sealed report, under the same schema as every run's (req-tap-cares-run-report-8).
    assert row.report["scopes_declared"] == "none"


@pytest.mark.spec("req-tap-cares-run-helper-1")
def test_a_resubmitted_node_is_not_counted_twice(types: Any) -> None:
    """`results_written` counts nodes created; the same node submitted again is an upsert."""
    finding, probe = types
    owner = _owner()
    node = _finding("same")
    with _collector_actor(), open_run(probe, owner_job_id=owner, name="probe") as run:
        run.report.declare_no_scopes()
        run.submit_grift(_doc(node))
        run.submit_grift(_doc(node))
    assert probe.objects.get(entity_id=run.run_id).results_written == 1 == finding.objects.count()


# ---------------------------------------------------------------------------
# -helper-2: exception classified, redacted and re-raised
# ---------------------------------------------------------------------------


class _InvalidOutput(Exception):
    failure_kind = "invalid_output"


class _Interrupt(BaseException):
    """A shutdown or interrupt: not an `Exception`."""


@pytest.mark.spec("req-tap-cares-run-helper-2")
def test_an_exception_closes_failed_with_its_kind_and_propagates_unchanged(types: Any) -> None:
    from tap.secret_masker import mask_value

    _, probe = types
    owner = _owner()
    token = "open-run-secret-" + uuid.uuid4().hex
    mask_value(token)
    raised = _InvalidOutput(f"the vendor echoed {token}")
    with pytest.raises(_InvalidOutput) as caught, _collector_actor():
        with open_run(probe, owner_job_id=owner, name="probe") as run:
            run.report.declare_no_scopes()
            raise raised
    assert caught.value is raised  # never swallowed, never replaced
    row = probe.objects.get(entity_id=run.run_id)
    assert (row.status, row.failure_kind, row.conclusion, row.conclusion_reason) == (
        "failed",
        "invalid_output",
        "failed",
        "invalid_output",
    )
    assert "the vendor echoed" in row.failure and token not in row.failure


@pytest.mark.spec("req-tap-cares-run-helper-2")
def test_an_exception_without_a_kind_is_error(types: Any) -> None:
    _, probe = types
    owner = _owner()
    with pytest.raises(RuntimeError, match="boom"), _collector_actor():
        with open_run(probe, owner_job_id=owner, name="probe") as run:
            raise RuntimeError("boom")
    row = probe.objects.get(entity_id=run.run_id)
    assert (row.status, row.failure_kind, row.conclusion_reason) == ("failed", "error", "error")
    # It raised before declaring scopes: `error`, not `scopes_undeclared` (req-tap-cares-run-report-11).
    assert row.report["scopes_declared"] == "undeclared"


@pytest.mark.spec("req-tap-cares-run-helper-2")
def test_a_base_exception_closes_failed_cancelled_and_propagates(types: Any) -> None:
    _, probe = types
    owner = _owner()
    with pytest.raises(_Interrupt), _collector_actor():
        with open_run(probe, owner_job_id=owner, name="probe") as run:
            raise _Interrupt()
    row = probe.objects.get(entity_id=run.run_id)
    assert (row.status, row.failure_kind) == ("failed", "cancelled")


@pytest.mark.spec("req-tap-cares-run-helper-2")
def test_fail_sets_the_ending(types: Any) -> None:
    _, probe = types
    owner = _owner()
    with _collector_actor(), open_run(probe, owner_job_id=owner, name="probe") as run:
        run.report.declare_no_scopes()
        run.fail("invalid_output", "the export was empty")
    row = probe.objects.get(entity_id=run.run_id)
    assert (row.status, row.failure_kind, row.failure) == ("failed", "invalid_output", "the export was empty")


def test_add_takes_only_a_declared_count(types: Any) -> None:
    _, probe = types
    owner = _owner()
    with _collector_actor(), open_run(probe, owner_job_id=owner, name="probe") as run:
        run.report.declare_no_scopes()
        with pytest.raises(ValueError, match="RUN_COUNTS"):
            run.add("pages", 2)
        with pytest.raises(ValueError, match="non-negative"):
            run.add("findings", -1)
    assert probe.objects.get(entity_id=run.run_id).findings == 0


@pytest.mark.spec("req-tap-cares-run-helper-6")
def test_add_writes_only_the_count_and_no_run_type_but_an_action_job_lists_a_column(types: Any) -> None:
    """`add` takes no field; core's listed write names nothing for a plugin's run type."""
    _, probe = types
    owner = _owner()
    with _collector_actor(), open_run(probe, owner_job_id=owner, name="probe") as run:
        run.report.declare_no_scopes()
        # `add` has no `fields` parameter, which is the point. Shown twice: by its signature, and by a
        # call made by name (a plugin's call would fail the same way), so no static checker reads this
        # test as a call with a bad keyword.
        assert list(inspect.signature(type(run).add).parameters) == ["self", "name", "n"]
        with_a_field = operator.methodcaller("add", "findings", 1, fields=lambda row: {"name": "renamed"})
        with pytest.raises(TypeError):
            with_a_field(run)
        for column in ("name", "status", "closed_by", "cleanup_status", "report", "findings", "effects"):

            def forged(row: Any, name: str = column) -> dict[str, Any]:
                return {name: "forged"}

            with pytest.raises(ValueError, match="may not be written beside") as refused:
                run._add_listed("findings", 1, forged)
            assert column in str(refused.value)
        assert _read_elsewhere(probe, run.run_id) == ("running", 0)
        run.add("findings", 2)
    row = probe.objects.get(entity_id=run.run_id)
    assert (row.status, row.findings, row.name, row.closed_by) == ("complete", 2, "probe", "run")


def _read_elsewhere(probe: Any, run_id: uuid.UUID) -> Any:
    """The run row as another connection sees it: only what has committed."""
    seen: dict[str, Any] = {}

    def read() -> None:
        close_old_connections()
        try:
            row = probe.objects.get(entity_id=run_id)
            seen["row"] = (row.status, row.findings)
        finally:
            connection.close()

    thread = threading.Thread(target=read)
    thread.start()
    thread.join(timeout=10)
    return seen["row"]


@pytest.mark.spec("req-tap-cares-run-helper-1")
def test_an_add_is_committed_before_the_close_and_not_doubled(types: Any) -> None:
    _, probe = types
    owner = _owner()
    with _collector_actor(), open_run(probe, owner_job_id=owner, name="probe") as run:
        run.report.declare_no_scopes()
        run.add("findings", 2)
        run.add("findings")
        assert _read_elsewhere(probe, run.run_id) == ("running", 3)
    assert _read_elsewhere(probe, run.run_id) == ("complete", 3)  # the close adds nothing again


@pytest.mark.spec("req-tap-cares-run-helper-5")
def test_an_add_after_the_abandon_is_refused_and_changes_nothing(types: Any) -> None:
    _, probe = types
    owner = _owner()
    with _collector_actor():
        run = open_run(probe, owner_job_id=owner, name="probe")
        run.add("findings", 1)
    assert run_lifecycle.abandon(probe, run.run_id, "abandoned", "test: closed from outside")
    with _collector_actor(), pytest.raises(RunNotRunning):
        run.add("findings", 5)
    row = probe.objects.get(entity_id=run.run_id)
    assert (row.status, row.findings) == ("abandoned", 1)


# ---------------------------------------------------------------------------
# -helper-3: a foreign run_id refuses the whole document
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-run-helper-3")
def test_a_foreign_run_id_refuses_the_whole_batch(types: Any) -> None:
    finding, probe = types
    owner = _owner()
    document = _doc(_finding("mine"), _finding("theirs", run_id=str(uuid.uuid4())))
    batch_id = document["batches"][0]["batch_entity"]["entity_id"]
    with _collector_actor(), open_run(probe, owner_job_id=owner, name="probe") as run:
        run.report.declare_no_scopes()
        with pytest.raises(ForeignRunIdRefused):
            run.submit_grift(document)
    assert finding.objects.count() == 0
    assert not Batch.all_objects.filter(entity_id=batch_id).exists()
    assert probe.objects.get(entity_id=run.run_id).results_written == 0


@pytest.mark.spec("req-tap-cares-run-helper-3")
def test_its_own_run_id_is_accepted(types: Any) -> None:
    finding, probe = types
    owner = _owner()
    with _collector_actor(), open_run(probe, owner_job_id=owner, name="probe") as run:
        run.report.declare_no_scopes()
        run.submit_grift(_doc(_finding("named", run_id=str(run.run_id))))
    assert finding.objects.get().run_id == run.run_id


# ---------------------------------------------------------------------------
# -helper-4: registered for mop-up, and swept after a restart
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-run-helper-4")
def test_a_running_run_is_swept_by_the_tick_after_a_restart(types: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _, probe = types
    owner = _owner()
    with _collector_actor():
        run = open_run(probe, owner_job_id=owner, name="probe")  # left running: its process "died"
    assert probe in run_lifecycle._REGISTERED  # registered at open
    with _collector_actor():
        attach_run(CollectionJob, owner).close("complete", conclusion="complete", report={})
    # A fresh process: nothing opened since, so nothing is registered in it.
    monkeypatch.setattr(run_lifecycle, "_REGISTERED", set())
    assert probe in run_lifecycle.run_types()
    assert str(run.run_id) in run_lifecycle.mop_up()  # the tick's sweep, every type
    row = probe.objects.get(entity_id=run.run_id)
    assert (row.status, row.closed_by, row.failure_kind) == ("abandoned", "mop_up", "abandoned")


# ---------------------------------------------------------------------------
# Owner job and the self-owning bootstrap (req-tap-cares-run-node-2, -node-5)
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-run-node-5")
def test_an_owner_job_opens_itself_in_one_write(types: Any) -> None:
    owner = CollectionJob.objects.get(entity_id=_owner())
    assert owner.owner_job_id == owner.entity_id and owner.status == "running"


@pytest.mark.spec("req-tap-cares-run-node-5")
def test_only_a_self_owning_type_may_own_itself(types: Any) -> None:
    _, probe = types
    with pytest.raises(RunOpenRefused, match="may not own itself"):
        open_run(probe, owner_job_id=SELF, name="probe")
    with pytest.raises(RunOpenRefused, match="owner_job_id=SELF"):
        open_run(CollectionJob, owner_job_id=_owner(), name="not itself", description="")
    assert probe.objects.count() == 0


@pytest.mark.spec("req-tap-cares-run-node-2")
def test_an_owner_that_is_missing_or_terminal_is_refused_before_any_write(types: Any) -> None:
    _, probe = types
    with pytest.raises(RunOpenRefused, match="resolves to no owner job"):
        open_run(probe, owner_job_id=uuid.uuid4(), name="probe")
    owner = _owner()
    with _collector_actor():
        attach_run(CollectionJob, owner).close("complete", conclusion="complete", report={})
    with pytest.raises(RunOpenRefused, match="is complete"):
        open_run(probe, owner_job_id=owner, name="probe")
    assert probe.objects.count() == 0


def test_a_field_the_helper_writes_is_refused(types: Any) -> None:
    _, probe = types
    with pytest.raises(RunOpenRefused, match="status"):
        open_run(probe, owner_job_id=_owner(), name="probe", status="complete")


@contextmanager
def _declaring(run_type: Any, value: bool) -> Iterator[None]:
    """`run_type` with `ALLOW_OVERLAP` written in its own class body, removed again afterwards.

    Not `monkeypatch`: its undo writes the inherited value back onto the class, which would leave a
    declaration behind on a real model.
    """
    assert "ALLOW_OVERLAP" not in vars(run_type)
    run_type.ALLOW_OVERLAP = value
    try:
        yield
    finally:
        del run_type.ALLOW_OVERLAP


@pytest.mark.spec("req-tap-cares-run-overlap-3")
@pytest.mark.parametrize("value", [False, True])
def test_a_declaration_under_a_component_job_is_refused_before_any_write(types: Any, value: bool) -> None:
    _, probe = types
    owner = _owner()
    with _declaring(probe, value), _collector_actor():
        with pytest.raises(RunOpenRefused, match="Q53a") as refused:
            open_run(probe, owner_job_id=owner, name="probe")
    assert "CollectionJob" in str(refused.value)
    assert probe.objects.count() == 0
    assert probe not in run_lifecycle._REGISTERED  # refused before registration and the mop-up


@pytest.mark.spec("req-tap-cares-run-overlap-3")
def test_an_owner_job_type_that_declares_it_fails_the_check_and_its_open(types: Any) -> None:
    from tap_cares.checks import check_owner_jobs_declare_no_overlap
    from tap_cares.runs import declares_allow_overlap

    assert check_owner_jobs_declare_no_overlap(None) == []
    assert not declares_allow_overlap(CollectionJob)  # inheriting the default is no declaration
    before = CollectionJob.objects.count()
    with _declaring(CollectionJob, False):
        errors = check_owner_jobs_declare_no_overlap(None)
        assert [e.id for e in errors] == ["tap_cares.E002"] and "CollectionJob" in errors[0].msg
        with pytest.raises(RunOpenRefused, match="Q53a"), _collector_actor():
            open_run(CollectionJob, owner_job_id=SELF, name="declares", description="")
    assert CollectionJob.objects.count() == before
    assert check_owner_jobs_declare_no_overlap(None) == []


@pytest.mark.spec("req-tap-cares-run-overlap-1")
def test_a_type_that_inherits_the_default_opens_twice(types: Any) -> None:
    _, probe = types
    owner = _owner()
    with _collector_actor():
        open_run(probe, owner_job_id=owner, name="first")
        open_run(probe, owner_job_id=owner, name="second")
    assert probe.objects.filter(status="running").count() == 2


@pytest.mark.spec("req-tap-cares-run-overlap-2")
def test_the_lock_refuses_a_second_executing_run(types: Any) -> None:
    """The lock path for a type with `ALLOW_OVERLAP = False` whose owner is not a component's job.

    Every owner job today is a component's (`req-tap-cares-run-node-2`), so `open_run` can reach
    this path for no type yet; the path itself is exercised here, under a live owner row.
    """
    _, probe = types
    owner = _owner()
    with _declaring(probe, False), _collector_actor():
        first = run_lifecycle._open_refusing_overlap(probe, owner, {"name": "first"})
        with pytest.raises(RunOverlapRefused, match=str(first.run_id)):
            run_lifecycle._open_refusing_overlap(probe, owner, {"name": "second"})
        first.close("complete", conclusion="complete", report={})
        run_lifecycle._open_refusing_overlap(probe, owner, {"name": "third"})  # nothing executing now
    assert probe.objects.count() == 2


@pytest.mark.spec("req-tap-cares-run-overlap-2")
def test_of_two_concurrent_opens_exactly_one_succeeds(types: Any) -> None:
    """Two connections open at once; the first to claim the type's row lock holds it across its
    mop-up (stretched here, so a check without the lock would let both through), and the other
    waits, then finds a run executing and is refused."""
    _, probe = types
    owner = _owner()
    start = threading.Barrier(2)
    real_mop_up = run_lifecycle.mop_up

    def slow_mop_up(only: Any = None) -> list[str]:
        time.sleep(0.4)
        return real_mop_up(only)

    def opening() -> Any:
        start.wait(timeout=5)
        return run_lifecycle._open_refusing_overlap(probe, owner, {"name": "raced"})

    outcome: dict[str, Any] = {}
    with _declaring(probe, False), pytest.MonkeyPatch.context() as patch:
        patch.setattr(run_lifecycle, "mop_up", slow_mop_up)
        threads = [_in_thread(opening, outcome, "a"), _in_thread(opening, outcome, "b")]
        for thread in threads:
            thread.join(timeout=20)
            assert not thread.is_alive()
    refused = [k for k, v in outcome.items() if isinstance(v, RunOverlapRefused)]
    opened = [k for k, v in outcome.items() if isinstance(v, run_lifecycle.RunHandle)]
    assert len(refused) == 1 and len(opened) == 1, outcome
    assert probe.objects.count() == 1


# ---------------------------------------------------------------------------
# -helper-5: the mop-up's abandon races a result batch
# ---------------------------------------------------------------------------


class _Aborting(NotConfigurable, CollectorBase):
    """A collector whose runs have something to clean up after an abandon."""

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()

    def on_abort(self, run: Any) -> None:
        return None


@pytest.fixture
def aborting_owner(types: Any) -> Iterator[uuid.UUID]:
    """A live `CollectionJob` of a collector that overrides `on_abort`, linked as `run_collection` links it."""
    from tap_cares.registry import collector_registry
    from tap_grid.services import _create_edge_internal

    with isolated_registry(collector_registry):
        register_collector(key="aborting", cls=_Aborting, scope=SCOPE, name="aborting", description="open_run race")
        reconcile_collector_nodes()
        collector = Collector.objects.get(collector_registry=f"{SCOPE}:aborting")
        owner = _owner()
        with _collector_actor():
            _create_edge_internal(
                from_entity=collector.entity,
                to_entity=CollectionJob.objects.get(entity_id=owner).entity,
                edge_type="HAS_COLLECTION_JOB",
            )
        yield owner


def _in_thread(target: Any, outcome: dict[str, Any], key: str) -> threading.Thread:
    def body() -> None:
        close_old_connections()
        try:
            with _collector_actor():
                outcome[key] = target()
        except BaseException as exc:  # noqa: BLE001 - the test reads what happened
            outcome[key] = exc
        finally:
            connection.close()

    thread = threading.Thread(target=body)
    thread.start()
    return thread


def _race(probe: Any, owner: uuid.UUID, *, hold: str | None) -> tuple[Any, dict[str, Any], str]:
    """Submit one batch and abandon the run at once. `hold` makes one side hold the row lock first."""
    from tap_grid import grift

    with _collector_actor():
        run = open_run(probe, owner_job_id=owner, name="raced")
        run.report.declare_no_scopes()
    document = _doc(_finding("raced"))
    batch_id = document["batches"][0]["batch_entity"]["entity_id"]
    holding, waiting = threading.Event(), threading.Event()
    start = threading.Barrier(2)
    real_import, real_capability_of = grift.grift_import, run_lifecycle._capability_of

    def importing(*args: Any, **kwargs: Any) -> Any:  # runs while submit holds the row lock
        holding.set()
        if waiting.wait(timeout=5):
            time.sleep(0.4)  # the abandon is now blocked on the row lock
        return real_import(*args, **kwargs)

    def judging(row: Any) -> Any:  # runs while the abandon holds the row lock
        holding.set()
        if waiting.wait(timeout=5):
            time.sleep(0.4)  # the submit is now blocked on the row lock
        return real_capability_of(row)

    def submit() -> Any:
        start.wait(timeout=5)
        if hold == "abandon":
            assert holding.wait(timeout=5)
            waiting.set()
        return run.submit_grift(document)

    def abandon() -> Any:
        start.wait(timeout=5)
        if hold == "batch":
            assert holding.wait(timeout=5)
            waiting.set()
        return run_lifecycle.abandon(probe, run.run_id, "abandoned", "test: the race")

    outcome: dict[str, Any] = {}
    with pytest.MonkeyPatch.context() as patch:
        if hold == "batch":
            patch.setattr(grift, "grift_import", importing)
        elif hold == "abandon":
            patch.setattr(run_lifecycle, "_capability_of", judging)
        threads = [_in_thread(submit, outcome, "submit"), _in_thread(abandon, outcome, "abandon")]
        for thread in threads:
            thread.join(timeout=20)
            assert not thread.is_alive()
    return run, outcome, batch_id


def _which_order(finding: Any, probe: Any, run: Any, outcome: dict[str, Any], batch_id: str) -> str:
    """Exactly one of the two orders, or an assertion naming what was seen instead."""
    row = probe.objects.get(entity_id=run.run_id)
    assert outcome["abandon"] is True and row.status == "abandoned"  # the abandon always lands
    if isinstance(outcome["submit"], RunNotRunning):
        # The abandon committed first: the batch was refused whole and the run recorded no effect.
        assert finding.objects.count() == 0 and not Batch.all_objects.filter(entity_id=batch_id).exists()
        assert (row.results_written, row.cleanup_status) == (0, "")
        return "abandon first"
    # The batch committed first: its effect is on the row the abandon read, so clean-up is pending.
    assert getattr(outcome["submit"], "success", False), outcome["submit"]
    assert finding.objects.filter(run_id=run.run_id).count() == 1
    assert (row.results_written, row.cleanup_status) == (1, "pending")
    return "batch first"


@pytest.mark.spec("req-tap-cares-run-helper-5")
def test_a_batch_that_takes_the_lock_first_commits_and_the_abandon_sees_it(types: Any, aborting_owner: Any) -> None:
    finding, probe = types
    run, outcome, batch_id = _race(probe, aborting_owner, hold="batch")
    assert _which_order(finding, probe, run, outcome, batch_id) == "batch first"


@pytest.mark.spec("req-tap-cares-run-helper-5")
def test_an_abandon_that_takes_the_lock_first_refuses_the_batch_whole(types: Any, aborting_owner: Any) -> None:
    finding, probe = types
    run, outcome, batch_id = _race(probe, aborting_owner, hold="abandon")
    assert _which_order(finding, probe, run, outcome, batch_id) == "abandon first"


@pytest.mark.spec("req-tap-cares-run-helper-5")
def test_started_together_exactly_one_order_is_observed(types: Any, aborting_owner: Any) -> None:
    finding, probe = types
    run, outcome, batch_id = _race(probe, aborting_owner, hold=None)
    assert _which_order(finding, probe, run, outcome, batch_id) in ("batch first", "abandon first")


# ---------------------------------------------------------------------------
# PR #1671 review, round 1
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-run-helper-2")
def test_a_failed_close_on_the_way_out_logs_no_unmasked_chain(
    types: Any, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex 1: the close's error chains the run's exception; neither reaches the log unmasked."""
    from tap_cares.run_report import RunReport

    _, probe = types
    owner = _owner()
    secret = "report-local-" + uuid.uuid4().hex  # known only to this run's report, not the masker
    with _collector_actor():
        run = open_run(probe, owner_job_id=owner, name="probe")
    run.report = RunReport(redact_values=[{"token": secret}])

    def broken_close(*args: Any, **kwargs: Any) -> bool:
        raise RuntimeError(f"close broke near {secret}")

    monkeypatch.setattr(run, "close_sealed", broken_close)
    raised = RuntimeError(f"the vendor echoed {secret}")
    with caplog.at_level("ERROR"), pytest.raises(RuntimeError) as caught, run:
        raise raised
    assert caught.value is raised
    assert "[c698]" in caplog.text and secret not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


@pytest.mark.spec("req-tap-cares-run-node-2")
def test_an_owner_cannot_close_between_the_check_and_the_insert(types: Any) -> None:
    """Codex 2: the open holds the owner's row lock from its check through the child's insert."""
    from tap_grid import services

    _, probe = types
    owner = _owner()
    in_create, closing = threading.Event(), threading.Event()
    real_create = services._create_node_internal
    timeline: dict[str, float] = {}

    def paused_create(*args: Any, **kwargs: Any) -> Any:
        in_create.set()
        if closing.wait(timeout=5):
            time.sleep(0.4)  # the owner's close is now waiting on the row lock
        result = real_create(*args, **kwargs)
        timeline["created"] = time.monotonic()
        return result

    def open_child() -> Any:
        return open_run(probe, owner_job_id=owner, name="child")

    def close_owner() -> Any:
        assert in_create.wait(timeout=5)
        closing.set()
        wrote = attach_run(CollectionJob, owner).close("complete", conclusion="complete", report={})
        timeline["closed"] = time.monotonic()
        return wrote

    outcome: dict[str, Any] = {}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(services, "_create_node_internal", paused_create)
        threads = [_in_thread(open_child, outcome, "open"), _in_thread(close_owner, outcome, "close")]
        for thread in threads:
            thread.join(timeout=20)
            assert not thread.is_alive()
    assert isinstance(outcome["open"], run_lifecycle.RunHandle), outcome["open"]
    assert outcome["close"] is True and timeline["closed"] > timeline["created"]
    assert CollectionJob.objects.get(entity_id=owner).status == "complete"
    assert probe.objects.get(entity_id=outcome["open"].run_id).status == "running"  # the mop-up closes it next


@pytest.mark.spec("req-tap-cares-run-node-2")
def test_a_refused_open_sweeps_nothing(types: Any) -> None:
    """Codex 3: the owner is checked before the mop-up, so a refused open writes nothing."""
    _, probe = types
    dead_owner = _owner()
    with _collector_actor():
        stale = open_run(probe, owner_job_id=dead_owner, name="stale")
        attach_run(CollectionJob, dead_owner).close("complete", conclusion="complete", report={})
    for owner_job_id in (uuid.uuid4(), dead_owner):
        with _collector_actor(), pytest.raises(RunOpenRefused):
            open_run(probe, owner_job_id=owner_job_id, name="refused")
    assert probe.objects.get(entity_id=stale.run_id).status == "running"  # swept by nothing
    assert probe.objects.count() == 1


@pytest.mark.spec("req-tap-cares-run-helper-2")
def test_a_shutdown_masks_the_values_the_run_report_carries(types: Any) -> None:
    """Grok 6: the handle's exit masks with the report's own values; an emission's context puts
    its envelope data there, as the removed `except BaseException` arm masked with it."""
    import json
    from datetime import UTC, datetime

    from tap_cares.emission import EmissionContext

    _, probe = types
    owner = _owner()
    secret = "envelope-only-" + uuid.uuid4().hex  # never registered with the masker
    ctx = EmissionContext("job", dry_run=True, deadline_at=datetime.now(UTC), secret_data={"token": secret})
    assert ctx.report.redact_values == [{"token": secret}]
    with pytest.raises(_Interrupt), _collector_actor():
        with open_run(probe, owner_job_id=owner, name="probe") as run:
            run.report = ctx.report
            ctx.report.declare_no_scopes()
            raise _Interrupt(f"worker stopped while holding {secret}")
    row = probe.objects.get(entity_id=run.run_id)
    assert (row.status, row.failure_kind) == ("failed", "cancelled")
    assert secret not in row.failure and secret not in json.dumps(row.report)


def _created_in(entity_id: Any) -> tuple[Any, Any]:
    from tap_grid.models import BatchEvent

    event = BatchEvent.objects.filter(entity_id=entity_id, event_type__in=("create", "link")).get()
    return event.batch_id, event.actor


@pytest.fixture
def happy(isolate_collector_registry: Any) -> Collector:
    from tap_cares.tests.fakes import HappyCollector, seed_test_configurations

    register_collector(key="happy", cls=HappyCollector, scope=SCOPE, name="happy", description="open_run kickoff")
    reconcile_collector_nodes()
    seed_test_configurations()
    return Collector.objects.get(collector_registry=f"{SCOPE}:happy")  # type: ignore[no-any-return]


def test_a_collection_job_opens_on_its_edge_s_batch_and_actor(happy: Collector) -> None:
    """Grok 7: the open is written under the kickoff's actor and lifecycle batch, as its edge is."""
    from tap_cares.services import run_collection
    from tap_grid.models import Edge

    job = run_collection(happy)
    edge = Edge.objects.get(to_entity_id=job.entity_id, edge_type="HAS_COLLECTION_JOB")
    assert _created_in(job.entity_id) == _created_in(edge.entity_id)
    batch_id, _ = _created_in(job.entity_id)
    assert Batch.all_objects.get(pk=batch_id).source == "tap_cares.collector"


def test_an_emission_job_opens_on_its_edge_s_batch_and_actor(transactional_db: Any) -> None:
    from tap_cares.emission import LIFECYCLE_BATCH_SOURCE
    from tap_cares.tests.emitter_kit import emitter_world
    from tap_grid.models import Edge

    with emitter_world() as world:
        job = world.run(world.configure("scripted", [{"send": "upload", "answer": "delivered"}]))
    edge = Edge.objects.get(to_entity_id=job.entity_id, edge_type="HAS_EMISSION_JOB")
    assert _created_in(job.entity_id) == _created_in(edge.entity_id)
    batch_id, _ = _created_in(job.entity_id)
    assert Batch.all_objects.get(pk=batch_id).source == LIFECYCLE_BATCH_SOURCE


@pytest.mark.spec("req-tap-cares-run-mopup-2")
def test_a_stale_collection_job_is_swept_before_admission(happy: Collector) -> None:
    """Grok 8: a running job whose task is dead no longer blocks a run that forbids overlap."""
    from django.utils import timezone
    from steady_queue.models import Job

    from tap_cares.run_record import configurations_of
    from tap_cares.services import run_collection

    [config] = configurations_of(happy)
    task = Job.objects.create(
        queue_name="default", class_name="tap_cares.tasks.run_collector", arguments={}, finished_at=timezone.now()
    )
    now = timezone.now()
    stale = CollectionJob.objects.create(
        name="stale",
        description="its task finished and never closed it",
        status="running",
        run_configuration_id=config.entity_id,
        task_result_id=str(task.pk),
        started_at=now,
        task_started_at=now,
        enqueued_at=now,
    )
    CollectionJob.objects.filter(pk=stale.pk).update(owner_job_id=stale.entity_id)  # type: ignore[misc]
    job = run_collection(happy)
    assert (job.status, job.refusal_reason) == ("complete", "")
    stale.refresh_from_db()
    assert (stale.status, stale.closed_by) == ("abandoned", "mop_up")
