"""The surfaces that know a collector and an emitter also know an action.

Spec: tap_cares/specs/spec-tap-cares-action.md (req-tap-cares-action-surfaces-1, -3).

- `manage.py run_action`, the command (-1);
- the run inspection read, `tap_cares.services.run_inspect.inspect_runs`, by run, by job and by
  configuration, and the gated status feed the run pages draw from (-3).

The inspection read returns a run's status, conclusion, pinned configuration revision and sealed
report (the revision since 2026-12-05, req-tap-ai-run-inspect-5); the status feed's rows carry the
same. The agent tool over the same read is tested in `tap_ai/tests/test_tools.py`.
"""

from __future__ import annotations

import io
import uuid
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from tap_cares.models import ActionJob, CollectionJob, EmissionJob, RunConfiguration
from tap_cares.run_report import Scope
from tap_cares.runs import open_run
from tap_cares.services.run_configuration_status import runs_of_configuration
from tap_cares.services.run_inspect import inspect_runs
from tap_cares.tests import action_kit as kit
from tap_cares.tests.run_inspect_kit import TRANSACTIONAL
from tap_cares.tests.test_run_configuration_model import _operator
from tap_grid.exceptions import ServiceNotFoundError

pytestmark = pytest.mark.django_db(databases=["default", "search_readonly"])


def _jobs() -> list[Any]:
    return list(ActionJob.objects.all())


def _command(*args: str) -> str:
    out = io.StringIO()
    call_command("run_action", *args, stdout=out)
    return out.getvalue()


# ---------------------------------------------------------------------------
# manage.py run_action (req-tap-cares-action-surfaces-1)
# ---------------------------------------------------------------------------


class TestCommand:
    @pytest.mark.spec("req-tap-cares-action-surfaces-1")
    def test_it_opens_one_manual_run_as_the_named_operator_and_prints_the_job(self, world: kit.ActionWorld):
        config = world.configure("conf")
        user = _operator("cares.run_actions")
        printed = _command(world.key("conf"), "--configuration", str(config.entity_id), "--as", user.username)
        [job] = _jobs()
        assert (job.manual_run, job.manual_run_source, job.requested_by) == (True, "shell", user.pk)
        assert (job.run_configuration_id, job.run_mode) == (config.entity_id, "full")
        assert kit.ACTED == [str(job.entity_id)]
        assert printed == f"action {job.entity_id}: complete, conclusion complete\n"

    @pytest.mark.spec("req-tap-cares-action-surfaces-1")
    def test_an_operator_without_the_capability_is_refused_and_nothing_is_written(self, world: kit.ActionWorld):
        config = world.configure("conf")
        user = _operator("cares.run_emitters")  # another kind's run capability is not this one
        with pytest.raises(CommandError, match="refused"):
            _command(world.key("conf"), "--configuration", str(config.entity_id), "--as", user.username)
        assert not ActionJob.all_objects.exists() and kit.CONSTRUCTED == []

    def test_the_only_configuration_is_used_when_none_is_named_and_two_need_naming(self, world: kit.ActionWorld):
        config = world.configure("conf")
        user = _operator("cares.run_actions")
        _command(world.key("conf"), "--as", user.username)
        [job] = _jobs()
        assert job.run_configuration_id == config.entity_id
        world.configure("conf")
        with pytest.raises(CommandError):
            _command(world.key("conf"), "--as", user.username)
        assert ActionJob.all_objects.count() == 1

    def test_a_failed_run_prints_its_conclusion_and_reason(self, world: kit.ActionWorld):
        def body(action: Any, ctx: Any) -> None:
            return None  # declares nothing about its scopes

        kit.BODIES["conf"] = body
        world.configure("conf")
        printed = _command(world.key("conf"), "--as", _operator("cares.run_actions").username)
        [job] = _jobs()
        assert printed == f"action {job.entity_id}: failed, conclusion failed (scopes_undeclared)\n"

    def test_self_test_only_runs_the_self_test_and_no_act(self, world: kit.ActionWorld):
        config = world.configure("tested", secret="main")
        user = _operator("cares.run_actions")
        printed = _command(
            world.key("tested"), "--configuration", str(config.entity_id), "--self-test-only", "--as", user.username
        )
        [job] = _jobs()
        assert (job.run_mode, job.manual_run, job.requested_by) == ("self_test_only", True, user.pk)
        assert kit.SELF_TESTED == [str(job.entity_id)] and kit.ACTED == []
        assert printed == f"action {job.entity_id}: self-test ready; complete\n"

    def test_self_test_only_is_refused_for_an_action_with_no_self_test(self, world: kit.ActionWorld):
        world.configure("conf")
        with pytest.raises(CommandError, match="NO_SELF_TEST"):
            _command(world.key("conf"), "--self-test-only", "--as", _operator("cares.run_actions").username)
        assert not ActionJob.all_objects.exists()

    def test_a_start_at_the_overlap_limit_prints_the_refusal_and_the_blocking_run(self, world: kit.ActionWorld):
        config = world.configure("conf")
        held = world.hold(config)
        printed = _command(world.key("conf"), "--as", _operator("cares.run_actions").username)
        refused = ActionJob.objects.exclude(entity_id=held.entity_id).get()
        assert printed == (
            f"action {refused.entity_id}: failed, not started (overlap_refused); blocked by {held.entity_id}\n"
        )
        assert kit.CONSTRUCTED == []

    def test_an_unknown_key_or_operator_is_an_error_and_starts_nothing(self, world: kit.ActionWorld):
        user = _operator("cares.run_actions")
        with pytest.raises(CommandError, match="no Action node carries action_registry"):
            _command(f"{kit.SCOPE}:absent", "--as", user.username)
        with pytest.raises(CommandError, match="no user"):
            _command(world.key("conf"), "--as", "nobody-by-this-name")
        # A collector's or an emitter's key is not an action's: the command reads Action nodes only.
        with pytest.raises(CommandError, match="no Action node carries action_registry"):
            _command("validation_sample:sample_emitter", "--as", user.username)
        assert not ActionJob.all_objects.exists()


