"""The plugin scan manifest: a plugin's source-scan facts, written at release and read by the report.

Spec: ``tap_plugins/specs/spec-tap-plugin-architecture.md`` ``req-tap-plugin-arch-scan-manifest``
(Issue# 2026 - tap).

The plugin report used to AST-parse every ``.py`` of every installed plugin on every call to learn
which other plugins each one imports. Those facts are a function of the plugin's source, and the
source of a released plugin does not change after it is installed, so the scan moves to the
plugin's own repository: a plugin commits ``tap_plugin/<slug>/<slug>.scan-manifest.json``, its CI
holds the committed file equal to a fresh scan (``validate_plugin``'s ``scan-manifest`` check), and
the report reads the file instead of scanning.

The report trusts the file only when it can tell the file describes the code that is installed
(:func:`resolve_observed_imports`), and it says which source every scanned fact came from. A file
that is missing, unreadable, for another slug or for another version is never used silently: the
report scans live and names the reason.

Settings-free and Django-free (stdlib, ``tap.jsonfiles`` and ``tap.plugin_deps`` only), so the
structure-level validator and plugin CI's Django-free conformance job can run it.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tap import plugin_deps
from tap.jsonfiles import JsonFileError, load_json_file
from tap.plugin_identity import valid_slug

SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "scan-manifest.schema.json"

#: The manifest format version this core writes and reads. A file at any other version is not
#: read: the report scans live and says so (``manifest_invalid``), the check fails.
SCHEMA_VERSION = 1

#: Where a plugin's scan manifest lives, relative to its package directory (``tap_plugin/<slug>/``).
#: A plugin-owned singleton, so the owner prefix names it (``spec-tap-json-files.md`` pattern 2).
FILENAME_TEMPLATE = "{slug}.scan-manifest.json"

# Where an observed-imports fact came from, and why (the report's `observed_imports_source`).
SOURCE_MANIFEST = "manifest"
SOURCE_LIVE_SCAN = "live_scan"

REASON_MATCHES_INSTALL = "manifest_matches_install"
REASON_CHECKOUT_INSTALL = "checkout_install"
REASON_MISSING = "manifest_missing"
REASON_INVALID = "manifest_invalid"
REASON_VERSION_UNKNOWN = "version_unknown"
REASON_VERSION_MISMATCH = "version_mismatch"


class ScanManifestError(Exception):
    """A scan manifest that cannot be read, or a package whose manifest inputs cannot be read."""


def manifest_path(package_dir: Path, slug: str) -> Path:
    """The scan manifest's path inside *package_dir* (the ``tap-plugin.toml``-bearing directory)."""
    return package_dir / FILENAME_TEMPLATE.format(slug=slug)


def resolve_package_dir(path: Path) -> Path:
    """The ``tap-plugin.toml``-bearing package directory at or under *path*, or raise.

    Accepts the package directory itself or a plugin repository root holding exactly one
    ``tap_plugin/<slug>/tap-plugin.toml``. More than one, or none, is an error, never a guess.
    """
    if (path / "tap-plugin.toml").is_file():
        return path
    candidates = sorted(p.parent for p in (path / "tap_plugin").glob("*/tap-plugin.toml"))
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise ScanManifestError(f"no tap-plugin.toml at {path} or under {path / 'tap_plugin'}")
    raise ScanManifestError(
        f"{len(candidates)} plugin packages under {path / 'tap_plugin'} — name one: "
        + ", ".join(str(c) for c in candidates)
    )


def _read_plugin_identity(package_dir: Path) -> tuple[str, str]:
    """Return ``(slug, plugin_version)`` from *package_dir*'s ``tap-plugin.toml``, or raise."""
    toml_path = package_dir / "tap-plugin.toml"
    try:
        with open(toml_path, "rb") as fh:
            raw = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ScanManifestError(f"cannot read {toml_path}: {exc}") from exc
    slug = raw.get("slug")
    version = raw.get("plugin_version")
    if not isinstance(slug, str) or not valid_slug(slug):
        # The slug names the manifest file, so only the canonical alphabet may reach a path.
        raise ScanManifestError(f"{toml_path} declares no valid plugin `slug` (got {slug!r})")
    if not isinstance(version, str) or not version:
        raise ScanManifestError(f"{toml_path} declares no string `plugin_version`")
    return slug, version


def build(package_dir: Path) -> dict[str, Any]:
    """Scan *package_dir* now and return the manifest document it should carry.

    The one place the manifest's content is computed: identity from tap-plugin.toml, observed
    imports from the same runtime-only scan the report falls back to.
    """
    slug, version = _read_plugin_identity(package_dir)
    return {
        "schema_version": SCHEMA_VERSION,
        "slug": slug,
        "plugin_version": version,
        "observed_imports": sorted(plugin_deps.scan_observed_imports(package_dir, slug)),
    }


def render(document: dict[str, Any]) -> str:
    """The canonical bytes of a manifest: sorted keys, two-space indent, one trailing newline."""
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def write(package_dir: Path) -> Path:
    """Scan *package_dir* and write its scan manifest; returns the path written."""
    document = build(package_dir)
    path = manifest_path(package_dir, document["slug"])
    if path.parent != package_dir:  # belt: valid_slug already excludes separators
        raise ScanManifestError(f"refusing to write {path}: outside {package_dir}")
    try:
        path.write_text(render(document), encoding="utf-8")
    except OSError as exc:
        raise ScanManifestError(f"cannot write {path}: {exc}") from exc
    return path


