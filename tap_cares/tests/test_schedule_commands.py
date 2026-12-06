"""`manage.py create_schedule`, `enable_schedule` and `disable_schedule` (req-tap-cares-scheduler-command).

Spec: tap_cares/specs/spec-tap-cares-scheduler.md. The commands call the schedule services as the
named operator and add no rule of their own; each test below says which service gate it shows
through the command.
"""

from __future__ import annotations

import io
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from tap_cares.models import ActionJob, Schedule
from tap_cares.tests import action_kit as kit
from tap_cares.tests.emitter_kit import EmitterWorld, emitter_world
from tap_cares.tests.test_run_configuration_model import _operator
from tap_grid.models import Edge

pytestmark = pytest.mark.django_db

EVERY_MINUTE = "* * * * *"


@pytest.fixture
def emitters() -> Iterator[EmitterWorld]:
    with emitter_world() as handle:
        yield handle


def _run(command: str, *args: str) -> str:
    out = io.StringIO()
    call_command(command, *args, stdout=out)
    return out.getvalue()


def _create(config: Any, operator: Any, *extra: str, cron: str = EVERY_MINUTE, name: str = "nightly") -> str:
    return _run(
        "create_schedule", str(config.entity_id), "--name", name, "--cron", cron, "--as", operator.username, *extra
    )


def _only_schedule() -> Any:
    [schedule] = list(Schedule.objects.all())
    return schedule


