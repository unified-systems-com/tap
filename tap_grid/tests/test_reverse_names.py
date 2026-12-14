"""Core's reverse accessors on Entity do not clash with a plugin model (release blocker, a0e141d7).

Every BaseModel subclass links to Entity by a OneToOneField whose reverse accessor is on Entity. The
base link's default name is the lowercased class name, so two classes with one name in two apps (core's
tap_cares.WorkflowJob and github_core's WorkflowJob) collide: Django's system check fails with
fields.E304/E305 on any install that has both, and the install does not start. CI installs only the
fixture plugins, so it cannot see the clash by itself. This test reads the committed record of plugin
model names (tap_grid/tap_grid.plugin_model_names.json) and fails when a core accessor takes one of them.

To record a plugin: add its model class names under its name, from its checkout at the version it ships.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from django.apps import apps

from tap_grid.models import BaseModel

RECORD = Path(__file__).resolve().parents[1] / "tap_grid.plugin_model_names.json"


def _core_accessors() -> dict[str, str]:
    """Each installed concrete BaseModel subclass, mapped to its accessor on Entity."""
    out: dict[str, str] = {}
    for model in apps.get_models():
        if not issubclass(model, BaseModel) or model._meta.abstract:
            continue
        field = model._meta.get_field("entity")
        out[f"{model._meta.app_label}.{model.__name__}"] = field.remote_field.get_accessor_name()
    return out


def _recorded_plugin_names() -> dict[str, list[str]]:
    data = json.loads(RECORD.read_text(encoding="utf-8"))
    return {plugin: entry["models"] for plugin, entry in data["plugins"].items()}


def clashes(accessors: dict[str, str], plugin_models: dict[str, list[str]]) -> list[str]:
    """Each core accessor that equals the default accessor of a recorded plugin model."""
    default_names = {name.lower(): f"{plugin}.{name}" for plugin, names in plugin_models.items() for name in names}
    return [
        f"{model} takes '{accessor}', the default accessor of recorded {default_names[accessor]}"
        for model, accessor in sorted(accessors.items())
        if accessor in default_names
    ]


@pytest.mark.django_db
def test_no_two_installed_models_share_an_entity_accessor():
    seen: dict[str, str] = {}
    for model, accessor in _core_accessors().items():
        assert accessor not in seen, f"{model} and {seen[accessor]} both take Entity.{accessor}"
        seen[accessor] = model


def test_no_core_accessor_takes_a_recorded_plugin_model_name():
    assert clashes(_core_accessors(), _recorded_plugin_names()) == []


def test_the_github_core_workflow_job_is_recorded():
    # The release blocker itself: github_core's WorkflowJob is in the record, so the core clash would be caught.
    assert "WorkflowJob" in _recorded_plugin_names()["github_core"]


def test_a_core_model_on_the_default_accessor_is_caught():
    # Seeded defect: a core accessor left at the default name the recorded WorkflowJob takes fails the check.
    seeded = {"tap_cares.WorkflowJob": "workflowjob"}
    found = clashes(seeded, {"github_core": ["WorkflowJob"]})
    assert found and "github_core.WorkflowJob" in found[0]


def test_the_explicit_workflow_job_accessor_clears_it():
    accessors = _core_accessors()
    assert accessors["tap_cares.WorkflowJob"] == "cares_workflow_job"
    assert clashes({"tap_cares.WorkflowJob": "cares_workflow_job"}, {"github_core": ["WorkflowJob"]}) == []
