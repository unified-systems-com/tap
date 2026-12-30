"""A boot profile's run configuration of a receiver (req-tap-cares-receiver-amendments, req-tap-api-route-switch-5).

A receiver is a switched tap_api route (ruling l1, tap#1766). A `configurations` entry names one with
`receiver` and the route's app label; it is validated offline against the declaration the route's app
makes in `api_route_settings()`, like any other entry. An entry never switches the route on: the schema
admits no switch or activation field, and a route installs off.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ninja import Router

from tap.jsonfiles import JsonFileError, load_json_file
from tap_api import mounts as mounts_module
from tap_auth.ninja_auth import Accepts
from tap_boot.orchestrator import _configuration_problems
from tap_boot.profile import _SCHEMA_PATH, BootProfile, ProfileConfiguration, _parse

# Every record declares its identity (tap#1731); these tests are about other sections, so they take
# the development declaration.
_DEV_IDENTITY = {"grid_id": "environment", "secret_key": "environment"}

LABEL = "rcvprofilefix"
NO_SETTINGS = "rcvplainfix"


class _ProfileSettings:
    """A configurable route: a greeting setting, nothing else."""

    CONFIG_SCHEMA = {
        "$id": "https://tap.example/tap_boot/tests/rcv_profile.schema.json",
        "type": "object",
        "required": ["greeting"],
        "properties": {"greeting": {"type": "string", "minLength": 1, "title": "Greeting"}},
        "additionalProperties": False,
    }
    CONFIG_SCHEMA_VERSION = 1


def _app(label: str, settings: Any) -> Any:
    router = Router()

    @router.post("/thing", auth=Accepts("oauth_bearer"))
    def thing(request: Any) -> dict[str, str]:
        return {}

    return SimpleNamespace(
        label=label,
        name=f"fixtures.{label}",
        verbose_name=label.title(),
        get_api_router=lambda: router,
        api_route_preflight=lambda: [],
        api_route_settings=lambda: settings,
    )


@pytest.fixture
def routes(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    found = mounts_module.resolve_mounts([_app(LABEL, _ProfileSettings), _app(NO_SETTINGS, None)])
    monkeypatch.setattr(mounts_module, "installed_mounts", lambda: list(found))
    yield


def _profile(settings: dict[str, Any], *, component: str = LABEL) -> BootProfile:
    entry = ProfileConfiguration(
        entity_id=str(uuid.uuid7()),
        component_type="receiver",
        component=component,
        name="profiled",
        settings=settings,
        enabled=True,
    )
    return BootProfile(
        profile_id="receivertest", version=1, description="t", on_failure="abort", steps=(), configurations=(entry,)
    )


def _load(tmp_path: Path, entry: dict[str, Any]) -> dict[str, Any]:
    path = tmp_path / "receivertest.boot.json"
    path.write_text(
        json.dumps({"version": 1, "identity": _DEV_IDENTITY, "install": {"offline": False}, "description": "t", "configurations": [entry]})
    )
    return load_json_file(path, schema=_SCHEMA_PATH)  # type: ignore[no-any-return]


def _raw(**extra: Any) -> dict[str, Any]:
    return {"entity_id": str(uuid.uuid7()), "name": "n", "settings": {"greeting": "hi"}, "enabled": True, **extra}


class TestReceiverEntries:
    @pytest.mark.spec("req-tap-api-route-switch-5")
    def test_a_receiver_entry_is_read_and_validated_offline(self, routes: None, tmp_path: Path) -> None:
        profile = _parse("receivertest", _load(tmp_path, _raw(receiver=LABEL)))
        (entry,) = profile.configurations
        assert (entry.component_type, entry.component) == ("receiver", LABEL)
        assert _configuration_problems(profile) == []
        [problem] = _configuration_problems(_profile({"greeting": ""}))
        assert "settings.greeting" in problem

    def test_an_unswitched_label_is_named(self, routes: None) -> None:
        [problem] = _configuration_problems(_profile({"greeting": "hi"}, component="nosuchfix"))
        assert "no receiver is registered" in problem

    @pytest.mark.spec("req-tap-api-route-switch-5")
    def test_a_route_with_no_settings_takes_no_entry(self, routes: None) -> None:
        [problem] = _configuration_problems(_profile({}, component=NO_SETTINGS))
        assert "declares no settings" in problem

    @pytest.mark.parametrize("field", ["desired_state", "activated_history_id", "serving"])
    def test_an_entry_carrying_a_switch_or_activation_field_is_refused(self, tmp_path: Path, field: str) -> None:
        with pytest.raises(JsonFileError):
            _load(tmp_path, _raw(receiver=LABEL, **{field: 1}))

    def test_an_entry_naming_two_kinds_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(JsonFileError):
            _load(tmp_path, _raw(receiver=LABEL, action=LABEL))