class TestCreate:
    @pytest.mark.spec("req-tap-cares-scheduler-command-1")
    def test_it_creates_an_enabled_schedule_targeting_the_configuration_and_prints_its_id_and_state(
        self, world: kit.ActionWorld
    ):
        config = world.configure("conf")
        printed = _create(config, _operator("cares.manage_schedules"))
        schedule = _only_schedule()
        assert printed == f"schedule {schedule.entity_id}: enabled ({EVERY_MINUTE})\n"
        # Only what was given was passed: the service's own defaults stand for the rest.
        assert (schedule.name, schedule.description, schedule.enabled, schedule.max_active_runs) == (
            "nightly",
            "",
            True,
            1,
        )
        target = Edge.objects.get(edge_type="SCHEDULED_TARGET", from_entity_id=schedule.entity_id)
        assert target.to_entity_id == config.entity_id

    @pytest.mark.spec("req-tap-cares-scheduler-command-1")
    def test_every_option_given_reaches_the_service(self, world: kit.ActionWorld):
        config = world.configure("conf")
        printed = _create(
            config,
            _operator("cares.manage_schedules"),
            "--description",
            "the sample, hourly",
            "--disabled",
            "--max-active-runs",
            "3",
            cron="0 * * * *",
        )
        schedule = _only_schedule()
        assert printed == f"schedule {schedule.entity_id}: disabled (0 * * * *)\n"
        assert (schedule.description, schedule.enabled, schedule.max_active_runs, schedule.cron_expression) == (
            "the sample, hourly",
            False,
            3,
            "0 * * * *",
        )

    @pytest.mark.spec("req-tap-cares-scheduler-command-1")
    @pytest.mark.spec("req-tap-cares-action-sample-1")
    def test_a_schedule_made_with_the_command_starts_the_action_at_its_due_slot(self, world: kit.ActionWorld):
        """The operator's surface end to end: the command, then the scheduler's own tick."""
        from datetime import UTC, datetime, timedelta

        from tap_auth.actors import SCHEDULER, acting_as, get_builtin_actor
        from tap_cares.services import evaluate_tick

        config = world.configure("conf")
        _create(config, _operator("cares.manage_schedules"))
        with acting_as(get_builtin_actor(SCHEDULER)):
            evaluate_tick(now=datetime.now(UTC).replace(second=0, microsecond=0) + timedelta(minutes=1))
        job: Any = ActionJob.objects.get()
        assert (job.status, job.manual_run, job.run_configuration_id) == ("complete", False, config.entity_id)
        assert Edge.objects.filter(edge_type="TRIGGERED_ACTION", to_entity_id=job.entity_id).exists()

    @pytest.mark.spec("req-tap-cares-scheduler-command-3")
    def test_an_operator_without_the_capability_is_refused_and_nothing_is_written(self, world: kit.ActionWorld):
        config = world.configure("conf")
        with pytest.raises(CommandError, match="refused") as refused:
            _create(config, _operator("cares.toggle_schedules", "cares.run_actions"))
        assert "cares.manage_schedules" in str(refused.value)
        assert not Schedule.all_objects.exists()

    @pytest.mark.spec("req-tap-cares-scheduler-command-4")
    def test_an_unauthorized_operator_learns_nothing_about_whether_the_configuration_exists(
        self, world: kit.ActionWorld
    ):
        """The same refusal, word for word but for nothing, for a configuration that exists and one that does not."""
        real = world.configure("conf")
        absent = uuid.uuid7()
        operator = _operator("cares.run_actions")
        messages = []
        for configuration_id in (real.entity_id, absent):
            with pytest.raises(CommandError) as refused:
                _run(
                    "create_schedule",
                    str(configuration_id),
                    "--name",
                    "probe",
                    "--cron",
                    EVERY_MINUTE,
                    "--as",
                    operator.username,
                )
            messages.append(str(refused.value))
        assert messages[0] == messages[1] and messages[0].startswith("refused")
        assert str(real.entity_id) not in messages[0] and str(absent) not in messages[1]
        assert not Schedule.all_objects.exists()

    @pytest.mark.spec("req-tap-cares-scheduler-command-3")
    def test_an_unknown_configuration_is_an_error_for_an_operator_who_may_schedule(self, world: kit.ActionWorld):
        absent = uuid.uuid7()
        operator = _operator("cares.manage_schedules")
        with pytest.raises(CommandError, match=f"no run configuration has id {absent}"):
            _run("create_schedule", str(absent), "--name", "n", "--cron", EVERY_MINUTE, "--as", operator.username)
        with pytest.raises(CommandError, match="is not an entity id"):
            _run("create_schedule", "not-an-id", "--name", "n", "--cron", EVERY_MINUTE, "--as", operator.username)
        assert not Schedule.all_objects.exists()

    @pytest.mark.spec("req-tap-cares-scheduler-command-3")
    def test_a_bad_cron_expression_is_the_services_refusal_and_nothing_is_written(self, world: kit.ActionWorld):
        config = world.configure("conf")
        with pytest.raises(CommandError, match="create_schedule failed") as refused:
            _create(config, _operator("cares.manage_schedules"), cron="every now and then")
        assert "cron" in str(refused.value).lower()
        assert not Schedule.all_objects.exists()

    @pytest.mark.spec("req-tap-cares-scheduler-command-3")
    def test_an_emitters_configuration_needs_the_emitter_schedule_capability(self, emitters: EmitterWorld):
        config = emitters.configure("scripted", [{"send": "upload", "answer": "delivered", "status": 200}])
        with pytest.raises(CommandError, match="refused") as refused:
            _create(config, _operator("cares.manage_schedules", "cares.toggle_schedules"))
        assert "cares.schedule_emitters" in str(refused.value)
        assert not Schedule.all_objects.exists()
        printed = _create(config, _operator("cares.schedule_emitters"))
        assert printed == f"schedule {_only_schedule().entity_id}: enabled ({EVERY_MINUTE})\n"

    @pytest.mark.spec("req-tap-cares-scheduler-command-3")
    def test_an_unknown_operator_is_an_error_and_writes_nothing(self, world: kit.ActionWorld):
        config = world.configure("conf")
        with pytest.raises(CommandError, match="no user"):
            _run("create_schedule", str(config.entity_id), "--name", "n", "--cron", EVERY_MINUTE, "--as", "nobody-here")
        assert not Schedule.all_objects.exists()


