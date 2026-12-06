"""`ctx.files`: the file store's gateway bound to an action run.

Spec: tap_cares/specs/spec-tap-cares-action.md (req-tap-cares-action-context-4, -5, -6, -7, -8,
req-tap-cares-action-deadline-3), tap_grid/specs/spec-grid-service-batch.md
(req-grid-service-batch-caller-metadata).
"""

from __future__ import annotations

import io
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from django.db import transaction

from tap_cares import run_lifecycle
from tap_cares.action_run import ActionFailed, run_action_job
from tap_cares.exceptions import EffectInsideTransaction
from tap_cares.models import ActionJob
from tap_cares.runs import RunNotRunning
from tap_cares.tests import action_kit as kit
from tap_files.holding import hold_file, identifier_for
from tap_files.models import TapFile
from tap_files.store.local import LocalBackend
from tap_grid.caller_context import get_caller_context
from tap_grid.exceptions import ReservedBatchMetadataKeyError
from tap_grid.models import Batch

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def store(tmp_path: Path, settings: Any) -> LocalBackend:
    root = tmp_path / "files"
    root.mkdir()
    backend = LocalBackend(root)
    backend.initialise()
    settings.TAP_FILES_ROOT = str(root)
    return backend


def _entries(job: ActionJob) -> list[tuple[str, str, str]]:
    return [(e["via"], e["operation"], e["reference"]) for e in job.effects]


def _batch_of(path: str) -> Batch:
    node = cast("Any", TapFile.objects.select_related("entity").filter(path=path).first())  # type: ignore[misc]  # django-stubs: BaseModel manager
    assert node is not None, path
    return cast("Batch", Batch.objects.get(entity_id=node.entity.last_changed_batch_id))


@pytest.mark.spec("req-tap-cares-action-context-4")
@pytest.mark.spec("req-tap-cares-action-context-8")
def test_a_stored_file_is_one_effect_committed_before_the_file_operation_starts(
    world: kit.ActionWorld, store: LocalBackend, held_enqueue: list[tuple[str, ...]], monkeypatch: pytest.MonkeyPatch
):
    """A run that holds one file and submits no batch ends with one effect, on the row before any byte is stored."""
    at_the_store: list[Any] = []
    create = LocalBackend.create

    def spied(self: LocalBackend, *args: Any, **kwargs: Any) -> Any:
        job_id = str(ActionJob.objects.get().entity_id)
        at_the_store.append((kit.committed(job_id, "effects_recorded"), kit.committed(job_id, "effects")))
        return create(self, *args, **kwargs)

    monkeypatch.setattr(LocalBackend, "create", spied)

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        held = ctx.files.hold("/reports/2026-12.txt", io.BytesIO(b"the report"), media_type="text/plain")
        assert held.changed and held.file_version == 1

    kit.BODIES["conf"] = body
    job = world.run(world.configure("conf"))
    run_action_job.func(*held_enqueue[0])  # as a worker runs it: outside the admission transaction
    job.refresh_from_db()
    assert (job.status, job.conclusion) == ("complete", "complete"), job.failure
    assert (job.effects_recorded, job.results_written) == (1, 0) and job.recorded_effects() is True
    assert _entries(job) == [("files", "hold", "/reports/2026-12.txt")]
    assert len(at_the_store) == 1
    count, listed = at_the_store[0]
    assert count == 1 and [(e["via"], e["operation"], e["reference"]) for e in listed] == _entries(job)
    assert TapFile.objects.get(path="/reports/2026-12.txt").sha256


