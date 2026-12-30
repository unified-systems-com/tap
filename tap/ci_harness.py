"""Resolve the core harness a plugin's per-repo CI runs against — the plugin's declared floor.

``req-tap-plugin-extdev-repo-ci-7``: a plugin PR's boot-and-test checks out core AT the lower
bound of the plugin's ``requires_tap`` range, because a harness above the floor does not prove
the floor. A plugin that wants a newer core narrows its claim by raising the floor. The harness
is therefore a *released* core (tag ``v<floor>``), resolved to a commit SHA so the run is
reproducible and the summary can say which core it was. The tag is ``v`` plus the floor **as the
manifest writes it**: a release candidate is tagged ``vX.Y.Z-rc.N`` (tap#2202), so a plugin that
floors on one writes ``requires_tap = ">=X.Y.Z-rc.N"``. The PEP 440 spelling of the same version
(``X.Y.ZrcN``) names no tag and is refused as not released. ``--override`` is the one other road —
the nightly's ``main`` (a compatibility forecast, a different question) and debugging — never a
PR default.

TAP's compatibility floor (``tap.compat_floor.COMPAT_FLOOR``) holds both roads: a ``requires_tap``
floor below it is refused with the reason, and so is an override that names a release tag
(``vX.Y.Z``, the nightly's release row) below it. A branch or SHA override, such as ``main`` or a
candidate branch tested before the floor's release exists, names no release and is not compared.

Stdlib + ``packaging`` only: it runs on a bare runner before core is on the path (the same
constraint as ``tap.core_version`` and ``tap.compat_floor``, whose parsers this reuses).

Usage:
    python -m tap.ci_harness --manifest tap_plugin/<slug>/tap-plugin.toml --repo owner/tap
    python -m tap.ci_harness --manifest … --repo owner/tap --override main

Prints ``key=value`` lines (``ref``, ``source``, ``floor``) to stdout and, when
``$GITHUB_OUTPUT`` is set, appends them there. Exit 1 with the reason on stderr when no floor
is declared, the floor or a release override is below the compatibility floor, the floor is not a
released core, or the override does not resolve.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path

from tap.compat_floor import COMPAT_FLOOR, FloorError, is_below_floor, lower_bound
from tap.git_invocation import run_git

# A release tag as an override names a core release, which the floor holds to the same minimum. A
# release candidate's tag (``vX.Y.Z-rc.N``, tap#2202) names one too and is held the same way.
_RELEASE_TAG_RE = re.compile(r"^v(\d+\.\d+\.\d+(?:-rc\.[1-9]\d*)?)$")
# A git ref we are willing to hand to `git ls-remote`: tag / branch / SHA characters only,
# never leading `-` (an option) and never `..` / control characters. Anything else is an
# injection attempt or a typo; both are refused with the value printed.
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}/[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_MANIFEST_NAME = "tap-plugin.toml"
_REMOTE_RE = re.compile(r"^https://[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9._-]+)+(?:\.git)?$")


class HarnessResolutionError(Exception):
    """The harness for this plugin cannot be determined; the message says why."""


def floor_of(requires_tap: str) -> str:
    """Return the lower-bound version named by a ``requires_tap`` specifier.

    The floor is the version of the ``>=`` (or ``==`` / ``~=``) clause, read by
    ``tap.compat_floor.lower_bound``. A range with no lower bound (``<0.2``) names no core to test
    against and is refused; so is a range with two (``>=0.1.2,>=0.1.4`` is a contradiction the
    author should resolve, not the lane).
    """
    try:
        return lower_bound(requires_tap)
    except FloorError as exc:
        raise HarnessResolutionError(str(exc)) from exc


def _refuse_below_floor(version: str, *, what: str) -> None:
    """Refuse a harness release below TAP's compatibility floor, naming the floor (``COMPAT_FLOOR``)."""
    try:
        below = is_below_floor(version)
    except FloorError as exc:
        raise HarnessResolutionError(f"{what} {version!r}: {exc}") from exc
    if below:
        raise HarnessResolutionError(
            f"{what} {version} is below TAP's compatibility floor {COMPAT_FLOOR}: releases before {COMPAT_FLOOR} "
            f'are not supported. Raise requires_tap to ">={COMPAT_FLOOR}" or later (or name a release at or '
            f"above it), and test against that core"
        )


def _checked_ref(ref: str, *, what: str) -> str:
    if ".." in ref or not _REF_RE.match(ref):
        raise HarnessResolutionError(f"{what} {ref!r} is not a plain git ref (tag, branch or SHA)")
    return ref


