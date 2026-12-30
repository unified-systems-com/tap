#!/usr/bin/env python3
"""Read a release commit: which version it releases, and that version's release notes.

tap is tagged last (tap#1683, Q100): `publish-release-tags.yml` runs on the push to main that
merges the release-please PR, gates that commit, and only then creates the `vX.Y.Z` tag and the
GitHub release. Before tap#1683 the tag came first, so the workflow read its version off the tag
name; now there is no tag to read until the end, so the version comes from the commit itself.

A version is a release, `X.Y.Z`, or a release candidate of one, `X.Y.Z-rc.N` with N from 1 up
(tap#2202). No other pre-release or build form is a version here. A candidate is gated and tagged
exactly as a release is; what differs is how it is published, which the workflow decides from
`kind`:

    release_candidate.py version --commit SHA
        Print the version the commit's `.release-please-manifest.json` names, and only when it is
        later than its first parent's: a release commit is the one that moved it. Exit 1 with the
        reason otherwise (unchanged, moved back, not exactly one package ".", not a version,
        unreadable).

    release_candidate.py kind --version VERSION
        Print `release` for X.Y.Z and `candidate` for X.Y.Z-rc.N. Exit 1 for anything else.

    release_candidate.py notes --commit SHA --version VERSION
        Print that version's section of the commit's CHANGELOG.md, from its `## [VERSION]` heading
        up to the next `## ` heading: the body release-please gave every release it published, so a
        release tap publishes itself reads the same. Exit 1 when the section is missing or empty.

Both read the commit from the git repository in the working directory, at fixed paths
(`MANIFEST`, `CHANGELOG`): the only input is a full commit SHA, so no command-line value ever
names a file to read.

Stdlib only: it runs on the interpreter the workflow sets up from pyproject.toml.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess  # nosec B404 — one fixed argv (`git show <checked id>:<constant path>`), list form, never a shell
import sys

#: The one package tap's release-please config declares (`packages."."`).
PACKAGE = "."
#: A release, X.Y.Z, or a candidate of one, X.Y.Z-rc.N (N from 1 up, no leading zero). Nothing else
#: is a version: no other pre-release label, no build metadata. The workflow and
#: `.github/actions/ci-release-images` spell the same two forms in shell.
VERSION = re.compile(r"(?P<major>[0-9]+)\.(?P<minor>[0-9]+)\.(?P<patch>[0-9]+)(?:-rc\.(?P<rc>[1-9][0-9]*))?")
RELEASE = "release"
CANDIDATE = "candidate"
#: A full commit id: the one input that says which commit to read.
COMMIT = re.compile(r"[0-9a-f]{40}")
#: The files a release commit is read from, at the repository root.
MANIFEST = ".release-please-manifest.json"
CHANGELOG = "CHANGELOG.md"


class NotARelease(Exception):
    """The commit is not one this workflow releases, with the reason."""


def manifest_version(text: str, what: str) -> str:
    """The version a release-please manifest names for ".", or NotARelease."""
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise NotARelease(f"the {what} manifest is not JSON: {exc}") from exc
    if not isinstance(data, dict) or set(data) != {PACKAGE}:
        raise NotARelease(
            f'the {what} manifest must name exactly one package, ".", got {sorted(data) if isinstance(data, dict) else type(data).__name__}'
        )
    version = data[PACKAGE]
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise NotARelease(f'the {what} manifest\'s "." version is not X.Y.Z or X.Y.Z-rc.N: {version!r}')
    return version


def version_kind(version: str) -> str:
    """`release` for X.Y.Z, `candidate` for X.Y.Z-rc.N, or NotARelease for anything else."""
    match = VERSION.fullmatch(version)
    if match is None:
        raise NotARelease(f"not an X.Y.Z or X.Y.Z-rc.N version: {version!r}")
    return RELEASE if match.group("rc") is None else CANDIDATE


def released_version(head: str, parent: str) -> str:
    """The version a commit releases: its manifest's, when that is later than its parent's.

    Later, not merely different: the release is published as GitHub's latest, which every
    `latest-release` consumer follows, so a manifest moved backwards (or sideways) is refused
    rather than becoming the supported release (PR 1732 review, Grok). A candidate is later than
    every release before its X.Y.Z and every earlier candidate of it, and earlier than X.Y.Z
    itself, so a release is never followed by a candidate of that same release.
    """
    version = manifest_version(head, "commit's")
    before = manifest_version(parent, "parent's")
    if version == before:
        raise NotARelease(f"the manifest still names {version}, as the parent's does: this commit releases nothing")
    if _order(version) < _order(before):
        raise NotARelease(f"the manifest moved back from {before} to {version}: a release only moves forward")
    return version


def _order(version: str) -> tuple[int, int, int, int, int]:
    """A sort key: by X.Y.Z, then candidates in their own order, then the release itself."""
    match = VERSION.fullmatch(version)
    if match is None:
        raise NotARelease(f"not an X.Y.Z or X.Y.Z-rc.N version: {version!r}")
    rc = match.group("rc")
    is_release, candidate_number = (1, 0) if rc is None else (0, int(rc))
    return int(match.group("major")), int(match.group("minor")), int(match.group("patch")), is_release, candidate_number


def release_notes(changelog: str, version: str) -> str:
    """The CHANGELOG.md section for `version`, heading included, trailing blank lines dropped."""
    if not VERSION.fullmatch(version):
        raise NotARelease(f"not an X.Y.Z or X.Y.Z-rc.N version: {version!r}")
    heading = re.compile(r"## \[" + re.escape(version) + r"\][(\s]")
    lines = changelog.splitlines()
    start = next((i for i, line in enumerate(lines) if heading.match(line)), None)
    if start is None:
        raise NotARelease(f"CHANGELOG.md has no section for {version}")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    section = "\n".join(lines[start:end]).rstrip()
    if section == lines[start].rstrip():
        raise NotARelease(f"CHANGELOG.md's section for {version} is empty")
    return section + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    version = sub.add_parser("version")
    version.add_argument("--commit", required=True)
    kind = sub.add_parser("kind")
    kind.add_argument("--version", required=True)
    notes = sub.add_parser("notes")
    notes.add_argument("--commit", required=True)
    notes.add_argument("--version", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "kind":
            print(version_kind(args.version))
            return 0
        if not COMMIT.fullmatch(args.commit):
            raise NotARelease(f"not a full 40-hex commit id: {args.commit!r}")
        if args.command == "version":
            print(released_version(_show(args.commit, MANIFEST), _show(f"{args.commit}^1", MANIFEST)))
        else:
            sys.stdout.write(release_notes(_show(args.commit, CHANGELOG), args.version))
    except NotARelease as exc:
        print(f"release_candidate: {exc}", file=sys.stderr)
        return 1
    return 0


def _show(rev: str, path: str) -> str:
    """The file at `path` in `rev`, read from git; `path` is always one of the constants above."""
    # nosec B603 B607 — fixed argv: `git` resolved from PATH, a checked 40-hex id (or it plus ^1), a module constant.
    result = subprocess.run(  # nosec B603 B607  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — argv list, no shell; rev is a checked 40-hex id (or it plus ^1), path a module constant
        ["git", "show", f"{rev}:{path}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise NotARelease(f"{rev} has no {path}: {result.stderr.strip()}")
    return result.stdout


if __name__ == "__main__":
    sys.exit(main())
