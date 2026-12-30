"""TAP's compatibility floor: the oldest release TAP supports, and the one place it is declared.

``COMPAT_FLOOR`` is the reset release (the 0.6.0 compatibility break). Everything older is
refused by name, never upgraded: a database whose migration history predates the reset, a
plugin whose ``requires_tap`` admits a core below the floor, a plugin that declares no floor at
all. Every check that needs a minimum reads it here, so there is one floor and not five that
drift (``req-tap-plugin-extdev-compat-floor``, ``req-boot-schema-floor`` in
``specs/spec-tap-boot-v0.md``).

``GRID_DATA_FLOOR`` (0.10.0) is a second floor, for grid data alone: 0.10 broke the grid's data
without resetting a migration chain, so it refuses an older database's data and leaves the code
floor where it is. Both docstrings below say why the two are kept apart.

The release version, the migration lineage, the GRIFT format and each type's model version are
related boundaries with different identifiers. This constant names the release; each check maps
it to its own identifier as it stood at that release. It moves only by a written support-policy
change.

Stdlib + ``packaging`` only, like ``tap.core_version``: plugin CI and the plugin release lane
import it on a bare runner before core is on the path.

Usage (the plugin release lane):
    python -m tap.compat_floor --wheel dist/<plugin>.whl --slug <slug>
"""

from __future__ import annotations

import argparse
import sys
import tomllib
import zipfile
from pathlib import Path

from packaging.version import InvalidVersion, Version

from tap.core_version import parse_requires_tap

#: The oldest TAP release this core supports. Set to the reset release's version.
#:
#: It is not raised to 0.10.0 with :data:`GRID_DATA_FLOOR`: this floor also bounds every plugin's
#: ``requires_tap`` and the plugin release lane, which resolves it to a release tag, so raising it
#: before 0.10.0 is cut would refuse every plugin and look up a tag that does not exist yet.
COMPAT_FLOOR = "0.6.0"

#: The oldest TAP release whose grid data this core reads: a database holding grid data written by
#: an older release is refused at boot, before anything migrates (``req-boot-schema-floor``; owner
#: ruling 2026-12-29, "i'm willing to break pre-existing grids on this").
#:
#: A floor of its own, beside :data:`COMPAT_FLOOR` and not folded into it, because 0.10 breaks the
#: grid's data without resetting any migration chain: the chains run on from 0.6.0 unchanged, and
#: plugins built against 0.6.0 or later still install. The schema preflight maps it to the first
#: migration of the 0.10 line (``tap_boot.schema_floor.GRID_DATA_MARKER``). The way across it is
#: ``docs/upgrading-to-0.10.md``: back up, reset, boot 0.10, collect again.
GRID_DATA_FLOOR = "0.10.0"

#: The operators whose version is a lower bound of a ``requires_tap`` range.
LOWER_BOUND_OPERATORS = (">=", "==", "~=", "===")

#: Where a plugin wheel carries its manifest.
_MANIFEST_IN_WHEEL = "tap_plugin/{slug}/tap-plugin.toml"


class FloorError(ValueError):
    """A ``requires_tap`` range that is malformed, or that has no single lower bound."""


def lower_bound(requires_tap: str) -> str:
    """Return the version a ``requires_tap`` range names as its lower bound.

    The lower bound is the version of the ``>=`` (or ``==`` / ``~=`` / ``===``) clause. A range
    with none (``<0.7``) admits every older core and names no floor; a range with two
    (``>=0.6,>=0.7``) is a contradiction its author should resolve. Both raise
    :class:`FloorError`, as does a malformed specifier.
    """
    try:
        spec = parse_requires_tap(requires_tap)
    except ValueError as exc:
        raise FloorError(str(exc)) from exc
    floors = [s.version for s in spec if s.operator in LOWER_BOUND_OPERATORS]
    if not floors:
        raise FloorError(
            f"requires_tap = {requires_tap!r} declares no lower bound, so it admits every core below "
            f'TAP {COMPAT_FLOOR}. Declare requires_tap = ">={COMPAT_FLOOR}" or a later released core'
        )
    if len(floors) > 1:
        raise FloorError(f"requires_tap = {requires_tap!r} declares more than one lower bound: {floors}")
    return _release_form(floors[0])


