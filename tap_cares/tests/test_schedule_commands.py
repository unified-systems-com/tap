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
# The one refusal a caller gets who may not learn whether a target exists (req-tap-cares-scheduler-command-4).
GENERIC = "refused: the caller may not make this change to this target, or the target does not exist"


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
    def test_a_schedule_made_with_the_command_starts_the_action_at_its_due_slot(self, world: kit.ActionWorld):
        """The operator's surface end to end: the command, then the scheduler's own tick.

        A test action, not the sample: the sample's own done-test is in
        tap_plugins/tests/test_sample_action.py and creates its schedule with this command.
        """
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
        with pytest.raises(CommandError) as refused:
            _create(config, _operator("cares.toggle_schedules", "cares.run_actions"))
        assert str(refused.value).startswith(GENERIC)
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
        """Told plainly only to one who may schedule every kind of target; see TestWhatARefusalTells."""
        absent = uuid.uuid7()
        operator = _operator("cares.manage_schedules", "cares.schedule_emitters")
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
        with pytest.raises(CommandError) as refused:
            _create(config, _operator("cares.manage_schedules", "cares.toggle_schedules"))
        assert str(refused.value).startswith(
            GENERIC
        ), "the same refusal a missing id gets, not one naming this target's gate"
        assert not Schedule.all_objects.exists()
        printed = _create(config, _operator("cares.schedule_emitters"))
        assert printed == f"schedule {_only_schedule().entity_id}: enabled ({EVERY_MINUTE})\n"

    @pytest.mark.spec("req-tap-cares-scheduler-command-3")
    def test_an_unknown_operator_is_an_error_and_writes_nothing(self, world: kit.ActionWorld):
        config = world.configure("conf")
        with pytest.raises(CommandError, match="no user"):
            _run("create_schedule", str(config.entity_id), "--name", "n", "--cron", EVERY_MINUTE, "--as", "nobody-here")
        assert not Schedule.all_objects.exists()


