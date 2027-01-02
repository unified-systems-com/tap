"""The action context: batch identity, announced effects, GRIFT submission, and the series.

Spec: tap_cares/specs/spec-tap-cares-action.md (req-tap-cares-action-context-1..6, -writes-1, -2, -4,
-5, -deadline-3, -series-1..4), spec-tap-cares-run-configuration.md (req-tap-cares-runconfig-action-2).

The criteria that name `ctx.files` (-context-4, -context-5, -context-6, -context-7, -deadline-3) are
proved here for `ctx.record_effect`, `ctx.submit_grift` and a direct grid write, and for the file
calls in `test_action_files.py`.
"""

from __future__ import annotations

import contextvars
import inspect
import operator
import threading
import uuid
from datetime import datetime
from typing import Any, cast

import pytest
from django.db import connection, transaction

from tap_auth.actors import acting_as
from tap_cares import run_lifecycle
from tap_cares.action_run import ActionFailed, run_action_job
from tap_cares.exceptions import EffectInsideTransaction, GriftRejectedError
from tap_cares.models import ActionJob
from tap_cares.runs import RunNotRunning
from tap_cares.tests import action_kit as kit
from tap_cares.tests.fakes import codes
from tap_grid.caller_context import get_caller_context
from tap_grid.models import Batch, BatchStatus, Edge


def _lifecycle_batch_of(job: ActionJob) -> Batch:
    return cast("Batch", Batch.objects.get(entity_id=job.entity.last_changed_batch_id))


def _expected_stamp(world: kit.ActionWorld, job: ActionJob, short: str, version: int) -> dict[str, Any]:
    assert kit.ACTIONS[short].ACTION_VERSION == version
    return kit.expected_stamp(world, job, short)


# ---------------------------------------------------------------------------
# Batch identity (req-tap-cares-action-context-1, -6)
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestBatchIdentity:
    @pytest.mark.spec("req-tap-cares-action-context-1")
    @pytest.mark.spec("req-tap-cares-runconfig-action-2")
    def test_every_submitted_batch_and_the_lifecycle_batch_carry_identity(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any]
    ):
        submitted: list[str] = []

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            for name in ("one", "two"):
                result = ctx.submit_grift(kit.doc(kit.note_node(name), metadata={"author_key": name}))
                submitted.extend(str(b.batch_entity_id) for b in result.imported_batches)

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        assert (job.status, job.conclusion) == ("complete", "complete"), job.failure
        stamp = _expected_stamp(world, job, "conf", kit.ConfAction.ACTION_VERSION)
        assert len(submitted) == 2
        for batch_id, name in zip(submitted, ("one", "two"), strict=True):
            metadata = Batch.objects.get(entity_id=batch_id).metadata
            assert {k: metadata[k] for k in stamp} == stamp
            assert metadata["author_key"] == name, "the document's own metadata keys survive"
        lifecycle = _lifecycle_batch_of(job).metadata
        assert {k: lifecycle[k] for k in stamp} == stamp

    @pytest.mark.spec("req-tap-cares-action-context-1")
    @pytest.mark.spec("req-tap-cares-runconfig-action-2")
    @pytest.mark.spec("req-tap-cares-runconfig-traceability-7")
    @pytest.mark.parametrize(
        "key",
        [
            "action",
            "run_configuration",
            "collector",
            "job",
            "emitter",
            "receiver",
            "reception",
            "arm_reconcile",
            "schedule_write",
        ],
    )
    def test_a_document_that_sets_a_reserved_key_is_refused_before_anything_is_announced(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any], key: str
    ):
        _result, note, _run = action_types

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            ctx.submit_grift(kit.doc(kit.note_node("forged"), metadata={key: {"entity_id": "mine"}}))

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        assert (job.status, job.failure_kind) == ("failed", "error")
        assert key in job.failure and "which core writes for every run" in job.failure
        assert job.effects_recorded == 0 and not note.objects.exists()

    @pytest.mark.spec("req-grift-yield-13")
    def test_every_batch_of_the_run_is_its_configurations_write(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch
    ):
        """Submitted batches and the lifecycle batch a direct write lands on are the configuration's (Q371a)."""
        from tap_grid.tests.join_spy import assert_joins_kept_identity, record_joins

        joins = record_joins(monkeypatch)
        submitted: list[str] = []

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            result = ctx.submit_grift(kit.doc(kit.note_node("identity")))
            submitted.extend(str(b.batch_entity_id) for b in result.imported_batches)

        kit.BODIES["conf"] = body
        first = world.configure("conf")
        job = world.run(first)
        assert (job.status, job.conclusion) == ("complete", "complete"), job.failure
        identity = {
            "kind": "action",
            "plugin": kit.SCOPE,
            "component": "conf",
            "configuration": str(job.run_configuration_id),
        }
        assert [Batch.objects.get(entity_id=b).write_identity for b in submitted] == [identity]
        assert _lifecycle_batch_of(job).write_identity == identity
        # The run's record (its open, claim, close and seal) is written into the lifecycle batch inside
        # the run's scope, at kickoff and in the task: under the identity the batch was opened with.
        assert_joins_kept_identity(joins, str(_lifecycle_batch_of(job).entity_id))

    def test_the_stamp_refuses_a_config_of_no_known_kind(self):
        from tap_cares.emitters.base import EmitterConfig
        from tap_cares.run_record import batch_stamp

        config = EmitterConfig(
            emitter_entity_id=uuid.uuid7(),
            emission_job_entity_id=uuid.uuid7(),
            run_configuration_entity_id=uuid.uuid7(),
            run_configuration_history_id=1,
            run_configuration_version=1,
            settings={},
            secret_ref="",
            secret_data={},
        )
        with pytest.raises(TypeError, match="neither a collector's nor an action's"):
            batch_stamp(config, kit.ConfAction, "x:y")

    @pytest.mark.spec("req-tap-cares-action-context-6")
    def test_a_direct_grid_write_inside_act_lands_on_the_stamped_lifecycle_batch(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any]
    ):
        from tap_grid.service_types import WriteOperation
        from tap_grid.services import write_batch

        _result, note, _run = action_types

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            ctx.record_effect("grid_write", "a note written with a service-layer verb")
            written = write_batch(
                [WriteOperation(verb="create_node", type_slug=kit.NOTE_TYPE, payload={"name": "direct"})]
            )
            assert written.success, [r.errors for r in written.results]

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        assert (job.status, job.effects_recorded, job.results_written) == ("complete", 1, 0), job.failure
        lifecycle = _lifecycle_batch_of(job)
        assert note.objects.get(name="direct").entity.last_changed_batch_id == lifecycle.entity_id
        assert set(lifecycle.metadata) >= {"action", "run_configuration"}


