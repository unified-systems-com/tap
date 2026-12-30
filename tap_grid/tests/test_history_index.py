"""Every history table is indexed by subject and history key (req-grid-history-as-of-15, Issue# 2195 - tap)."""

from __future__ import annotations

from typing import Any

import pytest
from django.apps import apps

from tap_grid.history import TapHistoricalRecords, is_history_enabled
from tap_grid.models import BaseModel


def _history_models() -> list[Any]:
    return [
        model.history.model
        for model in apps.get_models()
        if issubclass(model, BaseModel) and is_history_enabled(model)
    ]


@pytest.mark.spec("req-grid-history-as-of-15")
def test_every_history_model_declares_the_subject_and_key_index() -> None:
    history_models = _history_models()
    assert history_models, "no history model is registered, so nothing was checked"
    missing = [
        h.__name__ for h in history_models if not any(tuple(i.fields) == ("entity", "history_id") for i in h._meta.indexes)
    ]
    assert missing == []


@pytest.mark.spec("req-grid-history-as-of-15")
def test_the_subject_column_has_no_index_of_its_own() -> None:
    indexed = [h.__name__ for h in _history_models() if h._meta.get_field("entity").db_index]
    assert indexed == []


@pytest.mark.spec("req-grid-history-as-of-15")
def test_the_builder_adds_to_the_stock_options() -> None:
    """The index is added to what simple-history declares, never in place of it."""
    from tap_grid.models import Edge

    options = TapHistoricalRecords().get_meta_options(Edge)
    assert options["ordering"] == ("-history_date", "-history_id")
    assert [tuple(i.fields) for i in options["indexes"]] == [("entity", "history_id")]
