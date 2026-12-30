"""The gated run read behind ``cares.run.inspect`` (tap_cares/services/run_inspect.py).

req-tap-ai-run-inspect (tap_ai/specs/spec-tap-ai-v0.md). The test-local run-minted type and plugin
run type are in ``run_inspect_kit``.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.contrib.auth import get_user_model

from tap.pytest_harness import make_admin_user
from tap_auth.errors import CapabilityDenied
from tap_cares.models import CollectionJob, EmissionJob
from tap_cares.services.run_inspect import _run_minted_types, inspect_runs
from tap_cares.tests.run_inspect_kit import (
    MINTED_TYPE,
    PARTIAL_REPORT,
    PROBE_RUN_TYPE,
    TRANSACTIONAL,
    closed_job,
    mint,
    minted_types,
    run_configuration_id,
)
from tap_grid.caller_context import CallerContext
from tap_grid.exceptions import ServiceNotFoundError

__all__ = ["minted_types", "run_configuration_id"]  # fixtures, used by name

pytestmark = pytest.mark.django_db(databases=["default", "search_readonly"])


@TRANSACTIONAL
def test_minted_types_are_those_that_inherit_run_minted(minted_types: Any) -> None:
    assert MINTED_TYPE in _run_minted_types()
    assert PROBE_RUN_TYPE not in _run_minted_types()
    assert "collection_job" not in _run_minted_types()


@TRANSACTIONAL
@pytest.mark.spec("req-tap-ai-run-inspect-1")
@pytest.mark.spec("req-tap-ai-run-inspect-2")
def test_by_run_returns_the_stored_report_and_only_its_minted_nodes(minted_types: Any) -> None:
    job, other = closed_job(1), closed_job(2)
    mine = {mint(job.entity_id, "f1"), mint(job.entity_id, "f2")}
    mint(other.entity_id, "f3")

    [run] = inspect_runs(run_id=job.entity_id)
    assert (run.run_id, run.run_type, run.status, run.conclusion, run.conclusion_reason) == (
        job.entity_id,
        "collection_job",
        "complete",
        "partial",
        "scope_partial",
    )
    assert run.report == CollectionJob.objects.get(entity_id=job.entity_id).report == PARTIAL_REPORT
    assert {n["entity_id"] for n in run.minted} == mine
    assert run.minted_by_type == {MINTED_TYPE: 2}


@TRANSACTIONAL
def test_by_job_includes_the_runs_it_owns(minted_types: Any) -> None:
    _, probe_model = minted_types
    job = closed_job(1)
    probe = probe_model.objects.create(name="probe", status="running", owner_job_id=job.entity_id)
    mint(probe.entity_id, "probe-finding")

    runs = inspect_runs(job_id=job.entity_id)
    assert [r.run_id for r in runs] == [job.entity_id, probe.entity_id]
    assert runs[1].run_type == PROBE_RUN_TYPE and runs[1].report == {}
    assert [r.minted_by_type for r in runs] == [{}, {MINTED_TYPE: 1}]
    assert inspect_runs(run_id=probe.entity_id)[0].owner_job_id == job.entity_id


@pytest.mark.spec("req-tap-ai-run-inspect-3")
def test_by_configuration_newest_first_count_runs(run_configuration_id: uuid.UUID) -> None:
    jobs = [closed_job(m, configuration=run_configuration_id) for m in (1, 2, 3)]
    closed_job(4)  # another configuration's (none): never selected
    runs = inspect_runs(run_configuration_id=run_configuration_id, count=2)
    assert [r.run_id for r in runs] == [jobs[2].entity_id, jobs[1].entity_id]


@TRANSACTIONAL
@pytest.mark.spec("req-tap-ai-run-inspect-4")
def test_reobservation_does_not_change_an_earlier_answer(minted_types: Any) -> None:
    """req-tap-ai-run-inspect-4: inspecting A after B ran returns A's report and minted nodes unchanged."""
    a = closed_job(1)
    mint(a.entity_id, "a1")
    before = inspect_runs(run_id=a.entity_id)[0]
    b = closed_job(2)
    mint(b.entity_id, "a1")  # the same observation, minted again by B: a second node
    after = inspect_runs(run_id=a.entity_id)[0]
    assert (after.report, after.minted) == (before.report, before.minted)


@TRANSACTIONAL
@pytest.mark.spec("req-tap-ai-run-inspect-5")
def test_the_pinned_revision_is_the_jobs_own_and_null_where_none_was_pinned(minted_types: Any) -> None:
    """req-tap-ai-run-inspect-5: a collection and an emission job's revision; null for the rest."""
    _, probe_model = minted_types
    pinned = closed_job(1, run_configuration_history_id=41, run_configuration_version=3)
    unpinned = closed_job(2)
    probe = probe_model.objects.create(name="probe", status="running", owner_job_id=pinned.entity_id)
    emission = EmissionJob.objects.create(
        name="sent",
        status="complete",
        conclusion="complete",
        run_configuration_history_id=52,
        run_configuration_version=4,
    )

    job_run, probe_run = inspect_runs(job_id=pinned.entity_id)
    assert (job_run.run_type, job_run.run_configuration_history_id, job_run.run_configuration_version) == (
        "collection_job",
        41,
        3,
    )
    # A plugin's own run type pins no revision, whatever its owner job pinned.
    assert (probe_run.run_id, probe_run.run_type) == (probe.entity_id, PROBE_RUN_TYPE)
    assert (probe_run.run_configuration_history_id, probe_run.run_configuration_version) == (None, None)
    [bare] = inspect_runs(run_id=unpinned.entity_id)
    assert (bare.run_configuration_history_id, bare.run_configuration_version) == (None, None)
    [sent] = inspect_runs(run_id=emission.entity_id)
    assert (sent.run_type, sent.run_configuration_history_id, sent.run_configuration_version) == (
        "emission_job",
        52,
        4,
    )


def test_not_found_and_bad_selection() -> None:
    with pytest.raises(ServiceNotFoundError):
        inspect_runs(run_id=uuid.uuid4())
    with pytest.raises(ServiceNotFoundError):
        inspect_runs(job_id=uuid.uuid4())
    with pytest.raises(ServiceNotFoundError):
        inspect_runs(run_configuration_id=uuid.uuid4(), count=1)
    with pytest.raises(ValueError, match="exactly one"):
        inspect_runs()
    with pytest.raises(ValueError, match="exactly one"):
        inspect_runs(run_id=uuid.uuid4(), job_id=uuid.uuid4())
    with pytest.raises(ValueError, match="no default"):
        inspect_runs(run_configuration_id=uuid.uuid4())
    with pytest.raises(ValueError, match="only with run_configuration_id"):
        inspect_runs(run_id=uuid.uuid4(), count=1)


def test_gated_on_grid_read() -> None:
    job = closed_job(1)
    nobody = get_user_model().objects.create_user(username="run-inspect-nobody", password="x")
    with pytest.raises(CapabilityDenied):
        inspect_runs(run_id=job.entity_id, caller_context=CallerContext(user=nobody))
    admin = CallerContext(user=make_admin_user("run-inspect-admin"))
    assert inspect_runs(run_id=job.entity_id, caller_context=admin)[0].run_id == job.entity_id