def _release_form(version: str) -> str:
    """Spell a floor as TAP's release tags are (``v0.6.0``), so every gate names the same release.

    ``~=0.6`` and ``>=0.6`` name version 0.6, which PEP 440 holds equal to 0.6.0. Pad a short
    release to three components, so plugin CI's harness looks up ``v0.6.0`` rather than a ``v0.6``
    tag that is never cut, and the gates that accept the range agree with the one that resolves it
    (PR# 1409 - tap review). A version that is not PEP 440, or carries more than a release, is
    returned as written; the floor checks report it.
    """
    try:
        parsed = Version(version)
    except InvalidVersion:
        return version
    if len(parsed.release) >= 3 or str(parsed) != ".".join(map(str, parsed.release)):
        return version
    return ".".join(map(str, (*parsed.release, 0, 0)[:3]))


def is_below_floor(version: str) -> bool:
    """Whether a release version is older than :data:`COMPAT_FLOOR`.

    Raises :class:`FloorError` when ``version`` is not a PEP 440 version.
    """
    try:
        return Version(version) < Version(COMPAT_FLOOR)
    except InvalidVersion as exc:
        raise FloorError(f"{version!r} is not a PEP 440 version: {exc}") from exc


def requires_tap_problem(requires_tap: str | None) -> str | None:
    """Why a plugin's declared ``requires_tap`` is refused at the floor, or None when it is not.

    No declaration is refused: a plugin states the cores it supports, and nothing is inferred
    from its absence. A range with no single lower bound is refused, and so is a lower bound
    below :data:`COMPAT_FLOOR`. Each reason names what to declare instead. The pre-boot gate,
    plugin CI's harness resolution and the plugin release lane all ask this one function.
    """
    if requires_tap is None:
        return (
            f"declares no requires_tap. Every plugin states the TAP releases it supports: declare "
            f'requires_tap = ">={COMPAT_FLOOR}" (or a later released core) in its tap-plugin.toml'
        )
    try:
        floor = lower_bound(requires_tap)
        below = is_below_floor(floor)
    except FloorError as exc:
        return str(exc)
    if below:
        return (
            f"declares requires_tap = {requires_tap!r}, whose lower bound {floor} is below TAP's compatibility "
            f"floor {COMPAT_FLOOR}: releases before {COMPAT_FLOOR} are not supported. Raise the floor to "
            f'">={COMPAT_FLOOR}" or later, and release the plugin against that core'
        )
    return None


def read_wheel_requires_tap(wheel: Path, slug: str) -> str | None:
    """The ``requires_tap`` the plugin manifest inside a wheel declares, or None where it declares none.

    Raises :class:`FloorError` when the wheel carries no manifest for the slug, or a
    ``requires_tap`` that is not a non-empty string.
    """
    member = _MANIFEST_IN_WHEEL.format(slug=slug)
    with zipfile.ZipFile(wheel) as archive:
        try:
            raw = archive.read(member)
        except KeyError as exc:
            raise FloorError(f"{wheel.name} carries no {member}") from exc
    data = tomllib.loads(raw.decode("utf-8"))
    value = data.get("requires_tap")
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise FloorError(f"requires_tap in {wheel.name}:{member} must be a non-empty string, got {value!r}")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tap.compat_floor",
        description="Refuse a plugin wheel whose requires_tap is absent or below TAP's compatibility floor.",
    )
    parser.add_argument("--wheel", type=Path, required=True, help="the built plugin wheel")
    parser.add_argument("--slug", required=True, help="the plugin slug (tap_plugin.<slug>)")
    args = parser.parse_args(argv)
    try:
        requires_tap = read_wheel_requires_tap(args.wheel, args.slug)
    except (FloorError, OSError, zipfile.BadZipFile, tomllib.TOMLDecodeError) as exc:
        print(f"::error::cannot read the plugin's requires_tap: {exc}", file=sys.stderr)
        return 1
    problem = requires_tap_problem(requires_tap)
    if problem is not None:
        print(f"::error::plugin '{args.slug}' {problem}", file=sys.stderr)
        return 1
    print(f"requires_tap = {requires_tap!r}: at or above TAP's compatibility floor {COMPAT_FLOOR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
