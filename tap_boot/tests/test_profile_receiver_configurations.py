"""A boot profile's run configuration of a receiver (req-tap-cares-receiver-amendments, -activation-1).

A `configurations` entry may name a configurable receiver with `receiver`; it is validated offline
against the receiver's declaration like any other entry, and it can never activate the receiver: the
schema admits no activation field, and a configuration installs inactive.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

import pytest

from tap.jsonfiles import JsonFileError, load_json_file
from tap.pytest_harness import isolated_registry
from tap_boot.orchestrator import _configuration_problems
from tap_boot.profile import _SCHEMA_PATH, BootProfile, ProfileConfiguration, _parse
from tap_cares.receivers.base import NO_REQUIRED_SETTINGS, NO_SECRETS, NO_SELF_TEST, NO_SERVED_CODE, ReceiverBase
from tap_cares.receivers.registry import receiver_registry, register_receiver
from tap_cares.tests.receiver_kit import HeaderAuthenticator

# Every record declares its identity (tap#1731); these tests are about other sections, so they take
# the development declaration.
_DEV_IDENTITY = {"grid_id": "environment", "secret_key": "environment"}

SCOPE = "tap_boot.tests.rcv"
KEY = f"{SCOPE}:configured"


class ProfileReceiver(ReceiverBase):
    """A configurable test receiver: a greeting setting, nothing else."""

    RECEIVER_VERSION = 1
    PROTOCOL = "https"
    PROTOCOL_CONFIG: ClassVar[dict[str, Any]] = {"path": "/rcv-profile", "methods": ["POST"], "resource": False}
    AUTHENTICATOR = HeaderAuthenticator
    ROLE = "tap_cares.receiver"
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = {
        "$id": "https://tap.example/tap_boot/tests/rcv_profile.schema.json",
        "type": "object",
        "required": ["greeting"],
        "properties": {"greeting": {"type": "string", "minLength": 1, "title": "Greeting"}},
        "additionalProperties": False,
    }
    CONFIG_SCHEMA_VERSION = 1
    SECRETS = NO_SECRETS
    SELF_TEST = NO_SELF_TEST
    REQUIRED_SETTINGS = NO_REQUIRED_SETTINGS
    SERVED_CODE = NO_SERVED_CODE
    LABELS = frozenset()

    def handle(self, ctx: Any) -> None:
        ctx.answer(204, content_type="text/plain")


@pytest.fixture
def receivers() -> Iterator[None]:
    with isolated_registry(receiver_registry):
        register_receiver("configured", ProfileReceiver, scope=SCOPE, name="Profile receiver", description="d")
        yield


def _profile(settings: dict[str, Any]) -> BootProfile:
    entry = ProfileConfiguration(
        entity_id=str(uuid.uuid7()),
        component_type="receiver",
        component=KEY,
        name="profiled",
        settings=settings,
        enabled=True,
    )
    return BootProfile(
        profile_id="receivertest", version=1, description="t", on_failure="abort", steps=(), configurations=(entry,)
    )


def _load(tmp_path: Path, entry: dict[str, Any]) -> dict[str, Any]:
    path = tmp_path / "receivertest.boot.json"
    path.write_text(json.dumps({"version": 1, "identity": _DEV_IDENTITY, "description": "t", "configurations": [entry]}))
    return load_json_file(path, schema=_SCHEMA_PATH)  # type: ignore[no-any-return]


def _raw(**extra: Any) -> dict[str, Any]:
    return {"entity_id": str(uuid.uuid7()), "name": "n", "settings": {"greeting": "hi"}, "enabled": True, **extra}


class TestReceiverEntries:
    def test_a_receiver_entry_is_read_and_validated_offline(self, receivers: None, tmp_path: Path) -> None:
        profile = _parse("receivertest", _load(tmp_path, _raw(receiver=KEY)))
        (entry,) = profile.configurations
        assert (entry.component_type, entry.component) == ("receiver", KEY)
        assert _configuration_problems(profile) == []
        [problem] = _configuration_problems(_profile({"greeting": ""}))
        assert "settings.greeting" in problem

    def test_an_unregistered_receiver_is_named(self, receivers: None) -> None:
        profile = _profile({"greeting": "hi"})
        with isolated_registry(receiver_registry):
            [problem] = _configuration_problems(profile)
        assert "no receiver is registered" in problem

    @pytest.mark.spec("req-tap-cares-receiver-activation-1")
    @pytest.mark.parametrize("field", ["desired_state", "activated_history_id"])
    def test_an_entry_carrying_an_activation_field_is_refused(self, tmp_path: Path, field: str) -> None:
        with pytest.raises(JsonFileError):
            _load(tmp_path, _raw(receiver=KEY, **{field: "active" if field == "desired_state" else 1}))

    def test_an_entry_naming_two_kinds_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(JsonFileError):
            _load(tmp_path, _raw(receiver=KEY, action=KEY))
