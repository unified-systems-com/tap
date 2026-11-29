"""Which migration checks a change triggers (tap#1420, the 0.6.0 compatibility-break plan's step 8).

Two checks replay or upgrade the real migrations, and everything else in CI builds its schema from
the models, so each runs only where a change could break what it proves:

* FROM ZERO (``req-boot-schema-from-models-5``, ``req-boot-shallow-reload-5``): the migrations
  replayed into an empty database, stock and shallow, against a model build. Triggered by a
  migration file; a change of the Django version (``uv.lock``, or the ``django`` requirement in
  ``pyproject.toml``); and the code that replays or builds a schema (``tap_boot/shallow_reload.py``,
  the overridden ``migrate`` command, ``migrate_from_models`` and the routine it runs, and
  ``tap/schema_parity.py`` itself).
* UPGRADE (``req-boot-upgrade-parity``): a populated database from the supported release upgraded
  to head. Triggered by everything that triggers from zero, and by the code that writes, reads or
  exempts the populated fixture (``tap_boot/upgrade_fixture.py``, ``tap_boot/upgrade_fixtures/``,
  ``tap/migration_transforms.py`` and their two commands).

A migration file is ``migrations/<name>.py`` but not ``__init__.py``: a new app's migrations
package arrives with its ``0001``, which triggers on its own. ``--scope plugin`` reads a plugin
repository, where only its migration files trigger: the Django version and the replay code are
core's, and a core change reaches a plugin through the core side of its nightly.

FAIL-CLOSED. When the base cannot be resolved, or the merge base with it cannot be found (a shallow
clone, an unrelated history, a plugin with no release yet), both checks are triggered and the reason
is printed: a change nobody could measure is not a change that touches nothing.

Host-runnable, stdlib only, held to ``tap/host_syntax_floor.py``'s floor: the ``setup`` job runs it
under the runner's ``python3`` before any container exists. Usage::

    python3 -m tap.ci_triggers --base origin/main [--head HEAD] [--repo DIR] [--scope core|plugin]

It prints ``from_zero=true|false`` and ``upgrade=true|false``, one per line (``$GITHUB_OUTPUT``'s
shape), then one ``reason:`` line per trigger that fired. Exit 0 whatever it decides; 2 on misuse.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from tap.git_invocation import run_git

MIGRATION_FILE = re.compile(r"(^|/)migrations/(?!__init__\.py$)[^/]+\.py$")

# Core paths that replay the migrations or build a schema: a change here changes what from zero proves.
FROM_ZERO_PATHS = (
    "tap_boot/shallow_reload.py",
    "tap_boot/management/commands/migrate.py",
    "tap_boot/management/commands/migrate_from_models.py",
    "tap_boot/model_schema.py",
    "tap/schema_parity.py",
)

# Core paths that write, read or exempt the populated fixture: a change here changes what upgrade proves.
UPGRADE_PATHS = (
    "tap_boot/upgrade_fixture.py",
    "tap_boot/management/commands/upgrade_fixture.py",
    "tap_boot/management/commands/migration_transforms.py",
    "tap/migration_transforms.py",
)
UPGRADE_DIRS = ("tap_boot/upgrade_fixtures/",)

_LOCK_DJANGO = re.compile(r'^\[\[package\]\]\nname = "django"\nversion = "([^"]+)"', re.MULTILINE)
_REQUIREMENT_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


@dataclass
class Triggers:
    from_zero: list[str] = field(default_factory=list)
    upgrade: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = [f"from_zero={'true' if self.from_zero else 'false'}", f"upgrade={'true' if self.upgrade else 'false'}"]
        out += [f"reason: from zero and upgrade: {why}" for why in self.from_zero]
        out += [f"reason: upgrade: {why}" for why in self.upgrade if why not in self.from_zero]
        return out


def classify(changed: list[str], *, django_changed: str | None = None, scope: str = "core") -> Triggers:
    """The triggers a set of changed paths (repo-relative, ``/``-separated) fires."""
    found = Triggers()
    for path in sorted(changed):
        if MIGRATION_FILE.search(path):
            found.from_zero.append(f"migration file {path}")
        elif scope == "core" and path in FROM_ZERO_PATHS:
            found.from_zero.append(f"schema-building code {path}")
        elif scope == "core" and (path in UPGRADE_PATHS or path.startswith(UPGRADE_DIRS)):
            found.upgrade.append(f"upgrade fixture code {path}")
    if scope == "core" and django_changed:
        found.from_zero.append(django_changed)
    found.upgrade = found.from_zero + found.upgrade
    return found


def lock_django_version(text: str) -> str | None:
    """The locked ``django`` version in a ``uv.lock``, or None when it has none."""
    match = _LOCK_DJANGO.search(text)
    return match.group(1) if match else None


def pyproject_django_requirement(text: str) -> str | None:
    """The ``django`` entry of ``[project].dependencies``, normalised, or None."""
    try:
        dependencies = tomllib.loads(text).get("project", {}).get("dependencies", [])
    except tomllib.TOMLDecodeError:
        return "unparseable pyproject.toml"
    for requirement in dependencies:
        match = _REQUIREMENT_NAME.match(requirement)
        if match and match.group(1).lower().replace("_", "-") == "django":
            return re.sub(r"\s+", "", requirement)
    return None


#: A revision a caller may name: a SHA, a branch or tag name, or one with ``~``/``^``/``@{}``
#: suffixes. It must start with an alphanumeric, so it can never be read as an option.
_REVISION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/@^~{}-]*")


class RevisionError(ValueError):
    """A revision that is not a plain git revision name (it could be read as an option or a path)."""


def _revision(ref: str) -> str:
    if not _REVISION.fullmatch(ref) or ".." in ref:
        raise RevisionError(f"not a plain git revision: {ref!r}")
    return ref


#: The only options a subcommand here may carry, fixed per subcommand.
_OPTIONS = {"show": (), "merge-base": (), "diff": ("--name-only",), "ls-tree": ("--name-only",)}


class _GitFailed(RuntimeError):
    """A git subcommand exited non-zero; the caller turns that into a fail-closed reason."""


@dataclass(frozen=True)
class _GitResult:
    returncode: int
    stdout: str


def _git(repo: Path, subcommand: str, *revisions: str) -> _GitResult:
    """Run one read-only git subcommand on validated revisions only.

    Every revision passes ``_revision`` here, at the sink, and ``--end-of-options`` ends option
    parsing before them, so no argument can become a flag. The call goes through the house
    ``tap.git_invocation.run_git`` (list-form argv, captured output, no shell), as
    ``tap.ci_harness`` does."""
    checked = [_revision(r.split(":", 1)[0]) + (":" + r.split(":", 1)[1] if ":" in r else "") for r in revisions]
    argv = ["-C", str(repo), subcommand, *_OPTIONS[subcommand], "--end-of-options", *checked]
    try:
        done = run_git(argv, dict(os.environ), error_cls=_GitFailed)  # NOSONAR (S8705: argv validated above)
    except _GitFailed:
        return _GitResult(returncode=1, stdout="")
    return _GitResult(returncode=0, stdout=done.stdout.decode(errors="replace"))


def _show(repo: Path, ref: str, path: str) -> str | None:
    """The file at *ref*; "" when *ref*'s tree has no such path; None when it has one git could not read.

    The tree is consulted first because a partial clone (``filter: blob:none``) holds every tree but
    not every blob: there an absent blob is a read failure, never an absent file."""
    listed = _git(repo, "ls-tree", ref, path)
    if listed.returncode != 0:
        return None
    if path not in listed.stdout.splitlines():
        return ""
    shown = _git(repo, "show", f"{ref}:{path}")
    return shown.stdout if shown.returncode == 0 else None


def django_change(repo: Path, base: str, head: str) -> str | None:
    """A description of a Django version change between two commits, or None when there is none.

    Core always has both files, so a read that fails (a partial clone without the blob, a bad ref)
    is a reason to run, never a "no change": the comparison could not be made (fail-closed)."""
    for path, read in (("uv.lock", lock_django_version), ("pyproject.toml", pyproject_django_requirement)):
        texts = {ref: _show(repo, ref, path) for ref in (base, head)}
        unread = [ref for ref, text in texts.items() if text is None]
        if unread:
            return f"{path} could not be read at {', '.join(unread)}, so its Django version cannot be compared"
        before, after = read(texts[base] or ""), read(texts[head] or "")
        if before != after:
            return f"the Django version in {path} ({before} -> {after})"
    return None


def triggers(repo: Path, base: str, head: str = "HEAD", *, scope: str = "core") -> Triggers:
    """The triggers the change from the merge base of *base* and *head* to *head* fires, fail-closed."""
    merge_base = _git(repo, "merge-base", base, head)
    found_base = merge_base.stdout.strip()
    if merge_base.returncode != 0 or not found_base:
        why = f"no merge base between {base} and {head}: the change cannot be measured, so everything runs"
        return Triggers(from_zero=[why], upgrade=[why])
    diff = _git(repo, "diff", found_base, head)
    if diff.returncode != 0:
        why = f"git diff {found_base} {head} failed: the change cannot be measured, so everything runs"
        return Triggers(from_zero=[why], upgrade=[why])
    changed = [line for line in diff.stdout.splitlines() if line]
    django = django_change(repo, found_base, head) if scope == "core" else None
    return classify(changed, django_changed=django, scope=scope)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tap.ci_triggers", description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--base", required=True, help="the ref the change is measured from (its merge base with --head)"
    )
    parser.add_argument("--head", default="HEAD", help="the ref the change ends at (default HEAD)")
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="the repository (default: the working directory)")
    parser.add_argument("--scope", choices=("core", "plugin"), default="core")
    args = parser.parse_args(argv)
    try:
        fired = triggers(args.repo, args.base, args.head, scope=args.scope)
    except RevisionError as exc:
        print(f"ci_triggers: {exc}", file=sys.stderr)
        return 2
    for line in fired.lines():
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
