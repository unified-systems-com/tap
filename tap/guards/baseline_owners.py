"""Baseline-owner guard — `spec-dev-validation.md` (`req-dev-validation-baseline-owner`).

TAP-IMPLEMENTS: req-dev-validation-baseline-owner@4db70eaedfa6/756e6fccbb05 (enforcement) — the per-commit half: every
    ratchet baseline declares a well-formed owner issue.

A grandfathered violation must always be owned and visible. This guard is the offline half of
that rule: every registered baseline (`tap.baseline_owners`) declares its owner explicitly, as
a per-entry citation or a file-wide tracking issue, and every citation is a full
`owner/repo#n`. It also holds the registry to the guards: a core ceiling ratchet whose
baseline file the registry does not know fails here, so a new baseline cannot skip ownership.

Whether each cited issue is still open needs the network, so it is not asked here. The nightly
`baseline-owners-nightly.yml` asks it (`python -m tap.baseline_owners --resolve`).

Plugin-owned baselines (under `plugins/`, or in a plugin's own repository) are out of scope:
core records nothing about plugins (Q96).
"""

from __future__ import annotations

import importlib.util
from collections.abc import Callable, Iterable
from pathlib import Path

from tap.guards.base import REPO_ROOT, CeilingRatchet, Guard

#: The manifest that makes a directory a TAP plugin package (`tap.source_scan`, `tap_plugins`).
_PLUGIN_MANIFEST = "tap-plugin.toml"


def installed_plugin_dir(module: str) -> Path | None:
    """The package directory of the installed plugin that defines `module`, or None.

    Positive identification only: `module` is in the plugin namespace (`tap_plugin.<slug>…`),
    that package imports from a real directory, and the directory carries `tap-plugin.toml`.
    """
    parts = module.split(".")
    if len(parts) < 2 or parts[0] != "tap_plugin":
        return None
    spec = importlib.util.find_spec(".".join(parts[:2]))
    for location in (spec.submodule_search_locations or []) if spec else []:
        directory = Path(location).resolve()
        if (directory / _PLUGIN_MANIFEST).is_file():
            return directory
    return None


def _in_repo_plugin_root(rel: str, repo_root: Path) -> bool:
    """True when `rel` sits under `plugins/<slug>/` and that directory is a plugin (its manifest is there)."""
    parts = rel.split("/")
    if len(parts) < 3 or parts[0] != "plugins":
        return False
    root = repo_root / "plugins" / parts[1]
    return (root / _PLUGIN_MANIFEST).is_file() or (root / "tap_plugin" / parts[1] / _PLUGIN_MANIFEST).is_file()


def ratchet_registry_problems(
    ratchets: Iterable[tuple[str, str, Path]],
    *,
    repo_root: Path,
    registered: set[str],
    plugin_dir: Callable[[str], Path | None] = installed_plugin_dir,
) -> list[str]:
    """Each ceiling ratchet (slug, defining module, baseline path) whose baseline escapes the rule.

    Fail closed (req-dev-validation-baseline-owner-5). A baseline is exempt only when it is
    positively a plugin's: in this repository, under a `plugins/<slug>/` directory carrying a
    plugin manifest; outside it, inside the installed package directory of the plugin whose
    module defines the guard (`installed_plugin_dir`). Any other path outside the repository
    fails, and an in-repo baseline the registry does not know fails. A baseline file that does
    not exist fails first, before any exemption, a plugin's included: a missing file would read
    as an empty baseline, owned by nobody.
    """
    problems: list[str] = []
    for slug, module, path in ratchets:
        resolved = path.resolve()
        try:
            rel: str | None = resolved.relative_to(repo_root.resolve()).as_posix()
        except ValueError:
            rel = None
        if not resolved.is_file():
            problems.append(
                f"{rel or resolved}: the `{slug}` ratchet reads a baseline that does not exist. Create it "
                "with a `# Baseline-owner:` header (an empty per-entry baseline is the strict state)."
            )
            continue
        if rel is None:
            owner = plugin_dir(module)
            if owner is not None and resolved.is_relative_to(owner):
                continue
            problems.append(
                f"{resolved}: the `{slug}` ratchet reads a baseline outside this repository that is not "
                f"inside the installed plugin package defining it ({module}); it cannot be held to an owner."
            )
            continue
        if _in_repo_plugin_root(rel, repo_root):
            continue
        if rel not in registered:
            problems.append(
                f"{rel}: the `{slug}` ratchet reads this baseline, but tap.baseline_owners does not "
                "register it. Add it to EXTRA_TEXT_BASELINES (or move it into tap/guards/baselines/)."
            )
    return problems


class BaselineOwnersGuard(Guard):
    slug = "baseline-owners"
    map_row = "Ratchet-baseline ownership (every baseline cites a well-formed owner issue; openness is the nightly row)"
    rid = "req-dev-validation-baseline-owner"
    description = (
        "A ratchet baseline that cites no issue, or one that has since closed, becomes permanent by "
        "default: tap_viz froze ten plugin-route violations under tap#425, tap#425 closed for an "
        "unrelated fix, and the baseline stayed for months. Every baseline must name an owner issue."
    )

    def check(self) -> None:
        from tap.baseline_owners import check_offline, text_baselines
        from tap.guards.discovery import discover_guards

        messages = [str(problem) for problem in check_offline(REPO_ROOT)]

        ratchets = [
            (guard.slug, type(guard).__module__, guard.baseline_path)
            for guard in discover_guards()
            if isinstance(guard, CeilingRatchet)
        ]
        messages += ratchet_registry_problems(ratchets, repo_root=REPO_ROOT, registered=set(text_baselines(REPO_ROOT)))

        assert not messages, (  # nosec B101
            f"{len(messages)} ratchet baseline(s) without a well-formed owner "
            "(req-dev-validation-baseline-owner):\n  "
            + "\n  ".join(messages)
            + "\n\nEvery grandfathered violation names the open issue that owns it. Cite an existing open "
            "issue, or file one tracking issue per baseline describing the drain."
        )
