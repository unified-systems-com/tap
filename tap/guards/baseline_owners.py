"""Baseline-owner guard — `spec-dev-validation.md` (`req-dev-validation-baseline-owner`).

TAP-IMPLEMENTS: req-dev-validation-baseline-owner@36ca9468e385/a6cd5898d65a (enforcement) — the per-commit half: every
    ratchet baseline carries a well-formed `# Baseline-owner:` header.

Checks every committed line-per-entry baseline (`tap.baseline_owners.baseline_files`) and the
baseline of every core ceiling ratchet, wherever it lives, so a new core ratchet cannot skip the
rule by putting its baseline somewhere else. A baseline that does not exist fails too: it would
read as empty, owned by nobody. A ratchet defined outside this repository, or under `plugins/`,
is a plugin's and out of scope: "We never write things from plugins into core" (maintainer
ruling, 2026-11-29). Whether each cited issue is still open needs the network, so the nightly
`baseline-owners-nightly.yml` asks it.
"""

from __future__ import annotations

import inspect
from pathlib import Path

from tap.guards.base import REPO_ROOT, CeilingRatchet, Guard


def core_ratchet_baselines(ratchets: list[CeilingRatchet], repo_root: Path = REPO_ROOT) -> list[Path]:
    """The baseline of each ratchet whose defining module is this repository's own code (not `plugins/`)."""
    paths = []
    for ratchet in ratchets:
        source = Path(inspect.getfile(type(ratchet))).resolve()
        if source.is_relative_to(repo_root) and source.relative_to(repo_root).parts[0] != "plugins":
            paths.append(ratchet.baseline_path)
    return paths


class BaselineOwnersGuard(Guard):
    slug = "baseline-owners"
    map_row = "Ratchet-baseline ownership (every baseline carries a well-formed `# Baseline-owner:` header; openness is the nightly row)"
    rid = "req-dev-validation-baseline-owner"
    description = (
        "A ratchet baseline that cites no issue, or one that has since closed, becomes permanent by "
        "default: tap_viz froze ten plugin-route violations under tap#425, tap#425 closed for an "
        "unrelated fix, and the baseline stayed for months. Every baseline must name an owner issue."
    )

    def check(self) -> None:
        from tap.baseline_owners import baseline_files, header_problems
        from tap.guards.discovery import discover_guards

        ratchets = [g for g in discover_guards() if isinstance(g, CeilingRatchet)]
        listed = [p.resolve() for p in baseline_files()]
        # The nightly harvests `baseline_files()` only, so a core ratchet baseline outside that list
        # would be checked here for form but never asked about on GitHub.
        unlisted = [p for p in dict.fromkeys(p.resolve() for p in core_ratchet_baselines(ratchets)) if p not in listed]
        problems = header_problems(listed + unlisted) + [
            f"{p.relative_to(REPO_ROOT).as_posix() if p.is_relative_to(REPO_ROOT) else p}: a core ratchet reads "
            "this baseline, but it is not in `tap.baseline_owners.baseline_files()`, so the nightly would never "
            "check its owner; add it to `EXTRA_BASELINES`"
            for p in unlisted
        ]
        assert not problems, (  # nosec B101
            f"{len(problems)} ratchet baseline(s) without a well-formed owner (req-dev-validation-baseline-owner):\n  "
            + "\n  ".join(problems)
            + "\n\nEvery grandfathered violation names the open issue that owns it: cite an existing open "
            "issue, or file one tracking issue for the baseline."
        )
