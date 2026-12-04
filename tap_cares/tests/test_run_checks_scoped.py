"""The two run checks are connected to the run types and to no other model.

They used to be connected to `pre_save` with no sender, so they counted as a receiver for every
model. `write_batch` buffers a batch only when no receiver would miss a signal its bulk writes do
not send (req-grid-service-batch-setbased-21), so that would have kept every batch unbuffered.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.db import models
from django.db.models.signals import pre_save

from tap_cares.run_lifecycle import run_types
from tap_cares.runs import RUN_CHECKS, RunMixin, connect_run_checks
from tap_grid.models import BatchEvent, Entity


def _receivers(sender: Any) -> list[Any]:
    sync, _async = pre_save._live_receivers(sender)
    return list(sync)


@pytest.mark.spec("req-grid-service-batch-setbased-21")
def test_every_concrete_run_type_has_both_checks() -> None:
    types = run_types()
    assert {model.__name__ for model in types} >= {"CollectionJob", "EmissionJob"}
    for model in types:
        connected = _receivers(model)
        for check in RUN_CHECKS:
            assert check in connected, f"{model.__name__} lost {check.__name__}"


@pytest.mark.spec("req-grid-service-batch-setbased-21")
def test_no_other_model_has_either_check() -> None:
    from django.apps import apps

    others = [m for m in apps.get_models() if not issubclass(m, RunMixin)]
    assert BatchEvent in others and Entity in others
    for model in others:
        connected = _receivers(model)
        assert not [check.__name__ for check in RUN_CHECKS if check in connected], model.__name__
    # A history model of a run type is not a run row either.
    for model in run_types():
        history = model.history.model  # type: ignore[attr-defined]  # added by simple-history on each concrete type
        assert not [check.__name__ for check in RUN_CHECKS if check in _receivers(history)], history.__name__


def test_connecting_again_connects_nothing_twice() -> None:
    before = {model: len(_receivers(model)) for model in run_types()}
    connect_run_checks()
    assert {model: len(_receivers(model)) for model in run_types()} == before


def test_a_run_type_prepared_later_is_connected_as_it_is_prepared() -> None:
    class LateRun(RunMixin):
        class Meta:
            app_label = "tap_cares"

    try:
        connected = _receivers(LateRun)
        for check in RUN_CHECKS:
            assert check in connected
    finally:
        for check in RUN_CHECKS:
            pre_save.disconnect(
                check, sender=LateRun, dispatch_uid=f"tap_cares.runs.{check.__name__}:tap_cares.laterun"
            )
        from django.apps import apps

        apps.all_models["tap_cares"].pop("laterun", None)
        apps.clear_cache()


@pytest.mark.spec("req-grid-service-batch-setbased-21")
def test_a_run_type_is_known_by_its_mixin_and_never_by_its_name() -> None:
    """A run type whose name begins like a history model's still gets both checks, and is swept."""

    class HistoricalLedgerRun(RunMixin):
        class Meta:
            app_label = "tap_cares"

    try:
        connected = _receivers(HistoricalLedgerRun)
        for check in RUN_CHECKS:
            assert check in connected
        assert HistoricalLedgerRun in run_types()
    finally:
        for check in RUN_CHECKS:
            pre_save.disconnect(
                check,
                sender=HistoricalLedgerRun,
                dispatch_uid=f"tap_cares.runs.{check.__name__}:tap_cares.historicalledgerrun",
            )
        from django.apps import apps

        apps.all_models["tap_cares"].pop("historicalledgerrun", None)
        apps.clear_cache()


def test_a_model_that_only_resembles_a_run_is_not_connected() -> None:
    class NotARun(models.Model):
        status = models.CharField(max_length=16)

        class Meta:
            app_label = "tap_cares"

        def __str__(self) -> str:
            return self.status

    try:
        assert not [check for check in RUN_CHECKS if check in _receivers(NotARun)]
    finally:
        from django.apps import apps

        apps.all_models["tap_cares"].pop("notarun", None)
        apps.clear_cache()
