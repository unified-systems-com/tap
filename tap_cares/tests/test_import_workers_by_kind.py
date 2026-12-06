"""Import workers are judged only where they are counted: collection runs (Issue# 1748 - tap).

`held_import_workers` counts live collection runs, and only a collection run's start judges
again (req-tap-cares-collector-parallel rule 20). An emitter's or an action's run is in neither,
so a configuration of one that declares import workers is refused by name: when it is written,
and at kickoff for a row stored some other way. One test per kind per place.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.db import connection

from tap_cares import run_record
from tap_cares.models import ActionJob, EmissionJob, RunConfiguration
from tap_cares.services import create_run_configuration
from tap_cares.services.run_configuration import RunConfigurationRefused
from tap_cares.tests import action_kit, emitter_kit

pytestmark = pytest.mark.django_db(transaction=True)


def _store_import_workers(config_id: Any, workers: int) -> None:
    """Put `import_workers` on a stored row past validation, as no service would."""
    with connection.cursor() as cursor:
        cursor.execute(
            f"UPDATE {RunConfiguration._meta.db_table} SET import_workers = %s WHERE entity_id = %s",  # noqa: S608
            [workers, config_id],
        )


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_an_emitters_configuration_that_declares_import_workers_is_refused_at_save(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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


@pytest.mark.spec("req-tap-cares-collector-parallel-8")
def test_an_actions_configuration_that_declares_import_workers_is_refused_at_save(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(action_kit.ConfAction, "PARALLEL_IMPORT", True, raising=False)
    with action_kit.action_world() as world, pytest.raises(RunConfigurationRefused) as refused:
        create_run_configuration(
            component=world.key("conf"), name="action with workers", settings={"greeting": "hello"}, import_workers=4
        )
    assert "an action's run cannot hold import workers yet" in str(refused.value)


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
        _store_import_workers(config.entity_id, None)  # type: ignore[arg-type]
        assert run_record.judge_admission(world.emitters["parallel"], config) is None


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
        _store_import_workers(config.entity_id, None)  # type: ignore[arg-type]
        assert run_record.judge_admission(world.actions["conf"], config) is None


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
