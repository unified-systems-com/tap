"""Tests for the CollectionJob model and HAS_COLLECTION_JOB edge.

Covers:
  req-tap-cares-collector-job-model
  req-tap-cares-collector-job-edge
  req-tap-cares-collector-job-lifecycle
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from django.core.exceptions import ValidationError

from tap_cares.models import CollectionJob, Collector
from tap_cares.tests.fakes import report_summary
from tap_grid.dimension_names import view


def _job_kwargs(**overrides: Any) -> dict[str, Any]:
    base = {
        "name": "Test Job",
        "description": "fixture",
    }
    base.update(overrides)
    return base


def _make_collector(suffix: str = ""):
    return Collector.objects.create(
        name=f"Test Collector {suffix}".strip(),
        description="",
        collector_registry=f"tap_cares.tests.fakes:dummy-{suffix or 'x'}",
    )


# ---------------------------------------------------------------------------
# Entity spine + class constants
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestCollectionJobIsEntity:
    def test_entity_type_constant(self):
        assert CollectionJob.ENTITY_TYPE == "collection_job"

    def test_default_dimensions(self):
        assert CollectionJob.DEFAULT_DIMENSIONS == {"tap_cares": "collection_job"}

    def test_creates_backing_entity_on_save(self):
        j = CollectionJob.objects.create(**_job_kwargs())
        assert j.entity_id is not None
        assert j.entity.entity_type == "collection_job"

    def test_save_applies_default_dimension(self):
        j = CollectionJob.objects.create(**_job_kwargs())
        assert view(j.entity.dimensions) == {"tap_cares": "collection_job"}


# ---------------------------------------------------------------------------
# The run convention's states — req-tap-cares-run-collection-job-1, -2
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestRunStates:
    @pytest.mark.spec("req-tap-cares-run-collection-job-1")
    def test_carries_run_mixin(self):
        from tap_cares.runs import RunMixin

        assert issubclass(CollectionJob, RunMixin)
        assert CollectionJob.SELF_OWNING is True
        for field in ("closed_by", "failure_kind", "failure", "owner_job_id", "cleanup_status", "task_started_at"):
            assert CollectionJob._meta.get_field(field) is not None

    @pytest.mark.spec("req-tap-cares-run-collection-job-1")
    def test_only_an_owner_job_names_itself_as_owner(self):
        """Any other run type naming itself as its owner is refused before the row is written."""
        import uuid
        from unittest.mock import patch

        from tap_cares.runs import refuse_foreign_self_owner

        job = CollectionJob(**_job_kwargs())
        job.entity_id = job.owner_job_id = uuid.uuid4()
        refuse_foreign_self_owner(CollectionJob, job)  # an owner job: passes
        with patch.object(CollectionJob, "SELF_OWNING", False), pytest.raises(ValidationError) as exc_info:
            refuse_foreign_self_owner(CollectionJob, job)
        assert "owner_job_id" in exc_info.value.message_dict
        job.owner_job_id = uuid.uuid4()  # owned by another job: passes
        with patch.object(CollectionJob, "SELF_OWNING", False):
            refuse_foreign_self_owner(CollectionJob, job)

    def test_default_status_is_running(self):
        j = CollectionJob.objects.create(**_job_kwargs())
        assert j.status == "running"

    @pytest.mark.parametrize("value", ["running", "complete", "failed", "abandoned"])
    def test_run_states_accepted(self, value):
        j = CollectionJob(**_job_kwargs(status=value))
        j.full_validate()  # does not raise

    @pytest.mark.spec("req-tap-cares-run-collection-job-2")
    @pytest.mark.parametrize("value", ["READY", "RUNNING", "SUCCESSFUL", "FAILED"])
    def test_old_states_refused(self, value):
        j = CollectionJob(**_job_kwargs(status=value))
        with pytest.raises(ValidationError) as exc_info:
            j.full_validate()
        assert "status" in exc_info.value.message_dict

    @pytest.mark.spec("req-tap-cares-run-collection-job-2")
    def test_no_code_or_template_reads_the_old_states(self):
        """No core module or template names the old enum or compares against SUCCESSFUL / READY.

        Migrations and the version step translate the old values on purpose; tests are excluded.
        """
        import re
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        pattern = re.compile(r"CollectionJobStatus|[\"'](SUCCESSFUL|READY)[\"']")
        hits = []
        for app in ("tap", "tap_api", "tap_auth", "tap_boot", "tap_cares", "tap_files", "tap_grid", "tap_web", "tap_viz"):
            for path in (root / app).rglob("*"):
                if path.suffix not in (".py", ".html", ".js") or "tests" in path.parts or "migrations" in path.parts:
                    continue
                if path.name == "model_links.py":
                    continue
                for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    if pattern.search(line):
                        hits.append(f"{path.relative_to(root)}:{n}: {line.strip()}")
        assert hits == []

    @pytest.mark.spec("req-tap-cares-run-collection-job-2")
    def test_no_old_state_enum(self):
        import tap_cares.models as models

        assert not hasattr(models, "CollectionJobStatus")


# ---------------------------------------------------------------------------
# Status display projection — req-tap-cares-collector-job-model-8
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestStatusDisplay:
    @pytest.mark.parametrize(
        "stored,expected",
        [
            ("running", "Running"),
            ("complete", "Complete"),
            ("failed", "Failed"),
            ("abandoned", "Abandoned"),
        ],
    )
    def test_get_status_display_returns_title_label(self, stored, expected):
        # A terminal row carries its conclusion (req-tap-cares-run-conclusion-1).
        closed = {} if stored == "running" else {
            "conclusion": "complete" if stored == "complete" else "failed",
            "conclusion_reason": "" if stored == "complete" else "error",
        }
        j = CollectionJob.objects.create(**_job_kwargs(status=stored), **closed)
        assert j.get_status_display() == expected

    def test_status_display_property_matches_django_helper(self):
        j = CollectionJob.objects.create(**_job_kwargs(status="running"))
        assert j.status_display == j.get_status_display() == "Running"


# ---------------------------------------------------------------------------
# task_result_id — req-tap-cares-collector-job-model-6
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestTaskResultId:
    def test_default_is_empty_string(self):
        j = CollectionJob.objects.create(**_job_kwargs())
        assert j.task_result_id == ""

    def test_accepts_32_char_random_string_default_backends(self):
        # Mirrors get_random_string(32) from django.tasks immediate/dummy backends.
        rid = "a" * 32
        j = CollectionJob.objects.create(**_job_kwargs(task_result_id=rid))
        assert j.task_result_id == rid

    def test_accepts_longer_ids_under_cap(self):
        rid = "x" * 128
        j = CollectionJob(**_job_kwargs(task_result_id=rid))
        j.full_validate()
        j.save()
        assert CollectionJob.objects.get(pk=j.pk).task_result_id == rid

    def test_over_cap_rejected_by_schema(self):
        j = CollectionJob(**_job_kwargs(task_result_id="x" * 129))
        with pytest.raises(ValidationError) as exc_info:
            j.full_validate()
        assert "task_result_id" in exc_info.value.message_dict


# ---------------------------------------------------------------------------
# summary — req-tap-cares-collector-job-model-7
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestSummaryLivesInTheReport:
    """`summary` and `results` moved into the run report (req-tap-cares-run-report); the job has neither."""

    def test_no_summary_or_results_field(self):
        names = {f.name for f in CollectionJob._meta.get_fields()}
        assert "summary" not in names and "results" not in names
        assert {"conclusion", "conclusion_reason", "report"} <= names

    def test_a_running_job_has_an_empty_report(self):
        j = CollectionJob.objects.create(**_job_kwargs())
        assert j.report == {} and report_summary(j) == ""


# ---------------------------------------------------------------------------
# Timestamps
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestLifecycleTimestamps:
    def test_default_timestamps_are_null(self):
        j = CollectionJob.objects.create(**_job_kwargs())
        assert j.enqueued_at is None
        assert j.started_at is None
        assert j.finished_at is None

    def test_timestamps_settable(self):
        now = datetime(2026, 5, 12, 12, 0, 0, tzinfo=UTC)
        j = CollectionJob.objects.create(
            **_job_kwargs(),
            enqueued_at=now,
            started_at=now,
            finished_at=now,
        )
        assert j.enqueued_at == j.started_at == j.finished_at == now


# ---------------------------------------------------------------------------
# HAS_COLLECTION_JOB edge — req-tap-cares-collector-job-edge
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestHasJobEdge:
    def test_has_job_edge_type_is_registered(self):
        from tap_grid.constraints import get_edge_type_constraints

        c = get_edge_type_constraints("HAS_COLLECTION_JOB")
        assert c is not None
        assert c.sources == {"collector"}
        assert c.targets == {"collection_job"}

    def test_outbound_declared_on_collector(self):
        assert any(
            entry.get("edges") and entry["edges"][0]["type"] == "HAS_COLLECTION_JOB"
            for entry in Collector.OUTBOUND_EDGES
        )

    def test_inbound_declared_on_collection_job(self):
        assert any(
            entry.get("edges") and entry["edges"][0]["type"] == "HAS_COLLECTION_JOB"
            for entry in CollectionJob.INBOUND_EDGES
        )

    def test_allowed_endpoints_create(self):
        from tap_grid.services import _create_edge_internal_for_test

        col = _make_collector("edge-ok")
        job = CollectionJob.objects.create(**_job_kwargs(name="edge-ok-job"))
        # HAS_COLLECTION_JOB is internal-only (req-grid-edge-internal): the trusted-internal path.
        edge = _create_edge_internal_for_test(col.entity, job.entity, "HAS_COLLECTION_JOB")
        assert edge is not None
        assert edge.edge_type == "HAS_COLLECTION_JOB"

    # Note: tap_grid uses Permission Union (constraints.py:419 validate_edge) —
    # an edge is allowed if EITHER node OR edge constraints permit it. Collector
    # has no INBOUND_EDGES, so a collector → collector HAS_COLLECTION_JOB edge is *not*
    # rejected even though the edge type's targets={"collection_job"} alone
    # would suggest it should be. Explicit rejection requires the target node
    # type to opt into INBOUND_EDGES constraints. The edge-type registration
    # is still the right place to document HAS_COLLECTION_JOB's intended source/target.


# ---------------------------------------------------------------------------
# Migration 0002 — an upgraded job keeps its task start and gains its kickoff
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-run-collection-job")
def test_the_state_fold_moves_both_start_times() -> None:
    """An old row's `started_at` was its task start: a started row (RUNNING, SUCCESSFUL) keeps it as
    `task_started_at`, so the mop-up does not read a started job as queued, and a READY row stays
    queued. `started_at` then takes RunMixin's kickoff from `enqueued_at` (PR# 1459 - tap)."""
    import importlib

    from django.apps import apps

    migration = importlib.import_module("tap_cares.migrations.0002_collection_job_run_convention")
    kickoff = datetime(2026, 11, 30, 8, 55, 0, tzinfo=UTC)
    started = datetime(2026, 11, 30, 9, 0, 0, tzinfo=UTC)
    old_rows = {"READY": None, "RUNNING": started, "SUCCESSFUL": started}
    rows = {old: CollectionJob.objects.create(**_job_kwargs(name=f"Job {old}")) for old in old_rows}
    for old, job in rows.items():
        # The version-3 columns as an old database held them. They go as a mapping because the
        # manager is typed on BaseModel, whose stubs name none of these fields.
        version_3: dict[str, Any] = {
            "status": old,
            "enqueued_at": kickoff,
            "started_at": old_rows[old],
            "task_started_at": None,
        }
        CollectionJob.objects.filter(pk=job.pk).update(**version_3)

    migration._replace_states(apps, None)

    got = {old: CollectionJob.objects.get(pk=job.pk) for old, job in rows.items()}
    assert (got["READY"].status, got["READY"].task_started_at, got["READY"].started_at) == ("running", None, kickoff)
    assert (got["RUNNING"].status, got["RUNNING"].task_started_at, got["RUNNING"].started_at) == (
        "running",
        started,
        kickoff,
    )
    assert (got["SUCCESSFUL"].status, got["SUCCESSFUL"].task_started_at, got["SUCCESSFUL"].started_at) == (
        "complete",
        started,
        kickoff,
    )