def read(path: Path) -> dict[str, Any]:
    """Read and schema-validate a scan manifest, or raise :class:`ScanManifestError`."""
    try:
        document = load_json_file(path, schema=SCHEMA_PATH)
    except JsonFileError as exc:
        raise ScanManifestError(str(exc)) from exc
    if not isinstance(document, dict):  # the schema requires an object; belt for mypy
        raise ScanManifestError(f"{path}: not a JSON object")
    return document


@dataclass(frozen=True)
class CheckOutcome:
    """The result of holding a committed manifest against a fresh scan.

    ``missing`` is separate from ``problems`` so a caller can choose how loud a plugin that has not
    adopted the manifest yet should be; every entry in ``problems`` is a mismatch that must fail.
    """

    path: Path
    missing: bool
    problems: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.missing and not self.problems


def check(package_dir: Path) -> CheckOutcome:
    """Compare *package_dir*'s committed scan manifest with a fresh scan of the same source.

    The one comparison behind both plugin CI's check (validate_plugin's ``scan-manifest``) and
    ``manage.py plugin_scan_manifest --check``: a missing, unreadable or out-of-date manifest is
    reported, never passed.
    """
    expected = build(package_dir)
    path = manifest_path(package_dir, expected["slug"])
    if not _present(path):
        return CheckOutcome(path=path, missing=True, problems=())
    if not path.is_file():
        return CheckOutcome(path=path, missing=False, problems=("present but not a regular file",))
    try:
        committed = read(path)
    except ScanManifestError as exc:
        return CheckOutcome(path=path, missing=False, problems=(f"unreadable: {exc}",))
    problems: list[str] = []
    for key in ("schema_version", "slug", "plugin_version", "observed_imports"):
        if committed.get(key) != expected[key]:
            problems.append(f"{key} is {committed.get(key)!r}, a fresh scan gives {expected[key]!r}")
    return CheckOutcome(path=path, missing=False, problems=tuple(problems))


@dataclass(frozen=True)
class ObservedImports:
    """A plugin's observed cross-plugin imports, with where they came from and why."""

    slugs: frozenset[str]
    source: str
    reason: str
    detail: str

    def label(self) -> dict[str, str]:
        """The report's ``observed_imports_source`` object."""
        return {"source": self.source, "reason": self.reason, "detail": self.detail}


def _present(path: Path) -> bool:
    """True when anything sits at *path*: a file, a directory, or a symlink, dangling or not."""
    return path.exists() or path.is_symlink()


def _versions_equal(a: str, b: str) -> bool:
    """PEP 440 equality. A version that does not parse is never equal: it cannot prove a release."""
    from packaging.version import InvalidVersion, Version

    try:
        return Version(a) == Version(b)
    except InvalidVersion:
        return False


def resolve_observed_imports(
    package_dir: Path, slug: str, *, installed_version: str | None, mode: str
) -> ObservedImports:
    """Return *slug*'s observed imports from its scan manifest when it describes the installed code.

    The manifest is used only when every one of these holds, checked in this order; the first that
    fails decides the reason, and the imports come from a live scan instead:

    1. the install is a package (``mode == "package"``): a checkout (editable or path) is source
       under edit, so a file committed at some earlier point cannot describe it
       (``checkout_install``);
    2. the file exists (``manifest_missing``) and reads against the schema at this core's
       ``SCHEMA_VERSION`` for this *slug* (``manifest_invalid``);
    3. the installed distribution has a version (``version_unknown``) and it equals the manifest's
       ``plugin_version`` (``version_mismatch``).

    The commit a git install records is not compared: a committed file cannot carry the commit
    that contains it. The version binds the two instead — it is VCS-derived, so any commit other
    than the release tag's installs as a development or local version that cannot equal the
    released ``plugin_version`` the manifest carries.

    TAP-IMPLEMENTS: req-tap-plugin-arch-scan-manifest@4ea88f50cfb3/b34e87d1a632 (derivation) — the
        single trust decision for a manifest's facts, and the label that says which source the
        report used and why.
    """
    if mode != "package":
        return _live(package_dir, slug, REASON_CHECKOUT_INSTALL, f"{mode} install: source may differ from any release")
    path = manifest_path(package_dir, slug)
    if not _present(path):
        return _live(package_dir, slug, REASON_MISSING, f"no {path.name} in the installed package")
    if not path.is_file():
        return _live(package_dir, slug, REASON_INVALID, f"{path.name} is present but not a regular file")
    try:
        document = read(path)
    except ScanManifestError as exc:
        return _live(package_dir, slug, REASON_INVALID, str(exc))
    if document["schema_version"] != SCHEMA_VERSION:
        return _live(
            package_dir,
            slug,
            REASON_INVALID,
            f"{path.name} is schema version {document['schema_version']}; this core reads {SCHEMA_VERSION}",
        )
    if document["slug"] != slug:
        return _live(package_dir, slug, REASON_INVALID, f"{path.name} is for slug {document['slug']!r}, not {slug!r}")
    if installed_version is None:
        return _live(package_dir, slug, REASON_VERSION_UNKNOWN, "the installed distribution reports no version")
    if not _versions_equal(document["plugin_version"], installed_version):
        return _live(
            package_dir,
            slug,
            REASON_VERSION_MISMATCH,
            f"{path.name} was written for {document['plugin_version']}; {installed_version} is installed",
        )
    return ObservedImports(
        slugs=frozenset(document["observed_imports"]),
        source=SOURCE_MANIFEST,
        reason=REASON_MATCHES_INSTALL,
        detail=f"{path.name} written for {document['plugin_version']}, which is installed",
    )


def _live(package_dir: Path, slug: str, reason: str, detail: str) -> ObservedImports:
    return ObservedImports(
        slugs=frozenset(plugin_deps.scan_observed_imports(package_dir, slug)),
        source=SOURCE_LIVE_SCAN,
        reason=reason,
        detail=detail,
    )