# ---------------------------------------------------------------------------
# Announced effects and the closed run (req-tap-cares-action-context-4, -5, -deadline-3)
# ---------------------------------------------------------------------------


def _committed_effects(job_id: str) -> int:
    """`effects_recorded` as another connection sees it: only what is committed."""
    return cast("int", kit.committed(job_id, "effects_recorded"))


def _entries(job: ActionJob) -> list[tuple[str, str, str]]:
    """Each stored effect as (via, operation, reference), in the order announced."""
    return [(e["via"], e["operation"], e["reference"]) for e in job.effects]


@pytest.mark.django_db(transaction=True)
class TestEffects:
    @pytest.mark.spec("req-tap-cares-action-context-4")
    def test_an_effect_is_committed_before_the_operation_it_announces(
        self, world: kit.ActionWorld, held_enqueue: list[tuple[str, ...]]
    ):
        """The count is on the row, committed, while `act` is still running and when it then dies."""
        seen: list[int] = []

        def body(action: Any, ctx: Any) -> None:
            ctx.record_effect("outbound_request", "POST /things")
            seen.append(_committed_effects(str(ctx.job_entity_id)))
            raise RuntimeError("killed during the operation")

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        with pytest.raises(ActionFailed):
            run_action_job.func(*held_enqueue[0])  # as a worker runs it: outside the admission transaction
        job.refresh_from_db()
        assert seen == [1]
        assert (job.status, job.effects_recorded, job.results_written) == ("failed", 1, 0)
        assert job.recorded_effects() is True

    @pytest.mark.spec("req-tap-cares-action-context-7")
    @pytest.mark.spec("req-tap-cares-action-context-4")
    def test_a_context_mutation_inside_the_actions_own_transaction_is_refused_before_anything_is_counted(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any], held_enqueue: list[tuple[str, ...]]
    ):
        """Inside a transaction the action opened, the announcement could not be committed first.

        So the call is refused there, and nothing is counted, listed or written; the same calls
        made outside the transaction go through. Run as a worker runs it, with no transaction open
        when core builds the context.
        """
        result, note, _run = action_types
        refused: list[str] = []
        seen: list[Any] = []

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            assert not connection.in_atomic_block, "core holds no transaction when it calls act"
            job_id = str(ctx.job_entity_id)
            with transaction.atomic():
                for call in (
                    lambda: ctx.record_effect("outbound_request", "POST /things"),
                    lambda: ctx.submit_grift(kit.doc(kit.result_node("inside"), kit.note_node("inside"))),
                ):
                    try:
                        call()  # type: ignore[no-untyped-call]
                    except EffectInsideTransaction as exc:
                        refused.append(str(exc))
                # Read on this connection too: a savepoint's write would be visible here.
                mine = ActionJob.objects.get(entity_id=job_id)
                seen.append((mine.effects_recorded, mine.effects, _committed_effects(job_id)))
                with transaction.atomic():  # and however deep the action's own nesting goes
                    with pytest.raises(EffectInsideTransaction):
                        ctx.record_effect("outbound_request", "POST /deeper")
            ctx.record_effect("outbound_request", "POST /things")
            ctx.submit_grift(kit.doc(kit.result_node("outside")))
            seen.append(_committed_effects(job_id))

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        run_action_job.func(*held_enqueue[0])  # as a worker runs it: outside the admission transaction
        job.refresh_from_db()
        assert (job.status, job.conclusion) == ("complete", "complete"), job.failure
        assert len(refused) == 2
        assert "ctx.record_effect was called inside a database transaction this action opened" in refused[0]
        assert "ctx.submit_grift was called inside" in refused[1] and "Nothing was counted" in refused[1]
        assert seen == [(0, [], 0), 2]
        assert (job.effects_recorded, job.results_written) == (2, 1)
        assert [(via, operation) for via, operation, _ in _entries(job)] == [
            ("record_effect", "outbound_request"),
            ("submit_grift", "submit_grift"),
        ]
        assert list(result.objects.values_list("name", flat=True)) == ["outside"] and not note.objects.exists()

    @pytest.mark.spec("req-tap-cares-action-context-7")
    def test_a_transaction_on_a_thread_the_action_started_is_the_actions_own(
        self, world: kit.ActionWorld, held_enqueue: list[tuple[str, ...]]
    ):
        """Core holds no transaction on another thread's connection, so any open there is the action's."""
        outcomes: list[str] = []

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()

            def on_a_thread() -> None:
                try:
                    ctx.record_effect("outbound_request", "from the thread, no transaction")
                    outcomes.append("announced")
                    with transaction.atomic():
                        try:
                            ctx.record_effect("outbound_request", "from the thread, in its transaction")
                        except EffectInsideTransaction:
                            outcomes.append("refused")
                finally:
                    connection.close()

            thread = threading.Thread(target=contextvars.copy_context().run, args=(on_a_thread,))
            thread.start()
            thread.join()

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        run_action_job.func(*held_enqueue[0])
        job.refresh_from_db()
        assert outcomes == ["announced", "refused"]
        assert (job.status, job.effects_recorded) == ("complete", 1), job.failure
        assert _entries(job) == [("record_effect", "outbound_request", "from the thread, no transaction")]

    @pytest.mark.spec("req-tap-cares-action-context-7")
    @pytest.mark.spec("req-tap-cares-action-context-4")
    def test_autocommit_turned_off_by_the_action_is_its_own_transaction_too(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any], held_enqueue: list[tuple[str, ...]]
    ):
        """A transaction with no atomic block: the action turned the connection's autocommit off.

        No block is open, so the block count says nothing; the announcement's own block would not
        commit when it ends, and a rollback would take it away after the effect was made. So the
        calls are refused there as inside an atomic block, with nothing counted, listed or written,
        and go through once autocommit is back on. The same on a thread the action started.
        """
        result, note, _run = action_types
        refused: list[str] = []
        seen: list[Any] = []
        on_thread: list[str] = []

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            assert connection.get_autocommit() and not connection.in_atomic_block, "as core calls act"
            job_id = str(ctx.job_entity_id)
            connection.set_autocommit(False)
            try:
                assert not connection.in_atomic_block and len(connection.atomic_blocks) == 0
                for call in (
                    lambda: ctx.record_effect("outbound_request", "POST /things"),
                    lambda: ctx.submit_grift(kit.doc(kit.result_node("inside"), kit.note_node("inside"))),
                ):
                    try:
                        call()  # type: ignore[no-untyped-call]
                    except EffectInsideTransaction as exc:
                        refused.append(str(exc))
                # On this connection a write that had not committed would still be visible.
                mine = ActionJob.objects.get(entity_id=job_id)
                seen.append((mine.effects_recorded, mine.effects, _committed_effects(job_id)))
                connection.rollback()
            finally:
                connection.set_autocommit(True)
            ctx.record_effect("outbound_request", "POST /things")
            seen.append(_committed_effects(job_id))

            def a_thread() -> None:
                try:
                    connection.set_autocommit(False)
                    try:
                        ctx.record_effect("outbound_request", "from the thread, autocommit off")
                        on_thread.append("announced")
                    except EffectInsideTransaction:
                        on_thread.append("refused")
                    finally:
                        connection.rollback()
                        connection.set_autocommit(True)
                finally:
                    connection.close()

            thread = threading.Thread(target=contextvars.copy_context().run, args=(a_thread,))
            thread.start()
            thread.join()

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        run_action_job.func(*held_enqueue[0])  # as a worker runs it: outside the admission transaction
        job.refresh_from_db()
        assert (job.status, job.conclusion) == ("complete", "complete"), job.failure
        assert len(refused) == 2 and all("autocommit turned off" in text for text in refused)
        assert "ctx.record_effect was called inside" in refused[0]
        assert "ctx.submit_grift was called inside" in refused[1]
        assert seen == [(0, [], 0), 1] and on_thread == ["refused"]
        assert (job.effects_recorded, job.results_written) == (1, 0)
        assert _entries(job) == [("record_effect", "outbound_request", "POST /things")]
        assert not result.objects.exists() and not note.objects.exists()

    @pytest.mark.spec("req-tap-cares-run-helper-6")
    @pytest.mark.spec("req-tap-cares-action-context-8")
    def test_the_listed_write_beside_the_effect_count_takes_the_effect_list_and_nothing_else(
        self, world: kit.ActionWorld, held_enqueue: list[tuple[str, ...]]
    ):
        """Core's own write beside `effects_recorded`: `effects` only, and never a lifecycle column."""
        refusals: dict[str, str] = {}

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            handle = ctx._run
            for column, value in (
                ("status", "complete"),
                ("closed_by", "mop_up"),
                ("cleanup_status", "succeeded"),
                ("report", {"forged": True}),
                ("secret_ref", "other:envelope"),
                ("effects_recorded", 40),
                ("results_written", 40),
            ):
                with pytest.raises(ValueError, match="may not be written beside ActionJob.effects_recorded") as refused:
                    handle._add_listed("effects_recorded", 1, lambda row, c=column, v=value: {c: v, "effects": []})
                refusals[column] = str(refused.value)
            # The public call takes no field. Called by name, so no checker reads a bad keyword here.
            assert list(inspect.signature(type(handle).add).parameters) == ["self", "name", "n"]
            with_a_field = operator.methodcaller("add", "effects_recorded", 1, fields=lambda row: {"effects": []})
            with pytest.raises(TypeError):
                with_a_field(handle)
            # The count is never raised without its entry: not by the public call, which a plugin
            # holding the handle could make, and not by a listed write that leaves the list out.
            with pytest.raises(ValueError, match="is raised only together with effects"):
                handle.add("effects_recorded", 1)
            with pytest.raises(ValueError, match="is raised only together with effects"):
                handle.add("effects_recorded")
            with pytest.raises(ValueError, match="is raised only together with effects"):
                handle._add_listed("effects_recorded", 1, lambda row: {})
            mine = ActionJob.objects.get(entity_id=ctx.job_entity_id)
            assert (mine.status, mine.effects_recorded, mine.effects, mine.secret_ref) == ("running", 0, [], "")
            handle._add_listed("effects_recorded", 1, lambda row: {"effects": [*row.effects, {"via": "test"}]})

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        run_action_job.func(*held_enqueue[0])
        job.refresh_from_db()
        assert (job.status, job.closed_by, job.cleanup_status) == ("complete", "run", ""), job.failure
        assert (job.effects_recorded, job.effects, job.results_written) == (1, [{"via": "test"}], 0)
        assert sorted(refusals) == sorted(
            ["status", "closed_by", "cleanup_status", "report", "secret_ref", "effects_recorded", "results_written"]
        )
        assert all(column in text for column, text in refusals.items())

    @pytest.mark.spec("req-tap-cares-action-context-8")
    @pytest.mark.spec("req-tap-cares-action-context-4")
    def test_each_announced_effect_is_listed_on_the_job_before_the_mutation_is_made(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any], held_enqueue: list[tuple[str, ...]]
    ):
        """One entry per announcement, committed with the count, in order, whatever the call."""
        seen: list[Any] = []
        batches: list[str] = []

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            job_id = str(ctx.job_entity_id)
            ctx.record_effect("outbound_request", "POST /things")
            seen.append((_committed_effects(job_id), len(kit.committed(job_id, "effects"))))
            document = kit.doc(kit.result_node("one"))
            batches.extend(str(b["batch_entity"]["entity_id"]) for b in document["batches"])
            ctx.submit_grift(document)
            ctx.record_effect("lease")  # a reference is optional
            seen.append((_committed_effects(job_id), len(kit.committed(job_id, "effects"))))
            raise RuntimeError("killed after its third effect")

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        before = datetime.fromisoformat(job.started_at.isoformat())
        with pytest.raises(ActionFailed):
            run_action_job.func(*held_enqueue[0])
        job.refresh_from_db()
        assert seen == [(1, 1), (3, 3)] and len(batches) == 1
        assert (job.status, job.effects_recorded) == ("failed", 3)
        assert _entries(job) == [
            ("record_effect", "outbound_request", "POST /things"),
            ("submit_grift", "submit_grift", batches[0]),
            ("record_effect", "lease", ""),
        ]
        assert all(set(entry) == {"operation", "reference", "recorded_at", "via"} for entry in job.effects)
        stamps = [datetime.fromisoformat(entry["recorded_at"]) for entry in job.effects]
        assert stamps == sorted(stamps) and before <= stamps[0]

    @pytest.mark.spec("req-tap-cares-action-context-8")
    def test_the_list_of_effects_is_never_truncated(self, world: kit.ActionWorld):
        """No ceiling on how many entries, and none on how long one is."""
        count, long_reference = 75, "object/" + "x" * 5000

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            for part in range(count):
                ctx.record_effect("upload", f"{long_reference}/{part}")

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        assert (job.status, job.effects_recorded, len(job.effects)) == ("complete", count, count), job.failure
        assert [entry["reference"] for entry in job.effects] == [f"{long_reference}/{part}" for part in range(count)]

    @pytest.mark.spec("req-tap-cares-action-context-4")
    def test_an_announced_effect_is_logged_with_the_runs_envelope_values_masked(
        self, world: kit.ActionWorld, caplog: pytest.LogCaptureFixture
    ):
        """`kind` and `reference` are the action's own words; the record itself carries them scrubbed."""

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            token, url = action.config.secret_data["token"], action.config.secret_data["base_url"]
            ctx.record_effect("outbound_request", f"POST {url}/things?token={token}")
            ctx.record_effect(f"call with {token}")

        kit.BODIES["tested"] = body
        with caplog.at_level("DEBUG"):
            job = world.run(world.configure("tested", secret="main"))
        assert (job.status, job.effects_recorded) == ("complete", 2), job.failure
        announced = [r for r in caplog.records if "[f682]" in r.getMessage()]
        assert len(announced) == 2 and "POST " in announced[0].getMessage()
        # The handlers' formatter would mask the finished line; the record is scrubbed before that.
        logged = caplog.text + "".join(f"{r.getMessage()} {r.args!r}" for r in caplog.records)
        assert kit.TOKEN not in logged and "destination.invalid" not in logged
        assert kit.TOKEN not in str(job.report) + job.failure

    @pytest.mark.spec("req-tap-cares-action-context-8")
    @pytest.mark.spec("req-tap-cares-action-secrets-2")
    def test_a_stored_effect_masks_every_leaf_of_the_runs_envelope(
        self, world: kit.ActionWorld, held_enqueue: list[tuple[str, ...]]
    ):
        """The entry is scrubbed before it is stored, the host as well as the token; its shape stays."""
        stored: list[str] = []

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            token, url = action.config.secret_data["token"], action.config.secret_data["base_url"]
            ctx.record_effect(f"call with {token}", f"POST {url}/things?token={token}")
            stored.append(str(kit.committed(ctx.job_entity_id, "effects")))

        kit.BODIES["tested"] = body
        job = world.run(world.configure("tested", secret="main"))
        run_action_job.func(*held_enqueue[0])
        job.refresh_from_db()
        assert (job.status, job.effects_recorded, len(job.effects)) == ("complete", 1, 1), job.failure
        entry = job.effects[0]
        assert entry["operation"].startswith("call with ") and entry["reference"].startswith("POST ")
        assert entry["reference"].endswith("/things?token=" + entry["operation"].removeprefix("call with "))
        for kept in (stored[0], str(job.effects)):
            assert kit.TOKEN not in kept and "destination.invalid" not in kept, kept
        history = ActionJob.history.model.objects.filter(entity_id=job.entity_id).values_list("effects", flat=True)
        assert kit.TOKEN not in str(list(history)) and "destination.invalid" not in str(list(history))

    @pytest.mark.spec("req-tap-cares-action-context-4")
    def test_record_effect_needs_a_kind(self, world: kit.ActionWorld):
        raised: list[str] = []

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            for bad in ("", None):
                try:
                    ctx.record_effect(bad)
                except ValueError as exc:
                    raised.append(str(exc))

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        assert len(raised) == 2 and (job.status, job.effects_recorded) == ("complete", 0)

    @pytest.mark.spec("req-tap-cares-action-execution-5")
    def test_a_declared_scope_is_stored_with_the_runs_envelope_values_masked(
        self, world: kit.ActionWorld, held_enqueue: list[tuple[str, ...]]
    ):
        """The declaration is on the job while the run is still running, before any seal."""
        from tap_cares.run_report import Scope

        stored: list[str] = []

        def body(action: Any, ctx: Any) -> None:
            token, url = action.config.secret_data["token"], action.config.secret_data["base_url"]
            scopes = [Scope("account", f"acct-{token}"), Scope(f"host {url}", "primary")]
            ctx.report.declare_scopes(scopes)
            stored.append(str(ActionJob.objects.get(entity_id=ctx.job_entity_id).declared_scopes))
            for scope in scopes:
                ctx.report.scope_done(scope, "complete")

        kit.BODIES["tested"] = body
        job = world.run(world.configure("tested", secret="main"))
        run_action_job.func(*held_enqueue[0])
        job.refresh_from_db()
        assert (job.status, job.conclusion) == ("complete", "complete"), job.failure
        assert len(job.declared_scopes) == 2 and job.declared_scopes[1]["key"] == "primary"
        for kept in (stored[0], str(job.declared_scopes), str(job.report)):
            assert "acct-" in kept
            assert kit.TOKEN not in kept, kept
            assert "destination.invalid" not in kept, kept

    @pytest.mark.spec("req-tap-cares-action-context-5")
    @pytest.mark.spec("req-tap-cares-action-deadline-3")
    def test_a_run_closed_from_outside_refuses_every_context_mutation(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any]
    ):
        result, note, _run = action_types
        refused: list[str] = []

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            ctx.record_effect("before", "announced while the run was still running")
            ctx.submit_grift(kit.doc(kit.result_node("early")))
            assert run_lifecycle.abandon(ActionJob, ctx.job_entity_id, "deadline_exceeded", "test: past its deadline")
            try:
                ctx.record_effect("late", "after the abandon")
            except RunNotRunning as exc:
                refused.append(type(exc).__name__)
            try:
                ctx.submit_grift(kit.doc(kit.result_node("late"), kit.note_node("late")))
            except RunNotRunning as exc:
                refused.append(type(exc).__name__)

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        assert refused == ["RunNotRunning", "RunNotRunning"]
        # The abandon stands, and nothing announced or submitted after it changed anything.
        assert (job.status, job.closed_by, job.failure_kind) == ("abandoned", "mop_up", "deadline_exceeded")
        assert (job.effects_recorded, job.results_written) == (2, 1)
        assert [(via, operation) for via, operation, _ in _entries(job)] == [
            ("record_effect", "before"),
            ("submit_grift", "submit_grift"),
        ], "a refused announcement appends nothing"
        assert list(result.objects.values_list("name", flat=True)) == ["early"] and not note.objects.exists()
        assert _lifecycle_batch_of(job).status == BatchStatus.FAILED

    @pytest.mark.spec("req-tap-cares-action-context-5")
    def test_a_run_closed_between_the_announcement_and_the_import_refuses_the_import(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any]
    ):
        """The abandon boundary inside one `submit_grift`: announced, then closed, then the import.

        The import takes the job's row lock, finds the run closed and is refused whole; the
        announced count and its entry stand (ruled 2026-12-05: the shared helper's row lock is the rule).
        """
        result, note, _run = action_types
        refused: list[str] = []
        produced: list[Any] = []

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            announce = ctx._announce

            def announce_then_close(*announced: str) -> None:
                announce(*announced)
                assert run_lifecycle.abandon(
                    ActionJob, ctx.job_entity_id, "deadline_exceeded", "test: closed after the announcement"
                )

            ctx._announce = announce_then_close
            try:
                ctx.submit_grift(kit.doc(kit.result_node("late"), kit.note_node("late")))
            except RunNotRunning as exc:
                refused.append(str(exc))
            produced.extend(ctx.produced_batches)

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        assert len(refused) == 1 and "its result batch was refused whole" in refused[0]
        assert (job.status, job.closed_by, job.failure_kind) == ("abandoned", "mop_up", "deadline_exceeded")
        assert (job.effects_recorded, job.results_written) == (1, 0)
        assert [(via, operation) for via, operation, _ in _entries(job)] == [("submit_grift", "submit_grift")]
        assert not result.objects.exists() and not note.objects.exists() and produced == []
        assert not Edge.objects.filter(edge_type="PRODUCED_BATCH", from_entity_id=job.entity_id).exists()


