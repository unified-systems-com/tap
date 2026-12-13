"""The collector-version check in plugin validation (req-tap-cares-collector-version rule 1).

Q91 (a): a missing or inherited COLLECTOR_VERSION is an INFO note, not a failure, until the
collector sweep (Issue# 1289 - tap) lands. A present but malformed constant fails now.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

import pytest

from tap_plugins.validate.service import ValidationResult, _check_collector_versions

pytestmark = pytest.mark.spec("req-tap-cares-collector-version")


class _Base:
    """A base class that declares the constant: a subclass only inherits it."""

    COLLECTOR_VERSION = 7


class _Declared(_Base):
    COLLECTOR_VERSION = 2


class _Undeclared:
    pass


class _Inherits(_Base):
    pass


class _Malformed:
    COLLECTOR_VERSION = "2"


class _Zero:
    COLLECTOR_VERSION = 0


def _run(collectors: dict[str, type]):
    manifest = SimpleNamespace(slug="fixture_plugin")
    result = ValidationResult(ok=True, level="loads", plugin_path="/plugin", strict=False)
    with mock.patch(
        "tap_cares.registry.collector_registry.all",
        return_value={"fixture_plugin": collectors},
    ):
        _check_collector_versions(manifest, result)
    (check,) = result.checks
    return check


class TestCollectorVersionCheck:
    def test_a_declared_positive_integer_passes(self):
        check = _run({"fixture_plugin:declared": _Declared})
        assert check.status == "pass"

    def test_a_class_with_no_constant_is_an_info_note_not_a_failure(self):
        # Q91 (a): a temporary softening of the spec's "fails"; the failure waits for the sweep.
        check = _run({"fixture_plugin:undeclared": _Undeclared})
        assert check.status == "pass"
        assert any("not yet a failure" in m.text for m in check.messages)
        assert check.details["undeclared"] == ["fixture_plugin:undeclared"]

    def test_an_inherited_constant_is_not_the_class_own_body(self):
        check = _run({"fixture_plugin:inherits": _Inherits})
        assert check.status == "pass"
        assert check.details["undeclared"] == ["fixture_plugin:inherits"]

    @pytest.mark.parametrize("cls", [_Malformed, _Zero], ids=["string", "zero"])
    def test_a_present_malformed_constant_fails_now(self, cls):
        check = _run({"fixture_plugin:bad": cls})
        assert check.status == "fail"

    def test_no_collectors_is_an_info_note(self):
        check = _run({})
        assert check.status == "pass"
        assert any("No collectors" in m.text for m in check.messages)


class TestRequireSwitch:
    """TAP_REQUIRE_COLLECTOR_VERSION=1 makes a missing or inherited constant fail (rule 1's acceptance criterion)."""

    def test_the_switch_on_fails_a_missing_constant(self, monkeypatch):
        monkeypatch.setenv("TAP_REQUIRE_COLLECTOR_VERSION", "1")
        check = _run({"fixture_plugin:undeclared": _Undeclared})
        assert check.status == "fail"
        assert check.details["required"] is True

    def test_the_switch_on_fails_an_inherited_constant(self, monkeypatch):
        monkeypatch.setenv("TAP_REQUIRE_COLLECTOR_VERSION", "1")
        assert _run({"fixture_plugin:inherits": _Inherits}).status == "fail"

    @pytest.mark.parametrize("value", ["0", "true", "yes", ""])
    def test_any_other_value_leaves_the_missing_constant_an_info_note(self, monkeypatch, value):
        monkeypatch.setenv("TAP_REQUIRE_COLLECTOR_VERSION", value)
        assert _run({"fixture_plugin:undeclared": _Undeclared}).status == "pass"

    def test_a_malformed_constant_fails_even_with_the_switch_off(self, monkeypatch):
        monkeypatch.delenv("TAP_REQUIRE_COLLECTOR_VERSION", raising=False)
        assert _run({"fixture_plugin:bad": _Malformed}).status == "fail"


class TestEmptyRegistry:
    """No collectors registered at validation time: nothing is inspected, and that is never a silent pass."""

    def test_an_empty_registry_is_reported_as_nothing_inspected(self, monkeypatch):
        monkeypatch.delenv("TAP_REQUIRE_COLLECTOR_VERSION", raising=False)
        check = _run({})
        assert check.status == "pass"
        assert any("none were inspected" in m.text for m in check.messages)

    def test_an_empty_registry_fails_under_the_switch(self, monkeypatch):
        monkeypatch.setenv("TAP_REQUIRE_COLLECTOR_VERSION", "1")
        assert _run({}).status == "fail"


class TestRealRegistryPath:
    """A plugin that declares a collector through the real registry has it inspected (no mock of .all)."""

    def test_a_declared_collector_without_the_constant_is_reported_from_the_real_registry(self, monkeypatch):
        from tap_cares.registry import collector_registry

        monkeypatch.delenv("TAP_REQUIRE_COLLECTOR_VERSION", raising=False)
        scope = "collector_version_real_fixture"
        before = {k: dict(v) for k, v in collector_registry.all().items()}
        collector_registry.register("undeclared_real", cast("Any", _Undeclared), scope=scope)
        try:
            manifest = SimpleNamespace(slug=scope)
            result = ValidationResult(ok=True, level="loads", plugin_path="/plugin", strict=False)
            _check_collector_versions(manifest, result)
            (check,) = result.checks
            assert check.status == "pass"
            assert (check.details or {})["undeclared"] == ["undeclared_real"]
            assert any("not yet a failure" in m.text for m in check.messages)
        finally:
            collector_registry._reset_for_testing(before)