@pytest.mark.spec("req-tap-cares-action-context-4")
def test_a_run_killed_during_the_file_operation_still_shows_its_effect(
    world: kit.ActionWorld, store: LocalBackend, held_enqueue: list[tuple[str, ...]], monkeypatch: pytest.MonkeyPatch
):
    def dies(self: LocalBackend, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("killed during the file operation")

    monkeypatch.setattr(LocalBackend, "create", dies)

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        ctx.files.hold("/reports/half.txt", io.BytesIO(b"never stored"))

    kit.BODIES["conf"] = body
    job = world.run(world.configure("conf"))
    with pytest.raises(ActionFailed):
        run_action_job.func(*held_enqueue[0])
    job.refresh_from_db()
    assert (job.status, job.effects_recorded) == ("failed", 1)
    assert _entries(job) == [("files", "hold", "/reports/half.txt")]
    assert not TapFile.objects.exists()


@pytest.mark.spec("req-tap-cares-action-context-6")
@pytest.mark.spec("req-grid-service-batch-caller-metadata-4")
def test_the_batch_a_held_file_is_written_in_carries_the_runs_identity(world: kit.ActionWorld, store: LocalBackend):
    """A new file's batch and a new version's batch both; neither is the lifecycle batch."""
    batches: list[str] = []

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        ctx.files.hold("/reports/a.txt", io.BytesIO(b"one"))
        batches.append(str(_batch_of("/reports/a.txt").entity_id))
        again = ctx.files.hold("/reports/a.txt", io.BytesIO(b"two"))
        assert again.file_version == 2
        batches.append(str(_batch_of("/reports/a.txt").entity_id))
        batches.append(ctx.batch_id)

    kit.BODIES["conf"] = body
    job = world.run(world.configure("conf"))
    assert (job.status, job.effects_recorded) == ("complete", 2), job.failure
    first, second, lifecycle = batches
    assert len({first, second, lifecycle}) == 3, "the holding helper mints a batch of its own each time"
    stamp = kit.expected_stamp(world, job, "conf")
    for batch_id, name in ((first, "hold /reports/a.txt"), (second, "hold /reports/a.txt v2")):
        batch = Batch.objects.get(entity_id=batch_id)
        assert batch.name == name and batch.actor == kit.action_actor()
        assert {key: batch.metadata[key] for key in stamp} == stamp


@pytest.mark.spec("req-tap-cares-action-context-6")
@pytest.mark.spec("req-grid-service-batch-caller-metadata-3")
def test_an_action_that_stamps_a_file_batch_itself_is_refused_before_anything_is_stored(
    world: kit.ActionWorld, store: LocalBackend, monkeypatch: pytest.MonkeyPatch
):
    """The reserved keys are core's to supply: a direct call to the holding helper may not set one."""
    stored: list[Any] = []
    create = LocalBackend.create

    def counted(self: LocalBackend, *args: Any, **kwargs: Any) -> Any:
        stored.append(args)
        return create(self, *args, **kwargs)

    monkeypatch.setattr(LocalBackend, "create", counted)
    refused: list[str] = []

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        bound = get_caller_context()
        assert bound is not None
        for key in (
            "action",
            "run_configuration",
            "collector",
            "job",
            "emitter",
            "receiver",
            "reception",
            "arm_reconcile",
            "schedule_write",
        ):
            forged = replace(bound, batch_metadata={key: {"entity_id": str(uuid.uuid4())}})
            try:
                hold_file("/reports/forged.txt", io.BytesIO(b"x"), caller_context=forged)
            except ReservedBatchMetadataKeyError as exc:
                refused.append(str(exc))
        # A key nobody reserved is the caller's own to set.
        own = replace(bound, batch_metadata={"author_key": "mine"})
        hold_file("/reports/direct.txt", io.BytesIO(b"x"), caller_context=own)

    kit.BODIES["conf"] = body
    job = world.run(world.configure("conf"))
    assert job.status == "complete", job.failure
    assert len(refused) == 9 and all("reserved for tap_cares" in text for text in refused)
    assert len(stored) == 1 and not TapFile.objects.filter(path="/reports/forged.txt").exists()
    direct = _batch_of("/reports/direct.txt").metadata
    assert direct["author_key"] == "mine" and "action" not in direct and "run_configuration" not in direct
    assert job.effects_recorded == 0, "a write that bypasses the context is not counted"


@pytest.mark.spec("req-grid-service-batch-caller-metadata-7")
@pytest.mark.parametrize(
    "value",
    [object(), "x\x00y", {"k\x00": 1}, ["deep", {"er": "\x00"}], "\ud800", {"\udc00": 1}],
    ids=["not JSON", "NUL in a string", "NUL in a key", "NUL at depth", "lone surrogate", "lone surrogate key"],
)
def test_a_file_batch_whose_metadata_cannot_be_stored_is_refused_before_any_byte_is_stored(
    world: kit.ActionWorld, store: LocalBackend, monkeypatch: pytest.MonkeyPatch, value: Any
):
    """The holding helper checks the caller's batch metadata first, values included.

    Both kinds of value: one Python cannot encode, and one it encodes and the database refuses.
    """
    stored: list[Any] = []
    create = LocalBackend.create

    def counted(self: LocalBackend, *args: Any, **kwargs: Any) -> Any:
        stored.append(args)
        return create(self, *args, **kwargs)

    monkeypatch.setattr(LocalBackend, "create", counted)
    refused: list[str] = []

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        bound = get_caller_context()
        assert bound is not None
        batches = Batch.objects.count()
        try:
            hold_file(
                "/reports/unstorable.txt",
                io.BytesIO(b"x"),
                caller_context=replace(bound, batch_metadata={"author_key": value}),
            )
        except TypeError as exc:
            refused.append(str(exc))
        assert Batch.objects.count() == batches, "no batch was minted"

    kit.BODIES["conf"] = body
    job = world.run(world.configure("conf"))
    assert job.status == "complete", job.failure
    assert len(refused) == 1 and "cannot store as JSON" in refused[0]
    assert stored == [] and not TapFile.objects.filter(path="/reports/unstorable.txt").exists()


@pytest.mark.spec("req-tap-cares-action-execution-1")
@pytest.mark.spec("req-tap-cares-action-context-6")
def test_each_file_call_runs_as_the_runs_actor_whatever_actor_is_ambient_at_the_call(
    world: kit.ActionWorld, store: LocalBackend, monkeypatch: pytest.MonkeyPatch
):
    """The action's own code binds another user around each call; the gateway and the batch still see the run's."""
    from django.contrib.auth import get_user_model

    import tap_files.services as gateway
    from tap_auth.actors import acting_as

    other = get_user_model().objects.create_user(username="someone-else-entirely")
    actor = kit.action_actor()
    identifier = identifier_for(uuid.uuid4())
    callers: list[tuple[str, Any]] = []
    ambient: list[Any] = []
    real_store, real_add = gateway.store_file, gateway.add_file_version

    def seen_store(*args: Any, **kwargs: Any) -> Any:
        bound = get_caller_context()
        callers.append(("create", bound.user.pk if bound is not None and bound.user is not None else None))
        return real_store(*args, **kwargs)

    def seen_add(*args: Any, **kwargs: Any) -> Any:
        bound = get_caller_context()
        callers.append(("update", bound.user.pk if bound is not None and bound.user is not None else None))
        return real_add(*args, **kwargs)

    monkeypatch.setattr(gateway, "store_file", seen_store)
    monkeypatch.setattr(gateway, "add_file_version", seen_add)

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        with acting_as(other):
            ctx.files.create(identifier, "a.bin", io.BytesIO(b"one"))
            ctx.files.update(identifier, 1, "a.bin", io.BytesIO(b"two"))
            ctx.files.hold("/reports/nested.txt", io.BytesIO(b"x"))
            bound = get_caller_context()
            ambient.append(bound.user.pk if bound is not None and bound.user is not None else None)

    kit.BODIES["conf"] = body
    job = world.run(world.configure("conf"))
    assert (job.status, job.effects_recorded) == ("complete", 3), job.failure
    assert callers == [("create", actor.pk), ("update", actor.pk)]
    assert ambient == [other.pk], "what was ambient is restored after each call"
    batch: Any = _batch_of("/reports/nested.txt")
    assert batch.actor_id == actor.pk and batch.actor_id != other.pk
    stamp = kit.expected_stamp(world, job, "conf")
    assert {key: batch.metadata[key] for key in stamp} == stamp
    assert store.stat(identifier).head == 2


@pytest.mark.spec("req-tap-cares-action-context-8")
def test_create_and_update_store_bytes_announce_first_and_write_no_node(world: kit.ActionWorld, store: LocalBackend):
    identifier = identifier_for(uuid.uuid4())
    versions: list[int] = []

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        versions.append(ctx.files.create(identifier, "a.bin", io.BytesIO(b"one"), reason="first").version)
        versions.append(ctx.files.update(identifier, 1, "a.bin", io.BytesIO(b"two")).version)

    kit.BODIES["conf"] = body
    job = world.run(world.configure("conf"))
    assert (job.status, job.effects_recorded) == ("complete", 2), job.failure
    assert versions == [1, 2] and store.stat(identifier).head == 2
    assert _entries(job) == [("files", "create", identifier), ("files", "update", identifier)]
    assert not TapFile.objects.exists()


@pytest.mark.spec("req-tap-cares-action-context-5")
@pytest.mark.spec("req-tap-cares-action-deadline-3")
def test_a_run_closed_from_outside_refuses_every_file_call(
    world: kit.ActionWorld, store: LocalBackend, monkeypatch: pytest.MonkeyPatch
):
    identifier, late = identifier_for(uuid.uuid4()), identifier_for(uuid.uuid4())
    refused: list[str] = []

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        ctx.files.create(identifier, "a.bin", io.BytesIO(b"one"))
        assert run_lifecycle.abandon(ActionJob, ctx.job_entity_id, "deadline_exceeded", "test: past its deadline")
        for name, call in (
            ("create", lambda: ctx.files.create(late, "b.bin", io.BytesIO(b"late"))),
            ("update", lambda: ctx.files.update(identifier, 1, "a.bin", io.BytesIO(b"late"))),
            ("hold", lambda: ctx.files.hold("/reports/late.txt", io.BytesIO(b"late"))),
        ):
            try:
                call()  # type: ignore[no-untyped-call]
            except RunNotRunning:
                refused.append(name)

    kit.BODIES["conf"] = body
    job = world.run(world.configure("conf"))
    assert refused == ["create", "update", "hold"]
    assert (job.status, job.closed_by, job.effects_recorded) == ("abandoned", "mop_up", 1)
    assert _entries(job) == [("files", "create", identifier)]
    assert store.stat(identifier).head == 1 and not store.exists(late) and not TapFile.objects.exists()


@pytest.mark.spec("req-tap-cares-action-context-7")
def test_a_file_call_inside_the_actions_own_transaction_is_refused_before_anything_is_stored(
    world: kit.ActionWorld, store: LocalBackend, held_enqueue: list[tuple[str, ...]]
):
    identifier = identifier_for(uuid.uuid4())
    refused: list[str] = []

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        with transaction.atomic():
            for call in (
                lambda: ctx.files.create(identifier, "a.bin", io.BytesIO(b"one")),
                lambda: ctx.files.update(identifier, 1, "a.bin", io.BytesIO(b"two")),
                lambda: ctx.files.hold("/reports/inside.txt", io.BytesIO(b"x")),
            ):
                try:
                    call()  # type: ignore[no-untyped-call]
                except EffectInsideTransaction as exc:
                    refused.append(str(exc).split(" was called", 1)[0])

    kit.BODIES["conf"] = body
    job = world.run(world.configure("conf"))
    run_action_job.func(*held_enqueue[0])
    job.refresh_from_db()
    assert refused == ["ctx.files.create", "ctx.files.update", "ctx.files.hold"]
    assert (job.status, job.effects_recorded, job.effects) == ("complete", 0, []), job.failure
    assert not store.exists(identifier) and not TapFile.objects.exists()


@pytest.mark.spec("req-tap-cares-action-context-8")
def test_a_file_call_that_names_nothing_is_refused_before_it_is_announced(world: kit.ActionWorld, store: LocalBackend):
    raised: list[str] = []

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        for call in (
            lambda: ctx.files.hold("", io.BytesIO(b"x")),
            lambda: ctx.files.create(None, "a.bin", io.BytesIO(b"x")),
            lambda: ctx.files.update(7, 1, "a.bin", io.BytesIO(b"x")),
        ):
            try:
                call()  # type: ignore[no-untyped-call]
            except ValueError as exc:
                raised.append(str(exc))

    kit.BODIES["conf"] = body
    job = world.run(world.configure("conf"))
    assert len(raised) == 3 and (job.status, job.effects_recorded, job.effects) == ("complete", 0, [])