# ---------------------------------------------------------------------------
# Run inspection and the status feed (req-tap-cares-action-surfaces-3)
# ---------------------------------------------------------------------------


def _declare_one_scope(action: Any, ctx: Any) -> None:
    scope = Scope("grid", "all")
    ctx.report.declare_scopes([scope])
    ctx.report.scope_done(scope, "complete")


class TestInspection:
    @pytest.mark.spec("req-tap-cares-action-surfaces-3")
    def test_by_run_returns_an_action_runs_status_conclusion_and_stored_report(self, world: kit.ActionWorld):
        def body(action: Any, ctx: Any) -> None:
            raise RuntimeError("the work could not be done")

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        [run] = inspect_runs(run_id=job.entity_id)
        assert (run.run_id, run.run_type, run.owner_job_id) == (job.entity_id, "action_job", job.entity_id)
        assert (run.status, run.conclusion, run.conclusion_reason) == ("failed", "failed", job.conclusion_reason)
        assert run.conclusion_reason
        stored = ActionJob.objects.get(entity_id=job.entity_id).report
        assert run.report == stored and stored["schema_version"]
        assert (run.started_at, run.finished_at) == (job.started_at, job.finished_at)

    @TRANSACTIONAL
    @pytest.mark.spec("req-tap-cares-action-surfaces-3")
    def test_by_run_returns_the_nodes_the_action_run_minted(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any]
    ):
        result_type, _note, _plugin_run = action_types

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            ctx.submit_grift(kit.doc(kit.result_node("first"), kit.result_node("second"), kit.note_node("kept")))

        kit.BODIES["conf"] = body
        config = world.configure("conf")
        job, other = world.run(config), world.run(config)
        assert (job.status, job.conclusion) == ("complete", "complete"), job.failure
        [run] = inspect_runs(run_id=job.entity_id)
        assert run.minted_by_type == {kit.RESULT_TYPE: 2}  # the persistent note carries no tap_run_id
        mine = {str(r.entity_id) for r in result_type.objects.filter(tap_run_id=job.entity_id)}
        assert len(mine) == 2 and {n["entity_id"] for n in run.minted} == mine
        assert inspect_runs(run_id=other.entity_id)[0].minted_by_type == {kit.RESULT_TYPE: 2}

    @TRANSACTIONAL
    @pytest.mark.spec("req-tap-cares-action-surfaces-3")
    def test_by_job_returns_the_action_job_then_the_plugin_runs_it_owns(
        self, world: kit.ActionWorld, action_types: tuple[Any, Any, Any]
    ):
        _result, _note, plugin_run = action_types
        opened: list[uuid.UUID] = []

        def body(action: Any, ctx: Any) -> None:
            ctx.report.declare_no_scopes()
            with open_run(plugin_run, owner_job_id=ctx.job_entity_id, name="inner") as inner:
                inner.report.declare_no_scopes()
                opened.append(inner.run_id)

        kit.BODIES["conf"] = body
        job = world.run(world.configure("conf"))
        runs = inspect_runs(job_id=job.entity_id)
        assert [(r.run_id, r.run_type) for r in runs] == [
            (job.entity_id, "action_job"),
            (opened[0], kit.PLUGIN_RUN_TYPE),
        ]
        assert [r.owner_job_id for r in runs] == [job.entity_id, job.entity_id]

    @pytest.mark.spec("req-tap-cares-action-surfaces-3")
    def test_by_configuration_returns_its_action_runs_newest_first(self, world: kit.ActionWorld):
        kit.BODIES["conf"] = _declare_one_scope
        config, other = world.configure("conf"), world.configure("conf")
        first, second, third = world.run(config), world.run(config), world.run(config)
        world.run(other)  # another configuration's run: never selected
        runs = inspect_runs(run_configuration_id=config.entity_id, count=2)
        assert [r.run_id for r in runs] == [third.entity_id, second.entity_id]
        assert {r.run_type for r in runs} == {"action_job"}
        assert [(r.status, r.conclusion) for r in runs] == [("complete", "complete")] * 2
        assert [r["status"] for r in runs[0].report["scopes"]] == ["complete"]
        assert first.entity_id not in {r.run_id for r in runs}

    @pytest.mark.spec("req-tap-cares-action-surfaces-3")
    @pytest.mark.spec("req-tap-ai-run-inspect-5")
    def test_it_returns_the_configuration_revision_each_action_run_pinned(self, world: kit.ActionWorld):
        """By run, by job and by configuration: the revision is the job's own, before and after an edit."""
        kit.BODIES["conf"] = _declare_one_scope
        config = world.configure("conf")
        before = world.run(config)
        world.edit(config, settings={"greeting": "good day"})
        after = world.run(config)
        history = RunConfiguration.history.model.objects.filter(entity_id=config.entity_id).order_by("history_id")
        first_revision, latest_revision = history[0].history_id, history.last().history_id
        assert first_revision != latest_revision
        [old] = inspect_runs(run_id=before.entity_id)
        [new] = inspect_runs(job_id=after.entity_id)
        assert (old.run_configuration_history_id, old.run_configuration_version) == (first_revision, 1)
        assert (new.run_configuration_history_id, new.run_configuration_version) == (latest_revision, 2)
        listed = inspect_runs(run_configuration_id=config.entity_id, count=2)
        assert [(r.run_id, r.run_configuration_history_id, r.run_configuration_version) for r in listed] == [
            (after.entity_id, latest_revision, 2),
            (before.entity_id, first_revision, 1),
        ]

    @pytest.mark.spec("req-tap-ai-run-inspect-5")
    def test_an_action_job_refused_at_admission_reads_a_null_revision(self, world: kit.ActionWorld):
        config = world.configure("conf")
        held = world.hold(config)
        world.run(config)
        refused: Any = ActionJob.objects.exclude(entity_id=held.entity_id).get()
        assert refused.refusal_reason == "overlap_refused"
        [run] = inspect_runs(run_id=refused.entity_id)
        assert (run.run_configuration_history_id, run.run_configuration_version) == (None, None)

    def test_a_job_id_that_is_no_job_of_any_kind_is_refused(self, world: kit.ActionWorld):
        absent = uuid.uuid4()
        assert not CollectionJob.objects.filter(entity_id=absent).exists()
        assert not EmissionJob.objects.filter(entity_id=absent).exists()
        with pytest.raises(ServiceNotFoundError, match="no collection, emission, action or reception job has id"):
            inspect_runs(job_id=absent)
        # A configuration is a node, and not a job of any kind: it is not read as one.
        config = world.configure("conf")
        with pytest.raises(ServiceNotFoundError, match="no collection, emission, action or reception job has id"):
            inspect_runs(job_id=config.entity_id)


