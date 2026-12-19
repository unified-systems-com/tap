"""Renovate's lock-file-maintenance branch must not be rate-limited (tap#625).

`pyproject.toml` pins RANGES by policy, so a satisfied range needs no manifest edit and every
in-range update for the whole `uv.lock` closure can only arrive through one branch:
`lockFileMaintenance`. `wolfi-base` rotates its digest daily, so the base-image group
regenerates an update every run and takes the PR-creation budget first — the lock refresh was
pushed out every day and the Python closure sat frozen from 2026-08-15 to 2026-09-19, with
Renovate green the whole time.

A limit of `0` inside the `lockFileMaintenance` block makes that branch unlimited (Renovate
merges the block onto the branch's own upgrade before evaluating limits) — the same mechanism
that lets `vulnerabilityAlerts` bypass repo-wide limits by default.

This is config, so nothing else in the repo asserts it; without this test the exemption can be
removed by a tidy-up and the freeze returns silently, which is exactly how it arrived.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from tap.guards.base import REPO_ROOT

RENOVATE_CONFIG = REPO_ROOT / "renovate.json5"


def _load_json5(path: Path) -> dict[str, Any]:
    """Parse the subset of JSON5 this config uses: `//` comments, unquoted keys, trailing commas.

    A dependency for one config file is not worth it; if this ever fails to parse, the
    assertion below says so rather than silently passing on an empty dict.
    """
    raw = path.read_text(encoding="utf-8")
    without_comments = re.sub(r"(?<!:)//[^\n]*", "", raw)
    quoted_keys = re.sub(r"(?m)^(\s*)([A-Za-z_$][\w$]*)\s*:", r'\1"\2":', without_comments)
    no_trailing_commas = re.sub(r",(\s*[}\]])", r"\1", quoted_keys)
    parsed: Any = json.loads(no_trailing_commas)
    assert isinstance(parsed, dict), f"{path.name} did not parse to an object"
    return parsed


@pytest.fixture(scope="module")
def config() -> dict[str, Any]:
    return _load_json5(RENOVATE_CONFIG)


def test_lock_file_maintenance_is_enabled(config) -> None:
    assert config.get("lockFileMaintenance", {}).get("enabled") is True, (
        "lockFileMaintenance is how EVERY in-range update reaches uv.lock under the "
        "major-bound range policy; disabled, the Python closure freezes (tap#625)."
    )


@pytest.mark.parametrize("limit", ["prConcurrentLimit", "prHourlyLimit"])
def test_lock_file_maintenance_is_exempt_from_pr_limits(config, limit) -> None:
    value = config.get("lockFileMaintenance", {}).get(limit)
    assert value == 0, (
        f"lockFileMaintenance.{limit} must be 0 (unlimited for this branch). Without it the "
        f"daily wolfi-base digest rotation takes the PR budget every run and the lock refresh "
        f"is never created — the Python closure was frozen 2026-08-15..2026-09-19 that way "
        f"(tap#625). Renovate uses this same mechanism for vulnerabilityAlerts by default."
    )


def test_the_range_policy_that_makes_this_load_bearing_still_holds() -> None:
    """If deps ever stop being range-pinned, this exemption's rationale changes — say so here."""
    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'"django>=\d', pyproject), (
        "django is no longer range-pinned in pyproject.toml: re-read tap#625 before assuming "
        "lockFileMaintenance is still the only path for in-range updates."
    )


