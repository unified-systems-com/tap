"""Progress of a run in flight (req-tap-cares-run-progress, tap#1504)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, cast

import pytest

from tap_cares import run_progress
from tap_cares.collectors import CollectorBase
from tap_cares.models import CollectionJob, Collector
from tap_cares.registry import reconcile_collector_nodes, register_collector
from tap_cares.run_report import RunReport, Scope
from tap_cares.services import run_collection
from tap_cares.tests.emitter_kit import EmitterWorld, emitter_world
from tap_cares.tests.fakes import NotConfigurable, seed_test_configurations

SCOPE = "tap_cares.tests.fakes"
A = Scope("account", "a")
B = Scope("account", "b")
C = Scope("account", "c")


def _register(key: str, cls: type[CollectorBase]) -> Collector:
    register_collector(key=key, cls=cls, scope=SCOPE, name=f"Progress {key}", description="run progress fixture")
    reconcile_collector_nodes()
    seed_test_configurations()
    return cast("Collector", Collector.objects.get(collector_registry=f"{SCOPE}:{key}"))


# What each fixture's run published, keyed by the run id it published under.
PUBLISHED: dict[str, list[dict[str, Any]]] = {}


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, list[dict[str, Any]]]]:
    """Record every snapshot the wiring publishes, then let it reach the real cache too."""
    PUBLISHED.clear()
    real = run_progress.publish

    def record(run_id: str, snapshot: dict[str, Any]) -> None:
        PUBLISHED.setdefault(str(run_id), []).append(snapshot)
        real(run_id, snapshot)

    monkeypatch.setattr(run_progress, "publish", record)
    yield PUBLISHED
    PUBLISHED.clear()


class ThreeScopesWithCounts(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_scopes([A, B, C])
        ctx.report.count("nodes", 10)
        ctx.report.scope_done(A, "complete")
        ctx.report.count("nodes", 25)
        ctx.report.scope_done(B, "partial", reason="pagination_truncated")
        ctx.report.scope_done(C, "complete")


class ReportsThenRaises(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_scopes([A, B])
        ctx.report.count("nodes", 7)
        ctx.report.scope_done(A, "complete")
        raise RuntimeError("killed mid-way")


class ReportsThenSealsInvalid(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_scopes([A])
        ctx.report.count("nodes", 5)
        ctx.report.scope_done(A, "complete")
        ctx.report.extension(f"{SCOPE}.unregistered", schema_version="1", data={})


class ChecksProgressWhileRunning(NotConfigurable, CollectorBase):
    """Reads its own published progress from the cache before it returns."""

    seen: dict[str, Any] | None = None

    def run(self, ctx: Any) -> None:
        ctx.report.declare_scopes([A])
        ctx.report.count("nodes", 3)
        ChecksProgressWhileRunning.seen = run_progress.read(str(self.config.collection_job_entity_id))
        ctx.report.scope_done(A, "complete")


# ---------------------------------------------------------------------------
# The report's hook
# ---------------------------------------------------------------------------


class TestPublishedAsItHappens:
    @pytest.mark.spec("req-tap-cares-run-progress-1")
    def test_every_progress_call_hands_the_hook_a_snapshot(self) -> None:
        got: list[dict[str, Any]] = []
        report = RunReport(on_progress=got.append)
        report.declare_scopes([A, B])
        report.count("nodes", 4)
        report.scope_done(A, "complete")
        report.scope_done(B, "failed", reason="upstream_error")
        assert [(s["declared"], s["done"]["complete"], s["done"]["failed"], s["counts"]) for s in got] == [
            (2, 0, 0, {}),
            (2, 0, 0, {"nodes": 4}),
            (2, 1, 0, {"nodes": 4}),
            (2, 1, 1, {"nodes": 4}),
        ]
        assert all(set(s) == {"declared", "done", "counts", "updated_at"} for s in got)
        assert set(got[-1]["done"]) == {"complete", "partial", "failed", "not_attempted"}

    @pytest.mark.spec("req-tap-cares-run-progress-1")
    def test_declaring_none_publishes_zero_declared(self) -> None:
        got: list[dict[str, Any]] = []
        report = RunReport(on_progress=got.append)
        report.declare_no_scopes()
        assert [s["declared"] for s in got] == [0]

    @pytest.mark.spec("req-tap-cares-run-progress-1")
    def test_a_count_before_declaring_publishes_declared_null(self) -> None:
        got: list[dict[str, Any]] = []
        RunReport(on_progress=got.append).count("pages", 1)
        assert got[0]["declared"] is None

    @pytest.mark.spec("req-tap-cares-run-progress-1")
    def test_the_snapshot_is_sanitized(self) -> None:
        from tap.secret_masker import mask_value

        token = "count-tok-" + "1a2b3c4d5e6f"  # assembled: no literal credential shape in the tree
        mask_value(token)
        got: list[dict[str, Any]] = []
        RunReport(on_progress=got.append).count(token, 1)
        assert token not in repr(got)

    @pytest.mark.spec("req-tap-cares-run-progress-3")
    def test_a_hook_that_raises_never_reaches_the_component(self, caplog: pytest.LogCaptureFixture) -> None:
        def broken(_snapshot: dict[str, Any]) -> None:
            raise OSError("cache is down")

        report = RunReport(on_progress=broken)
        report.declare_scopes([A])
        report.count("nodes", 1)
        report.scope_done(A, "complete")
        assert report.progress()["done"]["complete"] == 1
        assert "[d61f]" in caplog.text


# ---------------------------------------------------------------------------
# The store
# ---------------------------------------------------------------------------


class TestRedactionAndCost:
    @pytest.mark.spec("req-tap-cares-run-progress-1")
    def test_progress_is_masked_with_the_values_the_seal_masks(self) -> None:
        envelope_value = "env-val-" + "9f8e7d6c5b4a"  # assembled: not registered with the global masker
        got: list[dict[str, Any]] = []
        report = RunReport(on_progress=got.append, redact_values=[{"token": envelope_value}])
        report.count(f"sent to {envelope_value}", 1)
        assert got and envelope_value not in repr(got)

    @pytest.mark.spec("req-tap-cares-run-progress-1")
    def test_a_snapshot_does_not_rescan_reported_scopes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        report = RunReport(on_progress=lambda _s: None)
        scopes = [Scope("account", str(i)) for i in range(3)]
        report.declare_scopes(scopes)
        for scope in scopes:
            report.scope_done(scope, "complete")

        class NoIteration(dict[Scope, dict[str, Any]]):
            def values(self) -> Any:
                raise AssertionError("progress rescanned the reported scopes")

        monkeypatch.setattr(report, "_scopes", NoIteration(report._scopes))
        assert report.progress()["done"]["complete"] == 3


class TestStore:
    @pytest.mark.spec("req-tap-cares-run-progress-5")
    def test_publish_read_clear_round_trip_without_a_timeout(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from django.core.cache import cache

        seen: dict[str, Any] = {}
        real_set = cache.set

        def spy(key: str, value: Any, timeout: Any = "unset", **kw: Any) -> Any:
            seen["timeout"] = timeout
            return real_set(key, value, timeout=timeout, **kw)

        monkeypatch.setattr(cache, "set", spy)
        run_progress.publish("run-1", {"declared": 1})
        assert seen["timeout"] is None
        assert run_progress.read("run-1") == {"declared": 1}
        run_progress.clear("run-1")
        assert run_progress.read("run-1") is None

    @pytest.mark.spec("req-tap-cares-run-progress-3")
    def test_a_cache_failure_is_logged_never_raised(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        from django.core.cache import cache

        def boom(*_a: Any, **_k: Any) -> Any:
            raise OSError("db gone")

        for name in ("set", "get", "delete"):
            monkeypatch.setattr(cache, name, boom)
        run_progress.publish("run-2", {"declared": 1})
        assert run_progress.read("run-2") is None
        run_progress.clear("run-2")
        assert all(code in caplog.text for code in ("[4e17]", "[b52c]", "[c9a3]"))


# ---------------------------------------------------------------------------
# Wired for every run
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestCollectorRuns:
    @pytest.mark.spec("req-tap-cares-run-progress-2")
    @pytest.mark.spec("req-tap-cares-run-progress-4")
    def test_a_collector_run_publishes_under_its_job_id_and_never_contradicts_the_seal(self, captured) -> None:
        job = run_collection(_register("progress_three", ThreeScopesWithCounts))
        job.refresh_from_db()
        snaps = captured[str(job.entity_id)]
        assert [s["done"]["complete"] + s["done"]["partial"] for s in snaps] == [0, 0, 1, 1, 2, 3]
        sealed = {(s["key"], s["status"]) for s in job.report["scopes"]}
        assert snaps[-1]["done"] == {"complete": 2, "partial": 1, "failed": 0, "not_attempted": 0}
        assert sealed == {("a", "complete"), ("b", "partial"), ("c", "complete")}
        assert snaps[-1]["counts"] == {"nodes": 25}

    @pytest.mark.spec("req-tap-cares-run-progress-2")
    def test_progress_is_readable_while_the_run_is_going(self, captured) -> None:
        ChecksProgressWhileRunning.seen = None
        run_collection(_register("progress_live", ChecksProgressWhileRunning))
        seen = ChecksProgressWhileRunning.seen
        assert seen is not None
        assert (seen["declared"], seen["done"]["complete"], seen["counts"]) == (1, 0, {"nodes": 3})

    @pytest.mark.spec("req-tap-cares-run-progress-4")
    def test_a_run_whose_code_raised_mid_way_left_progress_consistent_with_its_report(self, captured) -> None:
        job = run_collection(_register("progress_raise", ReportsThenRaises))
        job.refresh_from_db()
        last = captured[str(job.entity_id)][-1]
        assert job.status == "failed"
        assert (last["declared"], last["done"]["complete"], last["counts"]) == (2, 1, {"nodes": 7})
        sealed = {s["key"]: (s["status"], s.get("reason", "")) for s in job.report["scopes"]}
        # What the snapshot counted as done keeps its status; the never-reported scope is the seal's.
        assert sealed == {"a": ("complete", ""), "b": ("failed", "scope_unreported")}
        assert last["done"] == {"complete": 1, "partial": 0, "failed": 0, "not_attempted": 0}
        assert job.report["counts"]["component"] == last["counts"]

    @pytest.mark.spec("req-tap-cares-run-progress-4")
    def test_an_invalid_report_is_replaced_and_carries_none_of_the_progress(self, captured) -> None:
        job = run_collection(_register("progress_invalid", ReportsThenSealsInvalid))
        job.refresh_from_db()
        last = captured[str(job.entity_id)][-1]
        assert (last["done"]["complete"], last["counts"]) == (1, {"nodes": 5})
        assert (job.status, job.conclusion_reason) == ("failed", "invalid_report")
        assert not job.report["counts"].get("component")
        assert run_progress.read(str(job.entity_id)) is None

    @pytest.mark.spec("req-tap-cares-run-progress-5")
    def test_the_entry_is_cleared_when_the_run_closes(self, captured) -> None:
        job = run_collection(_register("progress_cleared", ThreeScopesWithCounts))
        assert captured[str(job.entity_id)]
        assert run_progress.read(str(job.entity_id)) is None

    @pytest.mark.spec("req-tap-cares-run-progress-5")
    def test_the_mop_up_clears_the_entry_of_a_run_it_abandons(self, captured) -> None:
        from tap_cares import run_lifecycle

        class DeclaresThenIsAbandoned(NotConfigurable, CollectorBase):
            def run(self, ctx: Any) -> None:
                ctx.report.declare_scopes([A, B])
                run_lifecycle.abandon(CollectionJob, self.config.collection_job_entity_id, "abandoned", "test")

        job = run_collection(_register("progress_abandoned", DeclaresThenIsAbandoned))
        job.refresh_from_db()
        assert job.status == "abandoned"
        assert captured[str(job.entity_id)]
        # The mop-up's report says the scope reports were lost; no reader sees the snapshot beside it.
        assert job.report["scopes_declared"] == "lost"
        assert run_progress.read(str(job.entity_id)) is None

    @pytest.mark.spec("req-tap-cares-run-progress-3")
    def test_a_cache_that_refuses_writes_changes_nothing_about_the_run(self, monkeypatch) -> None:
        from django.core.cache import cache

        def boom(*_a: Any, **_k: Any) -> Any:
            raise OSError("db gone")

        monkeypatch.setattr(cache, "set", boom)
        monkeypatch.setattr(cache, "delete", boom)
        job = run_collection(_register("progress_cache_down", ThreeScopesWithCounts))
        job.refresh_from_db()
        assert (job.status, job.conclusion) == ("complete", "partial")


@pytest.fixture
def world() -> Iterator[EmitterWorld]:
    with emitter_world() as w:
        yield w


@pytest.mark.django_db(transaction=True)
class TestEmissions:
    @pytest.mark.spec("req-tap-cares-run-progress-2")
    def test_an_emission_publishes_under_its_job_id_and_is_cleared(self, world, captured) -> None:
        config = world.configure("scripted", [{"send": "upload", "answer": "delivered", "status": 200}])
        world.arm(config)
        job = world.run(config)
        snaps = captured[str(job.entity_id)]
        assert snaps[0]["declared"] == 1
        assert snaps[-1]["done"]["complete"] == 1
        assert run_progress.read(str(job.entity_id)) is None