@pytest.mark.django_db
class TestTheHarnessTransactionIsNotTheActions:
    @pytest.mark.spec("req-tap-cares-action-context-7")
    def test_a_transaction_open_before_core_built_the_context_does_not_refuse(self, world: kit.ActionWorld):
        """This test runs inside the harness's own transaction, as most of the suite does.

        That transaction was open when core built the context, so it is not the action's: the
        calls go through. One the action opens on top of it is refused all the same.
        """
        seen: list[Any] = []

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            seen.append(connection.in_atomic_block)
            ctx.record_effect("outbound_request", "inside the harness transaction only")
            with transaction.atomic(), pytest.raises(EffectInsideTransaction):
                ctx.record_effect("outbound_request", "inside the action's own, on top of it")

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        assert seen == [True]
        assert (job.status, job.effects_recorded, len(job.effects)) == ("complete", 1, 1), job.failure


# ---------------------------------------------------------------------------
# What an action writes (req-tap-cares-action-writes, -context-2)
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestWrites:
    @pytest.mark.spec("req-tap-cares-action-writes-1")
    def test_minted_nodes_are_stamped_counted_and_their_batches_linked(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any]
    ):
        result, note, _run = action_types
        batches: list[str] = []

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            first = ctx.submit_grift(kit.doc(kit.result_node("a"), kit.result_node("b"), kit.note_node("n")))
            second = ctx.submit_grift(kit.doc(kit.result_node("c", run_id=str(ctx.job_entity_id))))
            batches.extend(str(b.batch_entity_id) for r in (first, second) for b in r.imported_batches)

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        assert (job.status, job.conclusion) == ("complete", "complete"), job.failure
        assert set(result.objects.values_list("tap_run_id", flat=True)) == {job.entity_id}
        assert result.objects.count() == 3 and note.objects.count() == 1 and job.effects_recorded == 2
        # Every row the batches created, minted or persistent (owner ruling 2026-12-05, Q78a).
        assert job.results_written == 4
        # Each batch the run produced is linked to its job (req-grid-edge-produced-batch).
        produced: list[Any] = list(Edge.objects.filter(edge_type="PRODUCED_BATCH", from_entity_id=job.entity_id))
        assert sorted(str(e.to_entity_id) for e in produced) == sorted(batches)
        assert {e.properties["disposition"] for e in produced} == {"imported"}

    @pytest.mark.spec("req-tap-cares-action-execution-1")
    def test_an_announcement_and_a_batch_are_the_runs_actors_whatever_actor_is_ambient_at_the_call(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any]
    ):
        """The action's own code binds a user with no capability around the calls; they are still the run's."""
        from django.contrib.auth import get_user_model

        _result, note, _run = action_types
        other = get_user_model().objects.create_user(username="someone-else-entirely")
        batches: list[str] = []
        ambient: list[Any] = []

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            with acting_as(other):
                ctx.record_effect("outbound_request", "POST /things")
                result = ctx.submit_grift(kit.doc(kit.note_node("written under a nested actor")))
                batches.extend(str(b.batch_entity_id) for b in result.imported_batches)
                bound = get_caller_context()
                ambient.append(bound.user.pk if bound is not None and bound.user is not None else None)

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        assert (job.status, job.conclusion) == ("complete", "complete"), job.failure
        assert (job.effects_recorded, job.results_written) == (2, 1) and note.objects.count() == 1
        assert ambient == [other.pk], "what was ambient is restored after each call"
        [batch_id] = batches
        written: Any = Batch.objects.get(entity_id=batch_id)
        assert written.actor_id == kit.action_actor().pk and written.actor_id != other.pk

    @pytest.mark.spec("req-tap-cares-action-writes-1")
    @pytest.mark.spec("req-tap-cares-run-results-written-6")
    def test_results_written_counts_rows_created_updated_or_removed_and_not_a_row_left_unchanged(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any]
    ):
        """One row per batch here, so the count after each batch says what that batch added."""
        from tap_grid.tests.test_grift import _batch_entity_id, _container_with_removals, _minimal_doc, _remove_target

        _result, note, _run = action_types
        counts: list[int] = []

        def written(ctx: Any) -> int:
            return int(ActionJob.objects.get(entity_id=ctx.job_entity_id).results_written)

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            ctx.submit_grift(kit.doc(kit.note_node("kept", "as first written")))  # created
            counts.append(written(ctx))
            ctx.submit_grift(kit.doc(kit.note_node("kept", "changed")))  # updated
            counts.append(written(ctx))
            ctx.submit_grift(kit.doc(kit.note_node("kept", "changed")))  # the same again: nothing written
            counts.append(written(ctx))
            kept = note.objects.get(name="kept")
            deletes = {
                "on_missing": "error",
                "on_tombstoned": "ignore",
                "edges": [],
                "nodes": [_remove_target(str(kept.entity_id), kit.NOTE_TYPE, "no longer asserted")],
            }
            ctx.submit_grift(_minimal_doc([_container_with_removals(_batch_entity_id(), deletes=deletes)]))  # removed
            counts.append(written(ctx))

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        assert (job.status, job.conclusion) == ("complete", "complete"), job.failure
        assert counts == [1, 2, 2, 3]
        assert (job.results_written, job.effects_recorded) == (3, 4), "four batches announced, three rows written"
        assert not note.objects.filter(name="kept").exists()

    @pytest.mark.spec("req-tap-cares-action-writes-1")
    def test_a_node_naming_another_run_is_refused_with_its_whole_batch(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any]
    ):
        result, note, _run = action_types

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            ctx.submit_grift(kit.doc(kit.note_node("beside"), kit.result_node("theirs", run_id=str(uuid.uuid7()))))

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        assert (job.status, job.results_written) == ("failed", 0)
        assert "run_stamp_refused" in job.failure and "not the submitting run's id" in job.failure
        assert not result.objects.exists() and not note.objects.exists()

    @pytest.mark.spec("req-tap-cares-action-writes-2")
    def test_a_persistent_node_is_written_unstamped_and_updated_by_its_natural_key(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any]
    ):
        _result, note, _run = action_types

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            ctx.submit_grift(kit.doc(kit.note_node("kept", action.config.settings["greeting"])))

        kit.BODIES["conf"] = body
        config = world.configure("conf", greeting="first")
        first = world.run(config)
        world.edit(config, settings={"greeting": "second"})
        second = world.run(config)
        assert (first.status, second.status) == ("complete", "complete"), (first.failure, second.failure)
        row = note.objects.get()
        assert (row.name, row.body) == ("kept", "second")
        # The first run created the note and the second updated it: one row written each (Q78a).
        assert not hasattr(row, "tap_run_id") and (first.results_written, second.results_written) == (1, 1)

    @pytest.mark.spec("req-tap-cares-action-context-2")
    def test_a_rejected_batch_raises_by_default_writes_nothing_and_fails_the_run(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any]
    ):
        result, note, _run = action_types
        raised: list[type] = []

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            try:
                ctx.submit_grift(kit.doc(kit.result_node("good"), kit.note_node("")))  # a note needs a name
            except GriftRejectedError as exc:
                raised.append(type(exc))
                raise

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        assert raised == [GriftRejectedError]
        assert (job.status, job.conclusion, job.results_written) == ("failed", "failed", 0)
        assert "GRIFT_BATCH_REJECTED" in codes(job, "error")
        assert not result.objects.exists() and not note.objects.exists()
        assert not Edge.objects.filter(edge_type="PRODUCED_BATCH", from_entity_id=job.entity_id).exists()

    @pytest.mark.spec("req-tap-cares-action-context-2")
    def test_a_caller_that_asks_for_the_result_owns_the_rejection(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any]
    ):
        errors: list[int] = []

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            errors.append(len(ctx.submit_grift(kit.doc(kit.note_node("")), on_rejection="return").errors))

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        assert errors[0] >= 1 and (job.status, job.conclusion) == ("complete", "complete")

    @pytest.mark.spec("req-tap-cares-action-writes-4")
    def test_a_first_batch_is_readable_while_the_run_runs_and_after_it_fails(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any]
    ):
        result, _note, _run = action_types
        seen: list[tuple[str, int]] = []

        def body(action: Any, ctx: Any) -> None:
            ctx.submit_grift(kit.doc(kit.result_node("first")))
            status = ActionJob.objects.get(entity_id=ctx.job_entity_id).status
            seen.append((status, result.objects.filter(tap_run_id=ctx.job_entity_id).count()))
            raise RuntimeError("failed after its first batch")

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        assert seen == [("running", 1)]
        assert (job.status, job.results_written) == ("failed", 1)
        assert list(result.objects.filter(tap_run_id=job.entity_id).values_list("name", flat=True)) == ["first"]
        # The batch that landed before the failure is still linked to the job.
        assert Edge.objects.filter(edge_type="PRODUCED_BATCH", from_entity_id=job.entity_id).count() == 1

    @pytest.mark.spec("req-tap-cares-action-writes-5")
    def test_a_write_carrying_a_stale_version_is_rejected_whole(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any]
    ):
        result, note, _run = action_types

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            node = kit.note_node("decided", "as read")
            ctx.submit_grift(kit.doc(node))
            read_version = note.objects.get(name="decided").entity.version
            node["node"]["body"] = "another writer got there first"
            ctx.submit_grift(kit.doc(node))
            # The decision was made from `read_version`; the row has moved on since.
            node["node"]["body"] = "a decision from stale state"
            node["entity"]["entity_expected_version"] = read_version
            ctx.submit_grift(kit.doc(node, kit.result_node("rides the same batch")))

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        assert (job.status, job.conclusion) == ("failed", "failed")
        assert "GRIFT_BATCH_REJECTED" in codes(job, "error") and "entity_version_conflict" in job.failure
        assert note.objects.get(name="decided").body == "another writer got there first"
        assert not result.objects.exists()