class TestBootRecordPinsAreWatched:
    """tap#635: nothing watched `boot/*.boot.json`, and github_core sat six minors stale.

    The custom manager only runs if `custom.regex` is in `enabledManagers` — a repo-level
    list silently overrides a global config, so omitting it looks exactly like "no updates
    available" (proven in the spike). And a manager whose pattern stops matching reports
    nothing, forever, with no error: the presence-not-correctness failure of this feature.
    """

    def test_custom_regex_manager_is_enabled(self, config) -> None:
        assert "custom.regex" in config.get("enabledManagers", []), (
            "without `custom.regex` in enabledManagers the customManagers block never runs "
            "and the boot pins go unwatched again (tap#635)."
        )

    def test_a_manager_covers_the_boot_records(self, config) -> None:
        patterns = [m for m in config.get("customManagers", []) if "boot" in str(m.get("managerFilePatterns"))]
        assert patterns, "no customManager matches boot/*.boot.json (tap#635)"

    def test_the_pattern_still_matches_every_committed_git_pin(self, config) -> None:
        """Count the pins in the tree, then require the manager to find all of them."""
        manager = next(m for m in config["customManagers"] if "boot" in str(m.get("managerFilePatterns")))
        # Renovate's regexes are JavaScript; Python spells named groups `(?P<name>`.
        pattern = re.compile(manager["matchStrings"][0].replace("(?<", "(?P<"))
        declared = matched = 0
        for path in sorted((REPO_ROOT / "boot").glob("*.boot.json")):
            profile = json.loads(path.read_text(encoding="utf-8"))
            declared += sum(
                1
                for entry in (profile.get("install") or {}).get("plugins", [])
                if (entry.get("source") or {}).get("type") == "git" and (entry["source"].get("commit"))
            )
            matched += len(pattern.findall(path.read_text(encoding="utf-8")))
        assert declared, "no commit-pinned git sources found in boot/ — has the pin shape moved?"
        assert matched == declared, (
            f"the Renovate manager matches {matched} of {declared} commit-pinned git sources in "
            f"boot/. A pattern that stops matching reports no updates forever, silently (tap#635)."
        )


def _name_matches(pattern: str, package: str) -> bool | None:
    """Exact names and a trailing `/**` prefix glob; None for any other glob or `/regex/` form."""
    if pattern.endswith("/**") and not any(c in pattern[:-3] for c in "*?[]{}!"):
        return package.startswith(pattern[:-2])
    if pattern.startswith(("/", "!")) or any(c in pattern for c in "*?[]{}"):
        return None
    return package == pattern


def _rules_for(config: dict[str, Any], manager: str, datasource: str, package: str) -> list[dict[str, Any]]:
    """The packageRules that select one dependency, in file order (later rules win in Renovate).

    Evaluates `matchManagers`, `matchDatasources` and `matchPackageNames` (exact names or a
    trailing `/**` prefix glob). A rule those selectors do not rule out, but which carries any
    other `match*`/`exclude*` selector or a name pattern this helper cannot evaluate, FAILS
    the test rather than being skipped: such a rule may select this dependency (for example a
    later `matchUpdateTypes: ["minor"]` rule regrouping it), and skipping it would pass blind.
    """
    known = {"matchPackageNames", "matchManagers", "matchDatasources"}
    selected = []
    for rule in config.get("packageRules", []):
        if "matchManagers" in rule and manager not in rule["matchManagers"]:
            continue
        if "matchDatasources" in rule and datasource not in rule["matchDatasources"]:
            continue
        names = rule.get("matchPackageNames")
        if names is not None:
            verdicts = [_name_matches(n, package) for n in names]
            if None in verdicts:
                pytest.fail(f"cannot evaluate matchPackageNames {names} for {package}; extend _rules_for")
            if not any(verdicts):
                continue
        unknown = sorted(k for k in rule if k.startswith(("match", "exclude")) and k not in known)
        if unknown:
            pytest.fail(f"a packageRule that may select {package} uses {unknown}; extend _rules_for to evaluate it")
        selected.append(rule)
    return selected


def test_uv_is_grouped_apart_from_the_daily_digest_refresh(config) -> None:
    """A uv minor must never ride the base-image digest group (tap#2019).

    pyproject's `[tool.uv] required-version` bounds uv to one minor, so a uv minor folded into
    the daily wolfi-base PR failed every image build at `uv sync --frozen` and blocked the
    digest refresh with it.
    """
    rules = _rules_for(config, "dockerfile", "docker", "ghcr.io/astral-sh/uv")
    groups = [rule["groupName"] for rule in rules if "groupName" in rule]
    assert groups, "no packageRule gives the uv binary a group"
    assert groups[-1] != "base-image digests", (
        "the last rule grouping ghcr.io/astral-sh/uv puts it in the base-image digest PR; "
        "a uv minor there fails every image build against required-version (tap#2019)"
    )
    assert not any(
        rule.get("enabled") is False or "allowedVersions" in rule for rule in rules
    ), "uv updates must stay visible: disabling or capping them hides the next minor"
    wolfi = _rules_for(config, "dockerfile", "docker", "cgr.dev/chainguard/wolfi-base")
    assert [r["groupName"] for r in wolfi if "groupName" in r][-1] == "base-image digests"