class TestToggle:
    @pytest.mark.spec("req-tap-cares-scheduler-command-2")
    def test_disable_then_enable_set_the_flag_and_print_the_state(self, world: kit.ActionWorld):
        _create(world.configure("conf"), _operator("cares.manage_schedules"))
        schedule = _only_schedule()
        toggler = _operator("cares.toggle_schedules")
        assert _run("disable_schedule", str(schedule.entity_id), "--as", toggler.username) == (
            f"schedule {schedule.entity_id}: disabled ({EVERY_MINUTE})\n"
        )
        assert _only_schedule().enabled is False
        assert _run("enable_schedule", str(schedule.entity_id), "--as", toggler.username) == (
            f"schedule {schedule.entity_id}: enabled ({EVERY_MINUTE})\n"
        )
        assert _only_schedule().enabled is True

    @pytest.mark.spec("req-tap-cares-scheduler-command-2")
    def test_a_disabled_schedule_starts_nothing(self, world: kit.ActionWorld):
        from datetime import UTC, datetime, timedelta

        from tap_auth.actors import SCHEDULER, acting_as, get_builtin_actor
        from tap_cares.services import evaluate_tick

        _create(world.configure("conf"), _operator("cares.manage_schedules"))
        schedule = _only_schedule()
        _run("disable_schedule", str(schedule.entity_id), "--as", _operator("cares.toggle_schedules").username)
        with acting_as(get_builtin_actor(SCHEDULER)):
            evaluate_tick(now=datetime.now(UTC).replace(second=0, microsecond=0) + timedelta(minutes=1))
        assert not ActionJob.all_objects.exists()

    @pytest.mark.spec("req-tap-cares-scheduler-command-3")
    @pytest.mark.parametrize("command", ["enable_schedule", "disable_schedule"])
    def test_an_operator_without_the_capability_is_refused_and_the_flag_is_unchanged(
        self, world: kit.ActionWorld, command: str
    ):
        _create(world.configure("conf"), _operator("cares.manage_schedules"))
        schedule = _only_schedule()
        operator = _operator("cares.run_actions")
        with pytest.raises(CommandError, match="refused") as refused:
            _run(command, str(schedule.entity_id), "--as", operator.username)
        assert "cares.toggle_schedules" in str(refused.value)
        assert _only_schedule().enabled is True

    @pytest.mark.spec("req-tap-cares-scheduler-command-4")
    @pytest.mark.parametrize("command", ["enable_schedule", "disable_schedule"])
    def test_an_unauthorized_operator_learns_nothing_about_whether_the_schedule_exists(
        self, world: kit.ActionWorld, command: str
    ):
        _create(world.configure("conf"), _operator("cares.manage_schedules"))
        schedule = _only_schedule()
        operator = _operator("cares.configure")
        messages = []
        for schedule_id in (schedule.entity_id, uuid.uuid7()):
            with pytest.raises(CommandError) as refused:
                _run(command, str(schedule_id), "--as", operator.username)
            messages.append(str(refused.value))
        assert messages[0] == messages[1] and messages[0].startswith("refused")

    @pytest.mark.spec("req-tap-cares-scheduler-command-3")
    def test_an_unknown_schedule_is_an_error_for_an_operator_who_may_toggle(self, world: kit.ActionWorld):
        absent = uuid.uuid7()
        toggler = _operator("cares.toggle_schedules")
        with pytest.raises(CommandError, match=f"no schedule has id {absent}"):
            _run("disable_schedule", str(absent), "--as", toggler.username)
        with pytest.raises(CommandError, match="is not an entity id"):
            _run("enable_schedule", "not-an-id", "--as", toggler.username)

    @pytest.mark.spec("req-tap-cares-scheduler-command-3")
    def test_an_emitters_schedule_needs_the_emitter_schedule_capability_to_toggle(self, emitters: EmitterWorld):
        config = emitters.configure("scripted", [{"send": "upload", "answer": "delivered", "status": 200}])
        _create(config, _operator("cares.schedule_emitters"))
        schedule = _only_schedule()
        with pytest.raises(CommandError, match="refused") as refused:
            _run("disable_schedule", str(schedule.entity_id), "--as", _operator("cares.toggle_schedules").username)
        assert "cares.schedule_emitters" in str(refused.value)
        assert _only_schedule().enabled is True
        # `_operator` names a user after its capabilities, so the holder made above is found again by name.
        holder = "rc-schedule_emitters"
        assert _run("disable_schedule", str(schedule.entity_id), "--as", holder) == (
            f"schedule {schedule.entity_id}: disabled ({EVERY_MINUTE})\n"
        )
