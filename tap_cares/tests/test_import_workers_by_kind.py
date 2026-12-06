"""Import workers are judged only where they are counted: collection runs (Issue# 1748 - tap).

`held_import_workers` counts live collection runs, and only a collection run's start judges
again (req-tap-cares-collector-parallel rule 20). An emitter's or an action's run is in neither,
so a configuration of one that declares import workers is refused by name: when it is written,
and at kickoff for a row stored some other way. One test per kind per place.

At kickoff the refusal comes before every overlap rule: a configuration that would also overlap a
live run is rejected with nothing written, not recorded as a job refused at its limit
(Codex on PR# 1752 - tap).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

import pytest

from tap_cares import run_record
from tap_cares.models import ActionJob, EmissionJob, RunConfiguration
from tap_cares.services import create_run_configuration
from tap_cares.services.run_configuration import RunConfigurationRefused
from tap_cares.tests import action_kit, emitter_kit

pytestmark = pytest.mark.django_db(transaction=True)


def _store_import_workers(config_id: Any, workers: int | None) -> None:
    """Put `import_workers` on a stored row past validation, as no service would."""
    # The base manager's queryset update: one statement on the typed row, no `save()` and so no
    # `validate`.
    changed = RunConfiguration._base_manager.filter(entity_id=config_id).update(import_workers=workers)
    assert changed == 1, f"run configuration {config_id} is not stored"


def _hold_emission(config: Any) -> EmissionJob:
    """A `running` EmissionJob of `config` whose task never starts: it holds the slot.

    Opened as `run_emission` opens one (the one opener, its own owner), with no task enqueued, as
    `action_kit.ActionWorld.hold` does for an action.
    """
    from tap_auth.actors import EMITTER, acting_as, get_builtin_actor
    from tap_cares.runs import SELF, open_run

    actor = get_builtin_actor(EMITTER)
    with acting_as(actor, batch_name="held emission job", batch_description="A job holding its slot."):
        run = open_run(
            EmissionJob,
            owner_job_id=SELF,
            name="held",
            enqueued_at=datetime.now(UTC).isoformat(),
            dry_run=True,
            dry_run_reason="requested",
            run_mode="full",
            run_configuration_id=str(config.entity_id),
        )
    return cast("EmissionJob", EmissionJob.objects.get(entity_id=run.run_id))


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
@pytest.mark.parametrize("class_declares", [True, False], ids=["class declares PARALLEL_IMPORT", "class does not"])
def test_an_emitters_configuration_that_declares_import_workers_is_refused_at_save(
    monkeypatch: pytest.MonkeyPatch, class_declares: bool
) -> None:
    """The kind is the reason either way: the class's own declaration would not make it allowed."""
    if class_declares:
        monkeypatch.setattr(emitter_kit.ParallelEmitter, "PARALLEL_IMPORT", True, raising=False)
    with emitter_kit.emitter_world() as world, pytest.raises(RunConfigurationRefused) as refused:
        create_run_configuration(
            component=world.key("parallel"),
            name="emitter with workers",
            settings={"script": [{"send": "upload", "answer": "delivered"}]},
            secret_ref=f"{emitter_kit.SCOPE}:main",
            import_workers=4,
        )
    assert "an emitter's run cannot hold import workers yet" in str(refused.value)
    assert "PARALLEL_IMPORT" not in str(refused.value)


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
@pytest.mark.parametrize("class_declares", [True, False], ids=["class declares PARALLEL_IMPORT", "class does not"])
def test_an_actions_configuration_that_declares_import_workers_is_refused_at_save(
    monkeypatch: pytest.MonkeyPatch, class_declares: bool
) -> None:
    """The kind is the reason either way: the class's own declaration would not make it allowed."""
    if class_declares:
        monkeypatch.setattr(action_kit.ConfAction, "PARALLEL_IMPORT", True, raising=False)
    with action_kit.action_world() as world, pytest.raises(RunConfigurationRefused) as refused:
        create_run_configuration(
            component=world.key("conf"), name="action with workers", settings={"greeting": "hello"}, import_workers=4
        )
    assert "an action's run cannot hold import workers yet" in str(refused.value)
    assert "PARALLEL_IMPORT" not in str(refused.value)


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_a_stored_emitter_configuration_with_import_workers_is_refused_at_kickoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tap_cares.services import run_emission

    # A total with room: the refusal is for the kind, not for the count.
    monkeypatch.setenv("TAP_IMPORT_WORKERS_TOTAL", "8")
    monkeypatch.setattr(emitter_kit.ParallelEmitter, "PARALLEL_IMPORT", True, raising=False)
    with emitter_kit.emitter_world() as world:
        config = world.configure("parallel")
        _store_import_workers(config.entity_id, 4)
        with pytest.raises(run_record.RunConfigurationSelectionError) as refused:
            run_emission(world.emitters["parallel"], dry_run=True, run_configuration=config.entity_id)
        assert "an emitter's run cannot hold import workers yet" in str(refused.value)
        assert not EmissionJob.objects.filter(run_configuration_id=config.entity_id).exists(), (
            "refused before any write"
        )
        # Without the declaration the same configuration is admitted: the refusal is the workers'.
        _store_import_workers(config.entity_id, None)
        assert run_record.judge_admission(world.emitters["parallel"], config) is None


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_an_emitter_configuration_with_import_workers_that_would_overlap_is_rejected_not_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The kind is refused before the overlap rule that would otherwise answer first."""
    from tap_cares.services import run_emission

    monkeypatch.setenv("TAP_IMPORT_WORKERS_TOTAL", "8")
    monkeypatch.setattr(emitter_kit.SerialEmitter, "PARALLEL_IMPORT", True, raising=False)
    with emitter_kit.emitter_world() as world:
        config = world.configure("serial")
        held = _hold_emission(config)
        # The overlap is real: without the declaration this kickoff is refused at the limit.
        refusal = run_record.judge_admission(world.emitters["serial"], config)
        assert refusal is not None and (refusal.rule, refusal.blocking_job_id) == ("within", held.entity_id)
        _store_import_workers(config.entity_id, 4)
        with pytest.raises(run_record.RunConfigurationSelectionError) as refused:
            run_emission(world.emitters["serial"], dry_run=True, run_configuration=config.entity_id)
        assert "an emitter's run cannot hold import workers yet" in str(refused.value)
        assert list(
            EmissionJob.objects.filter(run_configuration_id=config.entity_id).values_list("entity_id", flat=True)
        ) == [held.entity_id], "no job is written, refused or otherwise"


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_a_stored_action_configuration_with_import_workers_is_refused_at_kickoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tap_cares.services import run_action

    monkeypatch.setenv("TAP_IMPORT_WORKERS_TOTAL", "8")
    monkeypatch.setattr(action_kit.ConfAction, "PARALLEL_IMPORT", True, raising=False)
    with action_kit.action_world() as world:
        config = world.configure("conf")
        _store_import_workers(config.entity_id, 4)
        with pytest.raises(run_record.RunConfigurationSelectionError) as refused:
            run_action(world.actions["conf"], run_configuration=config.entity_id)
        assert "an action's run cannot hold import workers yet" in str(refused.value)
        assert not ActionJob.objects.filter(run_configuration_id=config.entity_id).exists(), "refused before any write"
        _store_import_workers(config.entity_id, None)
        assert run_record.judge_admission(world.actions["conf"], config) is None


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_an_action_configuration_with_import_workers_that_would_overlap_is_rejected_not_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The kind is refused before the overlap rule that would otherwise answer first."""
    from tap_cares.services import run_action

    monkeypatch.setenv("TAP_IMPORT_WORKERS_TOTAL", "8")
    monkeypatch.setattr(action_kit.ConfAction, "PARALLEL_IMPORT", True, raising=False)
    with action_kit.action_world() as world:
        config = world.configure("conf")
        held = world.hold(config)
        refusal = run_record.judge_admission(world.actions["conf"], config)
        assert refusal is not None and (refusal.rule, refusal.blocking_job_id) == ("within", held.entity_id)
        _store_import_workers(config.entity_id, 4)
        with pytest.raises(run_record.RunConfigurationSelectionError) as refused:
            run_action(world.actions["conf"], run_configuration=config.entity_id)
        assert "an action's run cannot hold import workers yet" in str(refused.value)
        assert list(
            ActionJob.objects.filter(run_configuration_id=config.entity_id).values_list("entity_id", flat=True)
        ) == [held.entity_id], "no job is written, refused or otherwise"


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_the_collectors_branch_is_the_only_one_that_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    """The count is asked for on the collector's branch and on no other."""
    asked: list[Any] = []

    def counted(config: Any, declaration: Any) -> None:
        asked.append(config)

    monkeypatch.setattr(run_record, "admit_import_workers", counted)
    with emitter_kit.emitter_world() as emitters:
        assert run_record.judge_admission(emitters.emitters["parallel"], emitters.configure("parallel")) is None
    with action_kit.action_world() as actions:
        assert run_record.judge_admission(actions.actions["conf"], actions.configure("conf")) is None
    assert asked == []
