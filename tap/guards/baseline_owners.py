"""Baseline-owner guard — `spec-dev-validation.md` (`req-dev-validation-baseline-owner`).

TAP-IMPLEMENTS: req-dev-validation-baseline-owner@bd03c64d09a5/5bb318c601de (enforcement) — the per-commit half: every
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

from tap.guards.base import REPO_ROOT, CeilingRatchet, Guard


class BaselineOwnersGuard(Guard):
    slug = "baseline-owners"
    map_row = "Ratchet-baseline ownership (every entry cites an open issue)"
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

        registered = set(text_baselines(REPO_ROOT))
        for guard in discover_guards():
            if not isinstance(guard, CeilingRatchet):
                continue
            try:
                rel = guard.baseline_path.resolve().relative_to(REPO_ROOT).as_posix()
            except ValueError:
                continue  # an installed plugin's baseline, outside this repository
            if rel.startswith("plugins/") or rel in registered:
                continue
            messages.append(
                f"{rel}: the `{guard.slug}` ratchet reads this baseline, but tap.baseline_owners does not "
                "register it. Add it to EXTRA_TEXT_BASELINES (or move it into tap/guards/baselines/)."
            )

        assert not messages, (  # nosec B101
            f"{len(messages)} ratchet baseline(s) without a well-formed owner "
            "(req-dev-validation-baseline-owner):\n  "
            + "\n  ".join(messages)
            + "\n\nEvery grandfathered violation names the open issue that owns it. Cite an existing open "
            "issue, or file one tracking issue per baseline describing the drain."
        )