class TestWhoWroteAndWhoAsked:
    """The scheduler program actor writes; the batch says who asked (req-tap-cares-scheduler-command-5)."""

    @staticmethod
    def _batch_of(schedule: Any) -> Any:
        from tap_grid.models import Batch

        return Batch.objects.get(entity_id=schedule.entity.last_changed_batch_id)

    @pytest.mark.spec("req-tap-cares-scheduler-command-5")
    def test_each_verb_is_written_by_the_scheduler_actor_on_a_batch_naming_the_operator(self, world: kit.ActionWorld):
        from tap_auth.actors import SCHEDULER, get_builtin_actor

        scheduler = get_builtin_actor(SCHEDULER)
        creator = _operator("cares.manage_schedules")  # holds no grid.write: the write is not theirs to make
        toggler = _operator("cares.toggle_schedules")
        _create(world.configure("conf"), creator)
        schedule = _only_schedule()
        seen = []
        created = self._batch_of(schedule)
        seen.append(("create_schedule", creator, created))
        # The schedule and its target edge are one change, in the one batch.
        edge = Edge.objects.get(edge_type="SCHEDULED_TARGET", from_entity_id=schedule.entity_id)
        assert edge.entity.last_changed_batch_id == schedule.entity.last_changed_batch_id
        _run("disable_schedule", str(schedule.entity_id), "--as", toggler.username)
        seen.append(("disable_schedule", toggler, self._batch_of(_only_schedule())))
        _run("enable_schedule", str(schedule.entity_id), "--as", toggler.username)
        seen.append(("enable_schedule", toggler, self._batch_of(_only_schedule())))
        assert len({str(batch.entity_id) for _, _, batch in seen}) == 3, "each write has a batch of its own"
        for operation, operator, batch in seen:
            assert batch.actor_id == scheduler.pk and batch.actor_id != operator.pk, operation
            record = batch.metadata["schedule_write"]
            assert (record["operation"], record["requested_by"], record["requested_by_id"]) == (
                operation,
                operator.username,
                operator.pk,
            )
            assert record["at"] and f"Requested by {operator.username!r}" in batch.description, operation

    @pytest.mark.spec("req-tap-cares-scheduler-command-5")
    def test_a_caller_cannot_put_the_record_on_a_batch_of_its_own(self, world: kit.ActionWorld):
        from tap_grid.caller_context import CallerContext, get_caller_context
        from tap_grid.exceptions import ReservedBatchMetadataKeyError
        from tap_grid.service_types import WriteOperation
        from tap_grid.services import write_batch

        ambient = get_caller_context()
        assert ambient is not None
        forged = CallerContext(
            user=ambient.user,
            batch_name="forged",
            batch_description="claims an operator asked",
            batch_metadata={"schedule_write": {"operation": "create_schedule", "requested_by": "someone"}},
        )
        op = WriteOperation(verb="create_node", type_slug="grid_fixtures__constrained_source", payload={"name": "A"})
        with pytest.raises(ReservedBatchMetadataKeyError):
            write_batch([op], caller_context=forged)

    @pytest.mark.spec("req-tap-cares-scheduler-command-5")
    def test_the_service_called_in_process_records_its_authorized_caller_and_still_writes_as_the_scheduler(
        self, world: kit.ActionWorld
    ):
        """No command: the service's own callers keep the scheduler as the writer, and gain the record."""
        from tap_auth.actors import SCHEDULER, acting_as, get_builtin_actor
        from tap_cares.services import create_schedule

        operator = _operator("cares.manage_schedules")
        config = world.configure("conf")
        with acting_as(operator):
            schedule = create_schedule(name="in process", cron_expression=EVERY_MINUTE, run_configuration=config)
        batch = self._batch_of(schedule)
        assert batch.actor_id == get_builtin_actor(SCHEDULER).pk
        assert batch.metadata["schedule_write"]["requested_by"] == operator.username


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
        with pytest.raises(CommandError) as refused:
            _run(command, str(schedule.entity_id), "--as", operator.username)
        assert str(refused.value).startswith(GENERIC)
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
        toggler = _operator("cares.toggle_schedules", "cares.schedule_emitters")
        with pytest.raises(CommandError, match=f"no schedule has id {absent}"):
            _run("disable_schedule", str(absent), "--as", toggler.username)
        with pytest.raises(CommandError, match="is not an entity id"):
            _run("enable_schedule", "not-an-id", "--as", toggler.username)

    @pytest.mark.spec("req-tap-cares-scheduler-command-3")
    def test_an_emitters_schedule_needs_the_emitter_schedule_capability_to_toggle(self, emitters: EmitterWorld):
        config = emitters.configure("scripted", [{"send": "upload", "answer": "delivered", "status": 200}])
        _create(config, _operator("cares.schedule_emitters"))
        schedule = _only_schedule()
        with pytest.raises(CommandError) as refused:
            _run("disable_schedule", str(schedule.entity_id), "--as", _operator("cares.toggle_schedules").username)
        assert str(refused.value).startswith(GENERIC)
        assert _only_schedule().enabled is True
        # `_operator` names a user after its capabilities, so the holder made above is found again by name.
        holder = "rc-schedule_emitters"
        assert _run("disable_schedule", str(schedule.entity_id), "--as", holder) == (
            f"schedule {schedule.entity_id}: disabled ({EVERY_MINUTE})\n"
        )


# ---------------------------------------------------------------------------
# What a refusal tells the operator (req-tap-cares-scheduler-command-4)
# ---------------------------------------------------------------------------

DELIVERS = [{"send": "upload", "answer": "delivered", "status": 200}]


def _outcome(command: str, target: str, operator: Any) -> str:
    """What the operator sees: `ok`, or the error text with every id in it replaced."""
    extra = ("--name", f"probe {uuid.uuid4().hex[:6]}", "--cron", EVERY_MINUTE) if command == "create_schedule" else ()
    try:
        _run(command, target, *extra, "--as", operator.username)
    except CommandError as exc:
        return str(exc)
    return "ok"


