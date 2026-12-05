#!/usr/bin/env python3
"""Read a release commit: which version it releases, and that version's release notes.

tap is tagged last (tap#1683, Q100): `publish-release-tags.yml` runs on the push to main that
merges the release-please PR, gates that commit, and only then creates the `vX.Y.Z` tag and the
GitHub release. Before tap#1683 the tag came first, so the workflow read its version off the tag
name; now there is no tag to read until the end, so the version comes from the commit itself:

    release_candidate.py version --manifest HEAD.json --parent PARENT.json
        Print X.Y.Z, the version the commit's `.release-please-manifest.json` names, and only when
        it differs from the first parent's: a release commit is the one that moved it. Exit 1 with
        the reason otherwise (unchanged, not exactly one package ".", not X.Y.Z, unreadable).

    release_candidate.py notes --changelog CHANGELOG.md --version X.Y.Z
        Print that version's section of the commit's CHANGELOG.md, from its `## [X.Y.Z]` heading up
        to the next `## ` heading: the body release-please gave every release it published, so a
        release tap publishes itself reads the same. Exit 1 when the section is missing or empty.

Stdlib only: it runs on the interpreter the workflow sets up from pyproject.toml.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

#: The one package tap's release-please config declares (`packages."."`).
PACKAGE = "."
SEMVER = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")


class NotARelease(Exception):
    """The commit is not one this workflow releases, with the reason."""


def manifest_version(text: str, what: str) -> str:
    """The X.Y.Z a release-please manifest names for ".", or NotARelease."""
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise NotARelease(f"the {what} manifest is not JSON: {exc}") from exc
    if not isinstance(data, dict) or set(data) != {PACKAGE}:
        raise NotARelease(
            f'the {what} manifest must name exactly one package, ".", got {sorted(data) if isinstance(data, dict) else type(data).__name__}'
        )
    version = data[PACKAGE]
    if not isinstance(version, str) or not SEMVER.fullmatch(version):
        raise NotARelease(f'the {what} manifest\'s "." version is not X.Y.Z: {version!r}')
    return version


def released_version(head: str, parent: str) -> str:
    """The version a commit releases: its manifest's, when that differs from its parent's."""
    version = manifest_version(head, "commit's")
    before = manifest_version(parent, "parent's")
    if version == before:
        raise NotARelease(f"the manifest still names {version}, as the parent's does: this commit releases nothing")
    return version


def release_notes(changelog: str, version: str) -> str:
    """The CHANGELOG.md section for `version`, heading included, trailing blank lines dropped."""
    if not SEMVER.fullmatch(version):
        raise NotARelease(f"not an X.Y.Z version: {version!r}")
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
    version.add_argument("--manifest", type=Path, required=True)
    version.add_argument("--parent", type=Path, required=True)
    notes = sub.add_parser("notes")
    notes.add_argument("--changelog", type=Path, required=True)
    notes.add_argument("--version", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "version":
            print(released_version(_read(args.manifest), _read(args.parent)))
        else:
            sys.stdout.write(release_notes(_read(args.changelog), args.version))
    except NotARelease as exc:
        print(f"release_candidate: {exc}", file=sys.stderr)
        return 1
    return 0


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise NotARelease(f"cannot read {path}: {exc}") from exc


if __name__ == "__main__":
    sys.exit(main())