@pytest.mark.spec("req-tap-cares-run-collection-job")
def test_a_version_3_record_moves_both_start_times() -> None:
    """The collection_job 3 -> 4 step carries what a record asserts: the old task start becomes
    `task_started_at`, `enqueued_at` becomes the kickoff, and an unasserted source asserts nothing."""
    from tap_cares.model_links import LINKS
    from tap_grid.version_links import Step

    step = LINKS["collection_job"].links[4]
    assert isinstance(step, Step)
    full = step.upgrade(
        {"status": "RUNNING", "enqueued_at": "2026-11-30T08:55:00+00:00", "started_at": "2026-11-30T09:00:00+00:00"}
    )
    assert (full["status"], full["task_started_at"], full["started_at"], full["enqueued_at"]) == (
        "running",
        "2026-11-30T09:00:00+00:00",
        "2026-11-30T08:55:00+00:00",
        "2026-11-30T08:55:00+00:00",
    )
    queued = step.upgrade({"status": "READY", "enqueued_at": "2026-11-30T08:55:00+00:00", "started_at": None})
    assert (queued["task_started_at"], queued["started_at"]) == (None, "2026-11-30T08:55:00+00:00")
    partial = step.upgrade({"started_at": "2026-11-30T09:00:00+00:00"})
    assert partial == {"task_started_at": "2026-11-30T09:00:00+00:00"}
