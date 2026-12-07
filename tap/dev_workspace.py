"""Host-runnable, pure-stdlib helper for ``spawn-session --dev-plugins``.

Derives a **mixed editable+git boot profile** from a base profile (the plugin
workspace of ``spec-dev-plugin-workspace.md``): each ``--dev-plugins`` slug is a
*selector into the base profile's ``install`` list*, not a source in itself. The
base profile is the source authority — every git install entry already carries the
exact ``source.url`` / ``source.rev`` / ``source.credential``. For each named slug we
clone that exact repo at that rev into ``<worktree>/_dev-plugins/<slug>`` and flip its
source ``git`` → ``editable`` (path → the nested checkout); every other plugin stays
git-pinned. The slug is never used to *derive* a URL (that would hardcode the org/naming
and break forks, renames, and cross-org product repos — ``req-dev-workspace-spawn-5``).

Host-runnable, pure stdlib (``json``/``subprocess``/``pathlib``), like ``tap.boot_pointer``:
``spawn-session.sh`` runs it venv-free after the worktree exists. It reuses
``boot_pointer``'s stdlib credential + ``GIT_ASKPASS`` helpers so the token never touches
the URL, argv, or filesystem.

Usage:
    python -m tap.dev_workspace --base-profile samsite --dev-plugins compliance_core \\
        --worktree /path/to/worktree
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tap.boot_naming import profile_path
from tap.boot_pointer import BootPointerError, _git_askpass, _resolve_token
from tap.git_invocation import run_git
from tap.install_credentials import InstallCredentialError, check_or_raise, entries_of
from tap.secrets_root import for_host_tool as host_tool_secrets_root

#: Nested location (under the harness worktree, gitignored) for editable dev-plugin
#: checkouts — the "nested first-cut" decision (spec-dev-plugin-workspace.md).
DEV_PLUGINS_DIR = "_dev-plugins"

#: The profile that carries the baseline fixture vocabulary's pins — the url/rev of each
#: plugin the core suite builds its fixtures from. This module reads them from its install
#: list rather than restating them (`req-dev-workspace-spawn-9`). `core_dev` also installs
#: fixtures the core suites test but plugin workspaces do not need (gryphon_playground,
#: validation_sample; tap#1753), so WHICH entries count as the baseline is
#: :data:`BASELINE_SLUGS`, not the whole list.
BASELINE_PROFILE_ID = "core_dev"

#: Which of the baseline profile's entries are the baseline vocabulary. The in-container half
#: of the same fact is `tap.plugin_testing.BASELINE_PLUGIN_SLUGS` — a separate statement only
#: because this module is host-runnable stdlib-only and cannot import that one; the two are
#: held together by `test_baseline_declarations_agree`.
BASELINE_SLUGS: tuple[str, ...] = ("grid_fixtures",)


class DevWorkspaceError(Exception):
    """Raised on an unresolvable slug, a non-git source, or a clone failure."""


@dataclass(frozen=True)
class CloneSpec:
    """A dev plugin to clone editable: the git source resolved from the base profile."""

    slug: str
    url: str
    rev: str
    credential: str | None


def baseline_entries(boot_dir: Path) -> list[dict[str, Any]]:
    """The baseline fixture-vocabulary install entries, read from the profile that pins them.

    Only the :data:`BASELINE_SLUGS` entries count: ``core_dev`` installs more fixtures than a
    plugin workspace needs. Reading the entries here keeps each pin stated once: bumping the
    fixture version stays a one-line edit to that profile. A missing/unreadable profile yields no entries rather than
    raising — a workspace is still usable without the core suite, and the collection-time gate
    (``req-dev-validation-baseline-vocabulary``) is what says so out loud.
    """
    try:
        with open(profile_path(boot_dir, BASELINE_PROFILE_ID), encoding="utf-8") as fh:
            declared = json.load(fh)
    except (OSError, ValueError):
        return []
    entries = declared.get("install", {}).get("plugins", [])
    return [e for e in entries if isinstance(e, dict) and e.get("slug") in BASELINE_SLUGS]


def derive_profile(
    profile: dict[str, Any],
    dev_slugs: list[str],
    baseline: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[CloneSpec]]:
    """Return (derived profile, clone specs) for a base profile + the slugs to make editable.

    The returned profile is a deep copy with each named git-sourced slug flipped to an
    ``editable`` source at ``_dev-plugins/<slug>``. A slug already ``editable``/``path`` is
    left as-is (idempotent, no clone). Raises ``DevWorkspaceError`` if a named slug is absent
    from the base profile's install list, or present but not a git/editable source.

    *baseline* entries (``req-dev-workspace-spawn-9``) are spliced in **first** for any slug the
    base profile lacks: a dev workspace exists to run tests against, and the core suites cannot
    run without the fixture vocabulary. Prepended because these are depended upon — the
    dependency-consistency gate fails a dependency ordered after its dependent. Slugs already
    present are left untouched, so deriving from ``core_dev``/``soak``/``core_ci`` is a no-op,
    and they stay git-sourced (no extra clone at spawn; pre-boot installs them like any entry).
    """
    derived = copy.deepcopy(profile)
    install = derived.setdefault("install", {})
    plugins = install.setdefault("plugins", [])
    present = {p.get("slug") for p in plugins}
    missing_baseline = [copy.deepcopy(e) for e in (baseline or []) if e.get("slug") not in present]
    if missing_baseline:
        plugins[:0] = missing_baseline
    by_slug = {p.get("slug"): p for p in plugins}

    specs: list[CloneSpec] = []
    for slug in dev_slugs:
        entry = by_slug.get(slug)
        if entry is None:
            available = ", ".join(sorted(s for s in by_slug if s)) or "(none)"
            raise DevWorkspaceError(
                f"--dev-plugins slug '{slug}' is not a plugin in the base profile's install list "
                f"[{available}]. A dev plugin must already be declared in the profile you are "
                f"overriding — the profile is the source authority for its url/rev/credential."
            )
        source = entry.get("source", {})
        stype = source.get("type")
        if stype in ("editable", "path"):
            # Already local in the base profile — nothing to resolve or clone.
            continue
        if stype != "git":
            raise DevWorkspaceError(
                f"--dev-plugins slug '{slug}' has source type '{stype}', expected 'git' (or already "
                f"editable). Only a git-sourced plugin can be resolved to a clone URL."
            )
        url = source.get("url")
        rev = source.get("rev")
        if not url or not rev:
            raise DevWorkspaceError(
                f"--dev-plugins slug '{slug}' git source is missing url/rev (url={url!r}, rev={rev!r})."
            )
        specs.append(CloneSpec(slug=slug, url=url, rev=rev, credential=source.get("credential")))
        entry["source"] = {"type": "editable", "path": f"{DEV_PLUGINS_DIR}/{slug}"}

    base_desc = derived.get("description", "")
    derived["description"] = f"[dev workspace] editable: {', '.join(dev_slugs)} — {base_desc}"
    return derived, specs


def _run_git(args: list[str], env: dict[str, str]) -> None:
    """Run git for the dev-workspace clone, raising DevWorkspaceError on failure."""
    run_git(args, env, error_cls=DevWorkspaceError)


def clone_editable(spec: CloneSpec, worktree: Path, secrets_root: Path | None) -> Path:
    """Clone *spec* into ``<worktree>/_dev-plugins/<slug>`` at its rev. Idempotent.

    A blobless clone + ``checkout <rev>`` gives a real working tree at the pinned rev while
    staying light, and resolves a tag, branch, or commit sha uniformly. The credential (a
    private repo's read-only PAT) is fed via ``GIT_ASKPASS`` — never the URL or argv.
    """
    dest = worktree / DEV_PLUGINS_DIR / spec.slug
    if dest.exists():
        return dest  # reuse an existing checkout — do not clobber the developer's work
    dest.parent.mkdir(parents=True, exist_ok=True)

    token_tuple = _resolve_token(spec.credential, secrets_root)
    with _git_askpass(token_tuple) as overlay:
        env = {**os.environ, **overlay}
        _run_git(["clone", "--filter=blob:none", "--no-checkout", spec.url, str(dest)], env)
        _run_git(["-C", str(dest), "checkout", spec.rev], env)
    return dest


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tap.dev_workspace",
        description="Derive a mixed editable+git boot profile for a plugin dev workspace.",
    )
    parser.add_argument("--base-profile", required=True, help="base profile id (boot/<id>.boot.json in the worktree)")
    parser.add_argument("--dev-plugins", required=True, help="comma-separated plugin slugs to make editable")
    parser.add_argument("--worktree", required=True, type=Path, help="the session worktree root")
    parser.add_argument(
        "--secrets-root",
        type=Path,
        default=None,
        help="secrets root for resolving credentials (default: $TAP_SECRETS_ROOT or ~/tap-secrets)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    worktree = args.worktree.resolve()

    base_path = profile_path(worktree / "boot", args.base_profile)
    if not base_path.is_file():
        print(f"error: base profile not found: {base_path}", file=sys.stderr)
        return 1

    dev_slugs = [s.strip() for s in args.dev_plugins.split(",") if s.strip()]
    if not dev_slugs:
        print("error: --dev-plugins is empty", file=sys.stderr)
        return 1

    try:
        profile = json.loads(base_path.read_text(encoding="utf-8"))
        # Slug resolution first: a typo'd --dev-plugins slug is a USAGE error about the
        # command, and must not be reported as an environment problem. Touches no network.
        derived, specs = derive_profile(profile, dev_slugs, baseline_entries(worktree / "boot"))
        # Then enumerate-first credentials, before the first clone
        # (req-tap-plugin-arch-source-secret-7). The BASE profile's set, not the derived
        # one: a slug flipped to editable still needs its credential to be CLONED here, and
        # the entries left git-pinned still need theirs in-container. Without this the first
        # unsatisfiable credential aborted mid-derivation — after the network work of the
        # clones before it, naming only itself and neither way out.
        secrets_root = host_tool_secrets_root(args.secrets_root)
        check_or_raise(entries_of(profile), secrets_root, profile_id=args.base_profile)
        for spec in specs:
            clone_editable(spec, worktree, secrets_root)
    except (DevWorkspaceError, BootPointerError, InstallCredentialError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    out_id = f"{args.base_profile}__dev"
    out_path = profile_path(worktree / "boot", out_id)
    out_path.write_text(json.dumps(derived, indent=2) + "\n", encoding="utf-8")

    # stdout carries ONLY the staged profile path (spawn reads it to set BOOT_PROFILE).
    print(out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
