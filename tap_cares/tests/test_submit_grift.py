"""CollectionContext.submit_grift rejection contract (no DB, no tap_grid).

Covers req-tap-cares-collector-grift-import-9..11: GRIFT rejects a batch
atomically; a rejected batch is in neither imported_batches nor
skipped_batches, only result.errors. submit_grift owns the safe default
(on_rejection="abort": record GRIFT_BATCH_REJECTED + raise
GriftRejectedError) so no collector copies a guard; "return" is the
explicit partial-success opt-out.
"""

from __future__ import annotations

from typing import Any

import pytest

from tap_cares.collectors.base import CollectorBase
from tap_cares.exceptions import GriftRejectedError
from tap_cares.run_context import CollectionContext
from tap_cares.tests.fakes import fake_config


class _Collector(CollectorBase):
    def run(self, ctx: Any) -> None:  # abstract; unused — we call submit_grift on the context directly
        raise NotImplementedError


def _make() -> CollectionContext:
    return CollectionContext(fake_config(), collector_class=_Collector, registry_key="", run=None)


class _Issue:
    code = "duplicate_entity_id"
    message = "Duplicate entity_id 'deadbeef'"


class _Counts:
    batches_imported = 0


class _RejectedResult:
    imported_batches: list = []
    skipped_batches: list = []
    errors = [_Issue()]
    counts = _Counts()


class _Batch:
    def __init__(self, bid: str) -> None:
        self.batch_entity_id = bid
        self.skips: list[object] = []  # mirrors GriftImportedBatch: a clean import skipped no edge
        self.authority: list[object] = []  # and made no authority claim
        self.landed = True  # GriftImportedBatch.landed: it committed


class _CleanCounts:
    batches_imported = 1


class _CleanResult:
    imported_batches = [_Batch("b-1")]
    skipped_batches: list = []
    errors: list = []
    counts = _CleanCounts()


def _stub_import(monkeypatch, result) -> None:
    # submit_grift does `from tap_grid.grift import grift_import` locally.
    monkeypatch.setattr("tap_grid.grift.grift_import", lambda *a, **k: result)


class TestSubmitGriftRejectionContract:
    def test_abort_is_default_raises_and_records(self, monkeypatch):
        _stub_import(monkeypatch, _RejectedResult())
        c = _make()
        with pytest.raises(GriftRejectedError):
            c.submit_grift({"batches": []})  # on_rejection defaults to "abort"
        errs = [e for e in c.report.entries("error") if e["message_code"] == "GRIFT_BATCH_REJECTED"]
        assert len(errs) == 1
        assert "duplicate_entity_id" in errs[0]["message"]
        assert "nothing landed" in errs[0]["message"]
        assert errs[0]["message_data"] == {"error_count": 1, "batches_imported": 0}

    def test_return_opt_out_does_not_raise_or_record(self, monkeypatch):
        _stub_import(monkeypatch, _RejectedResult())
        c = _make()
        result = c.submit_grift({"batches": []}, on_rejection="return")
        assert result.errors  # caller now owns this
        assert c.report.entries("error") == []  # base did not record/raise

    def test_clean_import_returns_and_accumulates(self, monkeypatch):
        _stub_import(monkeypatch, _CleanResult())
        c = _make()
        result = c.submit_grift({"batches": []})
        assert result.counts.batches_imported == 1
        assert c.report.entries("error") == []
        assert c.produced_batches == [("b-1", "imported")]


class _RolledBackBatch(_Batch):
    """An executed batch that failed and rolled back: reported, not landed (GriftImportedBatch.landed)."""

    def __init__(self, bid: str) -> None:
        super().__init__(bid)
        self.landed = False
        self.skips = [{"event_id": "e", "edge_entity_id": "x", "edge_type": "T", "unresolved": []}]


class _RolledBackResult:
    imported_batches = [_RolledBackBatch("b-rolled")]
    skipped_batches: list[object] = []
    errors = [_Issue()]
    counts = _Counts()


class TestOnlyLandedBatchesAreClaimed:
    @pytest.mark.spec("req-tap-cares-collector-grift-import-13")
    def test_a_rolled_back_batch_is_never_claimed_imported(self, monkeypatch):
        _stub_import(monkeypatch, _RolledBackResult())
        ctx = _make()
        with pytest.raises(GriftRejectedError):
            ctx.submit_grift({"batches": []})
        assert ctx.produced_batches == []
        assert "GRIFT_EDGES_SKIPPED" not in [e["message_code"] for e in ctx.report.entries("warn")]
