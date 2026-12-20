"""``manage.py plugin_scan_manifest`` — write a plugin's scan manifest, or check the committed one.

`tap_plugins/specs/spec-tap-plugin-architecture.md`, `req-tap-plugin-arch-scan-manifest` (Issue# 2026 - tap).

    manage.py plugin_scan_manifest <path>            # write tap_plugin/<slug>/<slug>.scan-manifest.json
    manage.py plugin_scan_manifest <path> --check    # exit 1 unless the committed file equals a fresh scan
    manage.py plugin_scan_manifest <slug> --check    # the same, for a loaded plugin's installed package

``<path>`` is a plugin repository root or its ``tap_plugin/<slug>/`` package directory. A slug names a
loaded plugin; writing through a slug is allowed only for a checkout (editable or path) install, and
writing to a path inside the interpreter's site-packages is refused, so the command never writes
into an installed package. Plugin CI runs the same check through
``validate_plugin`` (its ``scan-manifest`` check), which needs no Django.
"""

from __future__ import annotations

import sysconfig
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from tap_plugins import scan_manifest


class Command(BaseCommand):
    help = "Write a plugin's scan manifest from its source, or check the committed one against a fresh scan."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("target", help="A plugin repository root or package directory, or a loaded plugin's slug.")
        parser.add_argument(
            "--check",
            action="store_true",
            help="Write nothing; exit 1 if the committed manifest is missing or differs from a fresh scan.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        package_dir = self._package_dir(options["target"], writing=not options["check"])
        try:
            if options["check"]:
                self._check(package_dir)
            else:
                path = scan_manifest.write(package_dir)
                self.stdout.write(self.style.SUCCESS(f"wrote {path}"))
        except scan_manifest.ScanManifestError as exc:
            raise CommandError(str(exc)) from exc

    def _check(self, package_dir: Path) -> None:
        outcome = scan_manifest.check(package_dir)
        if outcome.missing:
            raise CommandError(f"{outcome.path} is missing — run `manage.py plugin_scan_manifest <path>` and commit it")
        if outcome.problems:
            raise CommandError(
                f"{outcome.path} differs from a fresh scan — rewrite it with `manage.py plugin_scan_manifest <path>`:\n  "
                + "\n  ".join(outcome.problems)
            )
        self.stdout.write(self.style.SUCCESS(f"{outcome.path} matches a fresh scan"))

    def _package_dir(self, target: str, *, writing: bool) -> Path:
        path = Path(target)
        if path.is_dir():
            try:
                package_dir = scan_manifest.resolve_package_dir(path)
            except scan_manifest.ScanManifestError as exc:
                raise CommandError(str(exc)) from exc
            if writing and _inside_site_packages(package_dir):
                raise CommandError(
                    f"{package_dir} is an installed package; write its manifest in its repository checkout instead"
                )
            return package_dir
        return self._loaded_package_dir(target, writing=writing)

    def _loaded_package_dir(self, slug: str, *, writing: bool) -> Path:
        from django.apps import apps

        from tap.plugin_identity import dist_name_for_slug, installed_plugin_dist_name
        from tap_plugins.base import TapPluginConfig
        from tap_plugins.report import _provenance

        config = next(
            (ac for ac in apps.get_app_configs() if isinstance(ac, TapPluginConfig) and ac.label == slug), None
        )
        if config is None:
            raise CommandError(f"{slug!r} is neither a directory nor a loaded plugin's slug")
        if writing:
            mode = _provenance(installed_plugin_dist_name(slug) or dist_name_for_slug(slug))["mode"]
            if mode != "checkout":
                raise CommandError(
                    f"{slug} is installed as a package; write its manifest in its repository checkout, not in "
                    "the installed copy (pass the checkout's path)"
                )
        return Path(config.path)


def _inside_site_packages(path: Path) -> bool:
    """True when *path* lies under this interpreter's purelib or platlib (an installed copy)."""
    real = path.resolve()
    roots = {Path(sysconfig.get_paths()[key]).resolve() for key in ("purelib", "platlib")}
    return any(real.is_relative_to(root) for root in roots)
