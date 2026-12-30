"""The release PR bumps tap's own version in uv.lock itself.

No spec marker: req-cicd-product-releases is traced `non-python` (the release-please workflow and
its config are the implementation), so these guard its config rather than claim evidence for it.

uv.lock records core's OWN version (`[[package]] name = "tap"`), so a release PR that bumps only
pyproject.toml leaves the lock stale and `uv lock --check` fails. release-please updates it as an
extra file, in the same commit as the pyproject bump, so no second writer is needed on the
release PR (the org-bots fork bot has no write access to push one).

The jsonpath reads `name.value` because release-please's TOML updater parses with position
wrappers: every scalar is `{start, end, value}`, so `@.name=='tap'` matches nothing. Verified
2026-09-27 against the release-please CLI pinned in org-bots: the path changes exactly one line
of uv.lock, tap's version, and nothing else.
"""

from __future__ import annotations

import importlib.util
import json
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCK_JSONPATH = "$.package[?(@.name.value==='tap')].version"

# The version forms a release may carry are defined once, by the script the release workflow runs.
_SPEC = importlib.util.spec_from_file_location("release_candidate", REPO_ROOT / "scripts" / "release_candidate.py")
assert _SPEC and _SPEC.loader
candidate = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(candidate)


def test_the_release_config_bumps_taps_own_version_in_uv_lock() -> None:
    config = json.loads((REPO_ROOT / "release-please-config.json").read_text())
    extras = config["packages"]["."]["extra-files"]
    assert {"type": "toml", "path": "uv.lock", "jsonpath": LOCK_JSONPATH} in extras


def test_uv_lock_names_exactly_one_tap_package_at_the_pyproject_version() -> None:
    """The jsonpath selects by name, so there must be exactly one `tap` entry, and today it must
    already agree with pyproject: the release PR moves both together from a coherent start."""
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text())
    taps = [p for p in lock["package"] if p["name"] == "tap"]
    assert len(taps) == 1
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())["project"]
    assert taps[0]["version"] == project["version"]
    assert candidate.VERSION.fullmatch(project["version"])


@pytest.mark.parametrize(
    ("version", "accepted"),
    [
        ("0.10.0", True),
        ("0.10.0-rc.1", True),
        ("0.10.0-rc.12", True),
        ("0.10.0rc1", False),
        ("0.10.0-rc.0", False),
        ("0.10.0-rc", False),
        ("0.10", False),
        ("v0.10.0", False),
    ],
)
def test_the_version_form_is_a_release_or_a_release_candidate(version: str, accepted: bool) -> None:
    """The check above takes a release (X.Y.Z) and a candidate (X.Y.Z-rc.N) as the release PR
    writes them, and nothing else: uv.lock and pyproject carry the candidate form as written."""
    assert bool(candidate.VERSION.fullmatch(version)) is accepted
