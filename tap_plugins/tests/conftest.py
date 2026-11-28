"""Shared fixtures for the plugin-validation suites."""

from __future__ import annotations

import pytest

from tap.compat_floor import COMPAT_FLOOR


@pytest.fixture
def core_at_floor(monkeypatch: pytest.MonkeyPatch) -> str:
    """Resolve the harness core as the compatibility floor's release.

    The ``validation_sample`` fixture declares ``requires_tap = ">=COMPAT_FLOOR"``, as every plugin
    must (``req-tap-plugin-extdev-compat-floor-4``), and the validator checks that range against
    the harness core. Until the floor's release is cut, this tree's own version is older than the
    floor, so a suite that validates the fixture end to end resolves the core as the floor.
    """
    monkeypatch.setattr("tap.core_version.core_tap_version", lambda: COMPAT_FLOOR)
    return COMPAT_FLOOR