class TestStatusFeed:
    @pytest.mark.spec("req-tap-cares-action-surfaces-3")
    def test_the_feed_returns_an_action_run_with_its_revision_status_conclusion_and_report(
        self, world: kit.ActionWorld
    ):
        """The gated read the run pages call: each row is the `ActionJob`, with the revision it pinned."""
        kit.BODIES["conf"] = _declare_one_scope
        config = world.configure("conf")
        before = world.run(config)
        world.edit(config, settings={"greeting": "good day"})
        after = world.run(config)
        history = RunConfiguration.history.model.objects.filter(entity_id=config.entity_id).order_by("history_id")
        first_revision, latest_revision = history[0].history_id, history.last().history_id
        rows = list(runs_of_configuration(config))
        assert [type(r) for r in rows] == [ActionJob, ActionJob]
        assert [r.entity_id for r in rows] == [after.entity_id, before.entity_id]
        newest, oldest = rows
        assert (newest.status, newest.conclusion) == ("complete", "complete")
        assert newest.report == ActionJob.objects.get(entity_id=after.entity_id).report and newest.report["scopes"]
        assert (oldest.run_configuration_history_id, oldest.run_configuration_version) == (first_revision, 1)
        assert (newest.run_configuration_history_id, newest.run_configuration_version) == (latest_revision, 2)
        assert first_revision != latest_revision