# ---------------------------------------------------------------------------
# The series (req-tap-cares-action-series)
# ---------------------------------------------------------------------------


@pytest.fixture
def previous(world: kit.ActionWorld) -> list[Any]:
    """Each run of `tested` appends the id `ctx.previous_run()` returned, or None."""
    found: list[Any] = []

    def body(action: Any, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        run = ctx.previous_run()
        found.append(run.entity_id if run is not None else None)

    kit.BODIES["tested"] = body
    return found


@pytest.mark.django_db
class TestSeries:
    @pytest.mark.spec("req-tap-cares-action-series-1")
    def test_the_previous_run_is_the_same_configurations_latest_complete_run(
        self, world: kit.ActionWorld, previous: list[Any]
    ):
        a, b = world.configure("tested", name="a", secret="main"), world.configure("tested", name="b", secret="main")
        a1, b1, a2, b2, a3 = (world.run(c) for c in (a, b, a, b, a))
        assert previous == [None, None, a1.entity_id, b1.entity_id, a2.entity_id]
        assert {a3.status, b2.status} == {"complete"}

    @pytest.mark.spec("req-tap-cares-action-series-2")
    def test_only_a_complete_full_run_is_a_previous_run(self, world: kit.ActionWorld, previous: list[Any]):
        from tap_cares.run_report import Scope

        config = world.configure("tested", secret="main")
        good = world.run(config)
        record = kit.BODIES["tested"]

        def fails(action: Any, ctx: Any) -> None:
            record(action, ctx)
            raise RuntimeError("boom")

        def partial(action: Any, ctx: Any) -> None:
            scope = Scope("period", "p")
            ctx.report.declare_scopes([scope])
            ctx.report.scope_done(scope, "partial", reason="scope_partial")

        def abandoned(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            run_lifecycle.abandon(ActionJob, ctx.job_entity_id, "deadline_exceeded", "test: past its deadline")

        outcomes = []
        for body in (fails, partial, abandoned):
            kit.BODIES["tested"] = body
            job = world.run(config)
            outcomes.append((job.status, job.conclusion))
        probe = world.run(config, self_test_only=True)
        assert outcomes == [("failed", "failed"), ("complete", "partial"), ("abandoned", "failed")]
        assert (probe.status, probe.conclusion) == ("complete", "complete")
        kit.BODIES["tested"] = record
        world.run(config)
        assert previous == [None, good.entity_id, good.entity_id]

    @pytest.mark.spec("req-tap-cares-action-series-3")
    def test_a_changed_secret_ref_starts_a_new_series_even_when_changed_back(
        self, world: kit.ActionWorld, previous: list[Any]
    ):
        config = world.configure("tested", secret="main")
        world.run(config)
        world.edit(config, secret_ref=f"{kit.SCOPE}:other")
        on_other = world.run(config)
        world.edit(config, name="renamed")  # an edit that keeps the envelope stays in the series
        world.run(config)
        world.edit(config, secret_ref=f"{kit.SCOPE}:main")
        back_on_main = world.run(config)
        world.run(config)
        assert previous == [None, None, on_other.entity_id, None, back_on_main.entity_id]

    @pytest.mark.spec("req-tap-cares-action-series-4")
    def test_a_run_in_flight_keeps_its_own_series_when_the_configuration_moves(
        self, world: kit.ActionWorld, previous: list[Any]
    ):
        ambient = get_caller_context()
        assert ambient is not None and ambient.user is not None
        admin = ambient.user
        config = world.configure("tested", secret="main")
        earlier = world.run(config)
        record = kit.BODIES["tested"]
        later: list[Any] = []

        def in_flight(action: Any, ctx: Any) -> None:
            # While this run is in flight, an operator points the configuration at another envelope
            # and a second run completes under it.
            kit.BODIES["tested"] = record
            with acting_as(admin):
                world.edit(config, secret_ref=f"{kit.SCOPE}:other")
                later.append(world.run(config))
            record(action, ctx)

        kit.BODIES["tested"] = in_flight
        first = world.run(config)
        assert (first.status, later[0].status, later[0].conclusion) == ("complete", "complete", "complete")
        assert later[0].secret_ref != first.secret_ref
        # earlier: None. The second run, under the new envelope: None. The run in flight: `earlier`.
        assert previous == [None, None, earlier.entity_id]


# ---------------------------------------------------------------------------
# The configuration's dimension stamp (req-tap-cares-runconfig-stamp-dimensions)
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestStampDimensions:
    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-2")
    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-6")
    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-11")
    def test_what_an_action_submits_is_stamped_recorded_and_reported(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any]
    ):
        from tap_cares.services import update_run_configuration
        from tap_cares.tests.fakes import diagnostics
        from tap_grid.dimension_names import declared
        from tap_grid.models import Entity
        from tap_grid.service_types import WriteOperation
        from tap_grid.services import write_batch

        created = write_batch(
            [
                WriteOperation(
                    verb="create_node",
                    type_slug="dimension",
                    payload={"name": "actionstamp.env", "usable_in_keys": False},
                    dimensions={"tap.graph": "web"},
                )
            ]
        )
        assert created.success, created.errors
        env = str(declared("actionstamp.env").id)
        sent = kit.result_node("sends its own")
        sent["entity"]["dimensions"] = {"actionstamp.env": "dev"}
        plain = kit.result_node("sends none")
        submitted: list[str] = []

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            # A note is named by a batch-local ref: it is written, so it is stamped like the rest.
            result = ctx.submit_grift(kit.doc(sent, plain, kit.note_node("by ref")))
            submitted.extend(str(b.batch_entity_id) for b in result.imported_batches)

        kit.BODIES["conf"] = body
        config = update_run_configuration(world.configure("conf").entity_id, stamp_dimensions={"actionstamp.env": "prod"})
        job = world.run(config)
        assert (job.status, job.conclusion) == ("complete", "complete"), job.failure
        for node in (sent, plain):
            stored = Entity.objects.get(pk=uuid.UUID(node["entity"]["entity_id"])).dimensions
            assert stored[env]["v"] == "prod"
        [note] = list(Entity.objects.filter(entity_type=kit.NOTE_TYPE, name="by ref"))
        assert note.dimensions[env]["v"] == "prod"
        [batch_id] = submitted
        recorded = Batch.objects.get(entity_id=batch_id).metadata["run_configuration"]
        assert recorded["stamp_dimensions"] == {env: "prod"}
        [entry] = [e for e in diagnostics(job, "warn") if e["message_code"] == "STAMP_OVERRODE_COMPONENT"]
        assert (entry["message_data"]["old"], entry["message_data"]["new"], entry["message_data"]["count"]) == (
            "dev",
            "prod",
            1,
        )
