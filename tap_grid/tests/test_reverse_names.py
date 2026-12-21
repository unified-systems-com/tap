"""Core's reverse accessors on Entity cannot clash with a plugin model's default accessor (release blocker, a0e141d7).

Every BaseModel subclass links to Entity by a OneToOneField. Its reverse accessor on Entity defaults to the
lowercased class name (`BaseModel.entity`, tap_grid/models.py, `related_name="%(class)s"`). Two models with
one class name in two apps take one accessor: Django's system check fails with fields.E304/E305 on any
install that has both, and the install does not start. This is how tap_cares.WorkflowJob clashed with
github_core's WorkflowJob (issue tap#1944).

This guard is core-only. It reads the models the tap repo ships, and never a model installed from outside
it, so no plugin name is written into core. It enforces one rule on core:

  * a core model whose accessor is the bare default must be on FROZEN_BARE, the list of today's bare names;
  * any other core model must take an explicit accessor prefixed with its app's short name (`cares_` for
    tap_cares), so a new core model cannot take a bare class name.

Known gap, not closed here: the 29 frozen bare names stay open to a plugin model of the same name (Batch,
Search, Layout, Collector, Page, Panel, Schedule, Edge and so on). Only the plugin's own CI, running the
Django checks against core, catches that. Its fix is one app-prefix migration plus an audit of reverse-accessor
callers. Tracked in https://github.com/unified-systems-com/tap/issues/1946.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from django.apps import apps

from tap_grid.models import BaseModel

REPO = Path(__file__).resolve().parents[2]

# Today's bare default accessors for tap-shipped models (the 29 that existed on main when this guard landed,
# including the validation_sample fixtures, which ship in this repo). Frozen: a new core model may not add one.
# Its owner is the open issue that drains it (req-dev-validation-baseline-owner); the nightly baseline-owner
# check fails if that issue closes while this set still stands.
FROZEN_BARE_OWNER = "unified-systems-com/tap#1946"
FROZEN_BARE = frozenset(
    {
        "action",
        "actionjob",
        "arrangement",
        "batch",
        "collectionjob",
        "collector",
        "dimension",
        "edge",
        "elevation",
        "emissionjob",
        "emitter",
        "instanceidacknowledgement",
        "keystone",
        "layout",
        "page",
        "panel",
        "projection",
        "receiver",
        "receptionjob",
        "runconfiguration",
        "samplegreeting",
        "samplenode",
        "samplereception",
        "samplestandinggreeting",
        "schedule",
        "schedulefire",
        "search",
        "tapdirectory",
        "tapfile",
    }
)


def _ships_in_tap(model: type) -> bool:
    """True for a model whose module is in this repo, and not in an installed distribution."""
    module = __import__(model.__module__, fromlist=["_"])
    path = Path(getattr(module, "__file__", "") or "").resolve()
    return REPO in path.parents and ".venv" not in path.parts


def _core_accessors() -> dict[str, tuple[str, str]]:
    """Each tap-shipped concrete BaseModel, mapped to (its app label, its accessor on Entity)."""
    out: dict[str, tuple[str, str]] = {}
    for model in apps.get_models():
        if not issubclass(model, BaseModel) or model._meta.abstract or not _ships_in_tap(model):
            continue
        accessor = model._meta.get_field("entity").remote_field.get_accessor_name()
        if accessor.endswith("+"):
            continue  # a hidden accessor (related_name="+") creates no name on Entity, so it cannot clash
        out[f"{model._meta.app_label}.{model.__name__}"] = (model._meta.app_label, accessor)
    return out


def violations(accessors: dict[str, tuple[str, str]], frozen: frozenset[str]) -> list[str]:
    """Each core model that takes a bare name not on the frozen list, or an explicit name without its app prefix."""
    found = []
    for model, (app_label, accessor) in sorted(accessors.items()):
        bare = model.split(".", 1)[1].lower()
        if accessor == bare:
            if accessor not in frozen:
                found.append(f"{model} takes the bare accessor '{accessor}', which is not frozen")
        else:
            prefix = app_label.removeprefix("tap_") + "_"
            if not accessor.startswith(prefix):
                found.append(f"{model} takes '{accessor}', which lacks its app prefix '{prefix}'")
    return found


@pytest.mark.django_db
def test_no_two_core_models_share_an_entity_accessor():
    seen: dict[str, str] = {}
    for model, (_app, accessor) in _core_accessors().items():
        assert accessor not in seen, f"{model} and {seen[accessor]} both take Entity.{accessor}"
        seen[accessor] = model


def test_every_core_model_is_frozen_or_explicitly_prefixed():
    assert violations(_core_accessors(), FROZEN_BARE) == []


def test_the_explicit_workflow_job_accessor_is_app_prefixed():
    assert _core_accessors()["tap_cares.WorkflowJob"] == ("tap_cares", "cares_workflow_job")


def test_a_new_core_model_on_a_bare_name_is_refused():
    # Seeded defect: a new core model that takes the bare name `workflowjob` is not frozen, so it fails.
    found = violations({"tap_cares.WorkflowJob": ("tap_cares", "workflowjob")}, FROZEN_BARE)
    assert found and "not frozen" in found[0]


def test_a_new_core_model_with_an_unprefixed_explicit_name_is_refused():
    found = violations({"tap_grid.Thing": ("tap_grid", "things")}, FROZEN_BARE)
    assert found and "lacks its app prefix" in found[0]


def test_the_frozen_bare_names_still_pass():
    assert violations({"tap_grid.Batch": ("tap_grid", "batch")}, FROZEN_BARE) == []
