"""Every run type has an owner branch, and the scratch sweep refuses loudly when one cannot be read.

The mop-up sweep enrols every RunMixin type (run_lifecycle.run_types). A self-owning type with no owner
branch in _as_owner makes the live-run read raise; the scratch sweep then refuses as a whole, removing
nothing (fail closed: a type left out of the live set would lose its live scratch). The refusal must name
the type and reach the sweep's report, not only a log line. Adding a run type without its owner branch
fails here, in CI, rather than in production.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tap_auth.capabilities import READ_CAPABILITY
from tap_cares import run_lifecycle
from tap_cares.models import ActionJob, CollectionJob, EmissionJob, ReceptionJob


class WorkflowJob:  # a stand-in for the PR 4 model: self-owning, with no owner branch on main
    SELF_OWNING = True

    class _meta:
        app_label = "tap_cares"
        model_name = "workflowjob"


pytestmark = [pytest.mark.spec("req-tap-plugin-datadir-scratch"), pytest.mark.django_db(transaction=True)]


@pytest.mark.parametrize("model", run_lifecycle.run_types(), ids=lambda m: f"{m._meta.app_label}.{m._meta.model_name}")
def test_every_run_type_has_an_owner_branch(model):
    """A run type that _as_owner cannot bind raises here, so a new one without its branch fails CI."""
    with run_lifecycle._as_owner(model, READ_CAPABILITY):
        pass


@pytest.mark.parametrize("model", [CollectionJob, EmissionJob, ActionJob, ReceptionJob])
def test_the_four_owner_jobs_bind(model):
    with run_lifecycle._as_owner(model, READ_CAPABILITY):
        pass


def test_a_self_owning_type_without_a_branch_is_refused_by_name():
    # WorkflowJob is self-owning and has no branch in _as_owner until PR 5 adds one with RunMixin.
    with pytest.raises(TypeError, match="workflowjob is an owner job type"):
        with run_lifecycle._as_owner(WorkflowJob, READ_CAPABILITY):
            pass


def _isolate_sweep(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep the sweep off real directories: scratch roots under tmp_path, no declared staging directories."""
    from tap_plugins.datadir import _placement, _scratch

    monkeypatch.setattr(_scratch, "_roots", lambda: [tmp_path / "scratch_roots"])
    monkeypatch.setattr(_placement, "declared_directories", lambda: [])
    import tap_plugins.datadir as datadir

    monkeypatch.setattr(datadir, "sweep_staging", lambda _declared: [])


def test_the_sweep_refuses_as_a_whole_and_names_the_type_on_its_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With one unreadable run type, the scratch sweep removes no scratch, staging is still swept, and the report names it."""
    import uuid

    # A finished run's scratch directory, so the sweep has something it would remove if it were not refused.
    _isolate_sweep(monkeypatch, tmp_path)
    stale = tmp_path / "scratch_roots" / "some_plugin" / str(uuid.uuid4())
    stale.mkdir(parents=True)
    monkeypatch.setattr(run_lifecycle, "run_types", lambda: [WorkflowJob])
    import tap_plugins.datadir as datadir

    monkeypatch.setattr(datadir, "sweep_staging", lambda _declared: ["staging_swept"])
    swept = run_lifecycle.sweep_run_storage()
    assert swept["scratch"] == [], "a refused scratch sweep removes no scratch"
    assert swept["staging"] == ["staging_swept"], "staging is swept as before"
    assert stale.exists(), "the stale directory is left for a sweep that can read every type"
    warnings = swept["warnings"]
    assert any(w.startswith("run scratch sweep refused as a whole, removing no scratch") for w in warnings), warnings
    assert any("tap_cares.workflowjob could not be read (TypeError)" in w for w in warnings), warnings
    # The report never carries the exception's text, which can quote row values.
    assert not any("owner job type" in w for w in warnings), warnings


def test_a_clean_run_type_list_leaves_no_warning(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _isolate_sweep(monkeypatch, tmp_path)
    monkeypatch.setattr(run_lifecycle, "run_types", lambda: [])
    swept = run_lifecycle.sweep_run_storage()
    assert swept["warnings"] == []