@pytest.fixture
def targets(world: kit.ActionWorld, emitters: EmitterWorld) -> dict[str, dict[str, str]]:
    """Per command: a missing id, an action's target, an emitter's target and a malformed id."""
    from tap_cares.services import create_schedule

    action_config = world.configure("conf")
    emitter_config = emitters.configure("scripted", DELIVERS)
    action_schedule = create_schedule(name="an action's", cron_expression=EVERY_MINUTE, run_configuration=action_config)
    emitter_schedule = create_schedule(
        name="an emitter's", cron_expression=EVERY_MINUTE, run_configuration=emitter_config
    )
    configurations = {
        "missing": str(uuid.uuid7()),
        "ordinary": str(action_config.entity_id),
        "emitter": str(emitter_config.entity_id),
        "malformed": "not-an-id",
    }
    schedules = {
        "missing": str(uuid.uuid7()),
        "ordinary": str(action_schedule.entity_id),
        "emitter": str(emitter_schedule.entity_id),
        "malformed": "not-an-id",
    }
    return {"create_schedule": configurations, "enable_schedule": schedules, "disable_schedule": schedules}


@pytest.mark.spec("req-tap-cares-scheduler-command-4")
@pytest.mark.parametrize("command", ["create_schedule", "enable_schedule", "disable_schedule"])
class TestWhatARefusalTells:
    """Three callers who cannot read the grid, against four targets, for each command."""

    @staticmethod
    def _ordinary(command: str) -> str:
        return "cares.manage_schedules" if command == "create_schedule" else "cares.toggle_schedules"

    def test_a_caller_with_neither_grant_gets_one_refusal_for_every_target(
        self, targets: dict[str, dict[str, str]], command: str
    ):
        operator = _operator("cares.run_actions")
        seen = {name: _outcome(command, target, operator) for name, target in targets[command].items()}
        assert seen["missing"] == seen["ordinary"] == seen["emitter"], seen
        assert seen["missing"].startswith(GENERIC), seen
        # The one refusal names both capabilities, whatever the target is, and no id.
        assert "cares.schedule_emitters" in seen["missing"] and self._ordinary(command) in seen["missing"]
        ids = [target for target in targets[command].values() if target != "not-an-id"]
        assert not any(target in text for text in seen.values() for target in ids), "no id is echoed"
        assert "is not an entity id" in seen["malformed"], "the operator's own malformed input says nothing of the grid"

    def test_a_caller_with_the_ordinary_grant_cannot_tell_an_emitters_target_from_a_missing_one(
        self, targets: dict[str, dict[str, str]], command: str
    ):
        operator = _operator(self._ordinary(command))
        seen = {name: _outcome(command, target, operator) for name, target in targets[command].items()}
        assert seen["ordinary"] == "ok", seen
        assert seen["missing"] == seen["emitter"], seen
        assert seen["missing"].startswith(GENERIC), seen
        assert "is not an entity id" in seen["malformed"]

    def test_a_caller_with_the_emitter_grant_alone_cannot_tell_an_ordinary_target_from_a_missing_one(
        self, targets: dict[str, dict[str, str]], command: str
    ):
        operator = _operator("cares.schedule_emitters")
        seen = {name: _outcome(command, target, operator) for name, target in targets[command].items()}
        assert seen["emitter"] == "ok", seen
        assert seen["missing"] == seen["ordinary"], seen
        assert seen["missing"].startswith(GENERIC), seen

    def test_a_caller_with_both_grants_is_told_a_target_does_not_exist(
        self, targets: dict[str, dict[str, str]], command: str
    ):
        """Every target that exists is one this caller may change, so "no such" tells them nothing more."""
        operator = _operator(self._ordinary(command), "cares.schedule_emitters")
        seen = {name: _outcome(command, target, operator) for name, target in targets[command].items()}
        assert (seen["ordinary"], seen["emitter"]) == ("ok", "ok"), seen
        what = "run configuration" if command == "create_schedule" else "schedule"
        assert seen["missing"] == f"no {what} has id {targets[command]['missing']}"
        assert "is not an entity id" in seen["malformed"]

    def test_a_caller_who_may_read_the_grid_is_told_which_capability_a_target_needs(
        self, targets: dict[str, dict[str, str]], command: str
    ):
        """`grid.read` already shows every schedule and configuration, so the precise answer tells nothing new."""
        operator = _operator("grid.read")
        seen = {name: _outcome(command, target, operator) for name, target in targets[command].items()}
        assert seen["ordinary"].startswith("refused") and self._ordinary(command) in seen["ordinary"], seen
        assert seen["emitter"].startswith("refused") and "cares.schedule_emitters" in seen["emitter"], seen
        assert "cares.schedule_emitters" not in seen["ordinary"]
        what = "run configuration" if command == "create_schedule" else "schedule"
        assert seen["missing"] == f"no {what} has id {targets[command]['missing']}"

    def test_everything_the_command_emits_is_the_same_whatever_the_target(
        self,
        targets: dict[str, dict[str, str]],
        command: str,
        capfd: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ):
        """What an operator's terminal receives, byte for byte, and every log record.

        The command is run as `manage.py` runs it (`BaseCommand.run_from_argv`): it writes to the
        process's own standard output and standard error, renders its `CommandError` itself and
        exits with a status. Those two streams are read at the file descriptors; a clock at the
        head of a log line, were one written there, is replaced before comparing. Log records
        are collected from every logger, at every level TAP's logging configuration emits at
        (SQL statements are not among them: `django.db.backends` is at WARNING unless the
        process's environment says otherwise), and compared too: on a real console they are
        the lines the console handler adds to standard error.

        A caller with neither capability and a caller with the ordinary one alone each get the
        same bytes, the same exit status and the same records for a missing id, an ordinary
        target and an emitter's, wherever they are refused.
        """
        import logging
        import re

        from django.core import management
        from django.db import connections

        # `run_from_argv` closes every database connection on its way out, as a process about to
        # exit should; inside a test that would end the test's own transaction.
        monkeypatch.setattr(connections, "close_all", lambda: None)
        clock = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{4} ", re.MULTILINE)
        records: list[tuple[str, int, str, str]] = []

        class Everything(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                data = getattr(record, "message_data", None)
                records.append((record.name, record.levelno, record.getMessage(), repr(data)))

        capture = Everything(level=logging.NOTSET)
        # The root, and every logger that does not propagate to it (TAP's own do not), so each
        # record is seen exactly once. Levels are left as the configuration set them.
        named = [entry for entry in list(logging.root.manager.loggerDict.values()) if isinstance(entry, logging.Logger)]
        loggers = [logging.root, *(logger for logger in named if not logger.propagate)]
        for logger in loggers:
            logger.addHandler(capture)

        def emitted(target: str, operator: Any) -> tuple[int, str, str, list[tuple[str, int, str, str]]]:
            extra = ("--name", "probe", "--cron", EVERY_MINUTE) if command == "create_schedule" else ()
            # `--skip-checks` is the CLI's own flag: the system checks judge the deployment's
            # settings, which the test runner changes, and say nothing about the command.
            argv = ["manage.py", command, target, *extra, "--as", operator.username, "--skip-checks"]
            records.clear()
            capfd.readouterr()
            with pytest.raises(SystemExit) as exited:
                management.load_command_class("tap_cares", command).run_from_argv(argv)
            out, err = capfd.readouterr()
            return int(exited.value.code or 0), out, clock.sub("<clock> ", err), list(records)

        try:
            neither = _operator("cares.run_actions")
            ordinary = _operator(self._ordinary(command))
            given = targets[command]
            for_neither = {name: emitted(given[name], neither) for name in ("missing", "ordinary", "emitter")}
            for_ordinary = {name: emitted(given[name], ordinary) for name in ("missing", "emitter")}
        finally:
            for logger in loggers:
                logger.removeHandler(capture)

        assert for_neither["missing"] == for_neither["ordinary"] == for_neither["emitter"], for_neither
        assert for_ordinary["missing"] == for_ordinary["emitter"], for_ordinary
        status, out, err, logged = for_neither["missing"]
        assert status == 1 and out == ""
        # Standard error is the rendered error, one line. The denial is a log record: under the
        # test runner the console handler does not write to this process's standard error, so the
        # line an operator's terminal would also show is held to account as the record below.
        assert err.startswith(f"CommandError: {GENERIC}") and err.count("\n") == 1, err
        denials = [message for name, _level, message, _data in logged if name == "tap_auth.policy"]
        assert len(denials) == 1 and "schedule_target_refused" in denials[0]
        everything = repr(for_neither) + repr(for_ordinary)
        assert not any(target in everything for target in given.values() if target != "not-an-id"), "no id anywhere"