def read_requires_tap(manifest_path: Path) -> str | None:
    """Return the manifest's ``requires_tap`` string, or None when it declares no floor.

    The path must name a real ``tap-plugin.toml``: this runs on CLI input, so the file it
    opens is the one kind of file it exists to read and nothing else.
    """
    manifest_path = manifest_path.resolve()
    if manifest_path.name != _MANIFEST_NAME or not manifest_path.is_file():
        raise HarnessResolutionError(f"not a plugin manifest ({_MANIFEST_NAME}): {manifest_path}")
    with manifest_path.open("rb") as fh:
        data = tomllib.load(fh)
    value = data.get("requires_tap")
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise HarnessResolutionError(f"requires_tap in {manifest_path} must be a non-empty string, got {value!r}")
    return value


def ls_remote(repo_url: str, ref: str) -> str | None:
    """Return the SHA ``ref`` resolves to on the remote (tag or branch), or None if absent.

    Both arguments are validated HERE, at the sink, whatever the caller did: the URL must
    be a plain https clone URL and the ref a plain tag/branch/SHA, so neither can carry an
    option or a shell metacharacter into git. The call goes through the house
    ``tap.git_invocation.run_git`` (list-form argv, captured output, no shell).
    """
    if not _REMOTE_RE.match(repo_url):
        raise HarnessResolutionError(f"remote {repo_url!r} is not a plain https clone URL")
    ref = _checked_ref(ref, what="ref")
    argv = ["ls-remote", repo_url, ref]
    proc = run_git(argv, os.environ.copy(), error_cls=HarnessResolutionError)  # NOSONAR (S8705: argv validated above)
    for line in proc.stdout.decode(errors="replace").splitlines():
        sha, _, name = line.partition("\t")
        if name in (ref, f"refs/tags/{ref}", f"refs/heads/{ref}", f"refs/tags/{ref}^{{}}"):
            return sha.strip()
    return None


def resolve(
    manifest_path: Path,
    *,
    repo: str,
    override: str | None = None,
    remote: str | None = None,
    resolver: Callable[[str, str], str | None] | None = None,
) -> dict[str, str]:
    """Return ``{"ref": <sha>, "source": "floor"|"override", "floor": <version or "">}``.

    Args:
        manifest_path: the plugin's in-package ``tap-plugin.toml``.
        repo: ``owner/name`` of the core repository.
        override: an explicit ref (the nightly's ``main``, a debug SHA); when given, the floor
            is not consulted.
        remote: the clone URL to resolve against (default ``https://github.com/<repo>.git``).
        resolver: injectable ``(repo_url, ref) -> sha | None`` for tests (default: ``ls_remote``).
    """
    look_up = resolver or ls_remote
    if not _REPO_RE.match(repo):
        raise HarnessResolutionError(f"repo {repo!r} is not owner/name")
    repo_url = remote or f"https://github.com/{repo}.git"
    if override:
        override = _checked_ref(override, what="harness override")
        release = _RELEASE_TAG_RE.match(override)
        if release:
            _refuse_below_floor(release.group(1), what="harness release")
        sha = look_up(repo_url, override)
        if sha is None:
            raise HarnessResolutionError(f"harness override {override!r} does not resolve on {repo_url}")
        return {"ref": sha, "source": "override", "floor": ""}

    requires_tap = read_requires_tap(manifest_path)
    if requires_tap is None:
        raise HarnessResolutionError(
            f"{manifest_path} declares no requires_tap — the PR run tests the plugin's declared floor "
            f'(req-tap-plugin-extdev-repo-ci-7). Declare requires_tap = ">=<released core version>" '
            f"(a tap release tag v<version>), or pass harness_ref for a one-off run against another core"
        )
    floor = floor_of(requires_tap)
    _refuse_below_floor(floor, what=f"requires_tap floor (from {requires_tap!r})")
    tag = _checked_ref(f"v{floor}", what="floor tag")
    sha = look_up(repo_url, tag)
    if sha is None:
        raise HarnessResolutionError(
            f"requires_tap floor {floor} (from {requires_tap!r}) is not a released core: no tag {tag} on {repo_url}. "
            f"A floor must name a release; raise or lower it to one that exists. A release candidate is tagged "
            f"vX.Y.Z-rc.N, and the floor is written the way its tag is"
        )
    return {"ref": sha, "source": "floor", "floor": floor}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tap.ci_harness", description=__doc__.split("\n\n")[0])
    parser.add_argument("--manifest", type=Path, required=True, help="the plugin's in-package tap-plugin.toml")
    parser.add_argument("--repo", required=True, help="owner/name of the core repository")
    parser.add_argument("--override", default="", help="explicit harness ref (nightly / debugging only)")
    parser.add_argument("--remote", default="", help="clone URL to resolve against (default: github.com/<repo>)")
    args = parser.parse_args(argv)
    try:
        out = resolve(args.manifest, repo=args.repo, override=args.override or None, remote=args.remote or None)
    except HarnessResolutionError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"::error::cannot resolve the core harness: {exc}", file=sys.stderr)
        return 1
    lines = [f"{key}={value}" for key, value in out.items()]
    print("\n".join(lines))
    github_output = os.environ.get("GITHUB_OUTPUT")
    if github_output:
        with open(github_output, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
