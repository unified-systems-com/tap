"""The plugin scan manifest: writer, CI match check, and the report's trust decision.

Spec: tap_plugins/specs/spec-tap-plugin-architecture.md ``req-tap-plugin-arch-scan-manifest`` and
tap_plugins/specs/spec-tap-plugin-validation.md ``req-tap-plugin-validate-scan-manifest``
(Issue# 2026 - tap). The pure parts run against tmp_path plugins; the report and command tests need
the app registry and the database.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from tap import plugin_deps
from tap_plugins import report as report_module
from tap_plugins import scan_manifest
from tap_plugins.validate.service import ValidationResult, _check_scan_manifest

SLUG = "sample"


def _plugin(tmp_path: Path, *, version: str = "1.2.3", files: dict[str, str] | None = None) -> Path:
    """A minimal package directory: tap-plugin.toml plus the given source files."""
    pkg = tmp_path / "tap_plugin" / SLUG
    pkg.mkdir(parents=True)
    (pkg / "tap-plugin.toml").write_text(f'slug = "{SLUG}"\nplugin_version = "{version}"\n', encoding="utf-8")
    sources = files if files is not None else {"__init__.py": "", "logic.py": "import tap_plugin.other_core.x\n"}
    for rel, body in sources.items():
        path = pkg / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return pkg


def _no_scan(*_args: Any, **_kwargs: Any) -> set[str]:
    raise AssertionError("the plugin source was scanned although a trusted manifest was present")


# --- writer ---------------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-plugin-arch-scan-manifest-1")
def test_writer_writes_the_canonical_document_beside_tap_plugin_toml(tmp_path: Path) -> None:
    pkg = _plugin(tmp_path)
    path = scan_manifest.write(pkg)
    assert path == pkg / "sample.scan-manifest.json"
    text = path.read_text(encoding="utf-8")
    assert text == scan_manifest.render(
        {"schema_version": 1, "slug": SLUG, "plugin_version": "1.2.3", "observed_imports": ["other_core"]}
    )
    assert text.endswith("}\n")
    assert scan_manifest.read(path)["observed_imports"] == ["other_core"]


@pytest.mark.spec("req-tap-plugin-arch-scan-manifest-2")
def test_writer_resolves_a_repository_root_to_its_one_package(tmp_path: Path) -> None:
    pkg = _plugin(tmp_path)
    assert scan_manifest.resolve_package_dir(tmp_path) == pkg
    assert scan_manifest.resolve_package_dir(pkg) == pkg
    with pytest.raises(scan_manifest.ScanManifestError):
        scan_manifest.resolve_package_dir(tmp_path / "tap_plugin")  # neither a package nor a repo root


@pytest.mark.spec("req-tap-plugin-arch-dependencies-6")
def test_manifest_counts_runtime_imports_only(tmp_path: Path) -> None:
    pkg = _plugin(
        tmp_path,
        files={
            "logic.py": "import tap_plugin.runtime_dep\n",
            "migrations/0001_baseline.py": "from tap_plugin.migration_dep import x\n",
            "tests/test_logic.py": "import tap_plugin.test_only_dep\n",
            "tests/helpers.py": "import tap_plugin.helper_only_dep\n",
            "management/commands/test_connection.py": "import tap_plugin.command_dep\n",
            "conftest.py": "import tap_plugin.conftest_dep\n",
        },
    )
    assert scan_manifest.build(pkg)["observed_imports"] == ["command_dep", "migration_dep", "runtime_dep"]


# --- CI match check ------------------------------------------------------------------------------


@pytest.mark.spec("req-tap-plugin-arch-scan-manifest-3")
def test_check_passes_a_fresh_manifest_and_reports_a_missing_one(tmp_path: Path) -> None:
    pkg = _plugin(tmp_path)
    missing = scan_manifest.check(pkg)
    assert missing.missing and not missing.ok
    scan_manifest.write(pkg)
    assert scan_manifest.check(pkg).ok


@pytest.mark.spec("req-tap-plugin-arch-scan-manifest-3")
def test_check_names_every_field_that_differs_from_a_fresh_scan(tmp_path: Path) -> None:
    pkg = _plugin(tmp_path)
    scan_manifest.write(pkg)
    (pkg / "more.py").write_text("import tap_plugin.new_dep\n", encoding="utf-8")
    (pkg / "tap-plugin.toml").write_text(f'slug = "{SLUG}"\nplugin_version = "1.2.4"\n', encoding="utf-8")
    outcome = scan_manifest.check(pkg)
    assert not outcome.missing
    assert [p.split(" ")[0] for p in outcome.problems] == ["plugin_version", "observed_imports"]


@pytest.mark.spec("req-tap-plugin-arch-scan-manifest-3")
def test_check_reports_an_unreadable_manifest(tmp_path: Path) -> None:
    pkg = _plugin(tmp_path)
    (pkg / "sample.scan-manifest.json").write_text("{not json", encoding="utf-8")
    outcome = scan_manifest.check(pkg)
    assert outcome.problems and outcome.problems[0].startswith("unreadable:")


@pytest.mark.spec("req-tap-plugin-validate-scan-manifest-1")
def test_validator_reports_a_missing_manifest_without_failing_strict(tmp_path: Path) -> None:
    result = ValidationResult(ok=True, level="structure", plugin_path=str(tmp_path), strict=False)
    _check_scan_manifest(_plugin(tmp_path), result)
    (check,) = result.checks
    assert check.id == "scan-manifest" and check.status == "pass"
    (message,) = check.messages
    assert message.severity == "info" and "plugin_scan_manifest" in message.text


@pytest.mark.spec("req-tap-plugin-validate-scan-manifest-2")
def test_validator_fails_a_differing_manifest(tmp_path: Path) -> None:
    pkg = _plugin(tmp_path)
    scan_manifest.write(pkg)
    (pkg / "more.py").write_text("import tap_plugin.new_dep\n", encoding="utf-8")
    result = ValidationResult(ok=True, level="structure", plugin_path=str(tmp_path), strict=False)
    _check_scan_manifest(pkg, result)
    (check,) = result.checks
    assert check.status == "fail"
    assert "observed_imports" in check.messages[0].text


@pytest.mark.spec("req-tap-plugin-validate-scan-manifest-3")
def test_validator_passes_a_matching_manifest(tmp_path: Path) -> None:
    pkg = _plugin(tmp_path)
    scan_manifest.write(pkg)
    result = ValidationResult(ok=True, level="structure", plugin_path=str(tmp_path), strict=False)
    _check_scan_manifest(pkg, result)
    assert result.checks[0].status == "pass"


# --- the report's trust decision ------------------------------------------------------------------


@pytest.mark.spec("req-tap-plugin-arch-scan-manifest-5")
def test_a_trusted_manifest_is_read_without_scanning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pkg = _plugin(tmp_path)
    scan_manifest.write(pkg)
    monkeypatch.setattr(plugin_deps, "scan_observed_imports", _no_scan)
    observed = scan_manifest.resolve_observed_imports(pkg, SLUG, installed_version="1.2.3", mode="package")
    assert observed.slugs == frozenset({"other_core"})
    assert observed.label()["source"] == "manifest"
    assert observed.label()["reason"] == "manifest_matches_install"


@pytest.mark.spec("req-tap-plugin-arch-scan-manifest-4")
@pytest.mark.parametrize(
    ("prepare", "installed_version", "mode", "reason"),
    [
        ("write", "1.2.3", "checkout", "checkout_install"),
        ("none", "1.2.3", "package", "manifest_missing"),
        ("garbage", "1.2.3", "package", "manifest_invalid"),
        ("future_schema", "1.2.3", "package", "manifest_invalid"),
        ("other_slug", "1.2.3", "package", "manifest_invalid"),
        ("write", None, "package", "version_unknown"),
        ("write", "1.2.4", "package", "version_mismatch"),
        # A git install of a commit past the release tag: hatch-vcs gives a dev/local version.
        ("write", "1.2.4.dev3+g611c914", "package", "version_mismatch"),
    ],
)
def test_an_untrusted_manifest_falls_back_to_a_labelled_live_scan(
    tmp_path: Path, prepare: str, installed_version: str | None, mode: str, reason: str
) -> None:
    pkg = _plugin(tmp_path)
    path = pkg / "sample.scan-manifest.json"
    stale = {"schema_version": 1, "slug": SLUG, "plugin_version": "1.2.3", "observed_imports": ["stale_dep"]}
    if prepare == "write":
        path.write_text(scan_manifest.render(stale), encoding="utf-8")
    elif prepare == "garbage":
        path.write_text("[]", encoding="utf-8")
    elif prepare == "future_schema":
        path.write_text(scan_manifest.render({**stale, "schema_version": 2}), encoding="utf-8")
    elif prepare == "other_slug":
        path.write_text(scan_manifest.render({**stale, "slug": "someone_else"}), encoding="utf-8")
    observed = scan_manifest.resolve_observed_imports(pkg, SLUG, installed_version=installed_version, mode=mode)
    # The live scan's answer, never the file's stale one.
    assert observed.slugs == frozenset({"other_core"})
    assert observed.source == "live_scan"
    assert observed.reason == reason
    assert observed.detail


# --- the report, end to end -----------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.spec("req-tap-plugin-arch-scan-manifest-5")
def test_build_report_parses_no_plugin_source_when_every_manifest_is_trusted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every loaded plugin gets a trusted manifest; the scanner raises if anything calls it."""
    from django.apps import apps

    from tap_plugins.base import TapPluginConfig

    slugs = [ac.label for ac in apps.get_app_configs() if isinstance(ac, TapPluginConfig)]
    assert slugs
    for slug in slugs:
        document = {"schema_version": 1, "slug": slug, "plugin_version": "9.9.9", "observed_imports": []}
        (tmp_path / f"{slug}.scan-manifest.json").write_text(scan_manifest.render(document), encoding="utf-8")

    monkeypatch.setattr(scan_manifest, "manifest_path", lambda _pkg, slug: tmp_path / f"{slug}.scan-manifest.json")
    monkeypatch.setattr(
        report_module,
        "_provenance",
        lambda _dist: {"version": "9.9.9", "commit": None, "source": "wheel", "mode": "package"},
    )
    monkeypatch.setattr(plugin_deps, "scan_observed_imports", _no_scan)

    built = report_module.build_report()
    labels = {p["slug"]: p["dependencies"]["observed_imports_source"] for p in built["plugins"]}
    assert set(labels) == set(slugs)
    assert all(label["source"] == "manifest" for label in labels.values()), labels


@pytest.mark.django_db
@pytest.mark.spec("req-tap-plugin-arch-scan-manifest-4")
def test_every_report_row_labels_its_observed_imports() -> None:
    for plugin in report_module.build_report()["plugins"]:
        label = plugin["dependencies"]["observed_imports_source"]
        assert label["source"] in {"manifest", "live_scan"}, plugin["slug"]
        if label["source"] == "live_scan":
            assert label["reason"] != "manifest_matches_install", plugin["slug"]


# --- manage.py plugin_scan_manifest ----------------------------------------------------------------


@pytest.mark.spec("req-tap-plugin-arch-scan-manifest-2")
def test_command_writes_then_checks_a_repository(tmp_path: Path) -> None:
    pkg = _plugin(tmp_path)
    with pytest.raises(CommandError, match="missing"):
        call_command("plugin_scan_manifest", str(tmp_path), "--check")
    call_command("plugin_scan_manifest", str(tmp_path))
    assert json.loads((pkg / "sample.scan-manifest.json").read_text(encoding="utf-8"))["slug"] == SLUG
    call_command("plugin_scan_manifest", str(tmp_path), "--check")


@pytest.mark.spec("req-tap-plugin-arch-scan-manifest-3")
def test_command_check_exits_non_zero_on_a_difference(tmp_path: Path) -> None:
    pkg = _plugin(tmp_path)
    call_command("plugin_scan_manifest", str(pkg))
    (pkg / "more.py").write_text("import tap_plugin.new_dep\n", encoding="utf-8")
    with pytest.raises(CommandError, match="observed_imports"):
        call_command("plugin_scan_manifest", str(pkg), "--check")


@pytest.mark.spec("req-tap-plugin-arch-scan-manifest-2")
def test_command_refuses_to_write_into_a_package_install(monkeypatch: pytest.MonkeyPatch) -> None:
    from django.apps import apps

    from tap_plugins.base import TapPluginConfig

    slug = next(ac.label for ac in apps.get_app_configs() if isinstance(ac, TapPluginConfig))
    monkeypatch.setattr(
        report_module,
        "_provenance",
        lambda _dist: {"version": "9.9.9", "commit": None, "source": "wheel", "mode": "package"},
    )
    with pytest.raises(CommandError, match="installed as a package"):
        call_command("plugin_scan_manifest", slug)


@pytest.mark.spec("req-tap-plugin-arch-scan-manifest-2")
@pytest.mark.parametrize("slug", ["../escape", "/etc/evil", "Not-A-Slug", ""])
def test_writer_refuses_a_slug_that_is_not_a_plugin_slug(tmp_path: Path, slug: str) -> None:
    pkg = tmp_path / "tap_plugin" / "sample"
    pkg.mkdir(parents=True)
    (pkg / "tap-plugin.toml").write_text(f'slug = "{slug}"\nplugin_version = "1.0.0"\n', encoding="utf-8")
    (pkg / "logic.py").write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(scan_manifest.ScanManifestError, match="valid plugin `slug`"):
        scan_manifest.write(pkg)
    assert not list(tmp_path.rglob("*.scan-manifest.json"))


@pytest.mark.spec("req-tap-plugin-arch-scan-manifest-2")
def test_command_refuses_to_write_a_path_inside_site_packages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sysconfig

    pkg = _plugin(tmp_path)
    monkeypatch.setattr(sysconfig, "get_paths", lambda: {"purelib": str(tmp_path), "platlib": str(tmp_path)})
    with pytest.raises(CommandError, match="installed package"):
        call_command("plugin_scan_manifest", str(pkg))
    assert not (pkg / "sample.scan-manifest.json").exists()
    with pytest.raises(CommandError, match="missing"):  # checking an installed copy is still allowed
        call_command("plugin_scan_manifest", str(pkg), "--check")


@pytest.mark.spec("req-tap-plugin-validate-scan-manifest-2")
@pytest.mark.parametrize("shape", ["directory", "dangling_symlink"])
def test_a_manifest_path_that_is_not_a_regular_file_fails_rather_than_reading_as_missing(
    tmp_path: Path, shape: str
) -> None:
    pkg = _plugin(tmp_path)
    path = pkg / "sample.scan-manifest.json"
    if shape == "directory":
        path.mkdir()
    else:
        path.symlink_to(tmp_path / "nowhere.json")
    outcome = scan_manifest.check(pkg)
    assert not outcome.missing and outcome.problems == ("present but not a regular file",)
    result = ValidationResult(ok=True, level="structure", plugin_path=str(tmp_path), strict=False)
    _check_scan_manifest(pkg, result)
    assert result.checks[0].status == "fail"
    observed = scan_manifest.resolve_observed_imports(pkg, SLUG, installed_version="1.2.3", mode="package")
    assert (observed.source, observed.reason) == ("live_scan", "manifest_invalid")


@pytest.mark.spec("req-tap-plugin-arch-scan-manifest-4")
def test_an_unparseable_version_is_never_trusted_even_when_the_strings_match(tmp_path: Path) -> None:
    pkg = _plugin(tmp_path)
    document = {"schema_version": 1, "slug": SLUG, "plugin_version": "not a version", "observed_imports": []}
    (pkg / "sample.scan-manifest.json").write_text(scan_manifest.render(document), encoding="utf-8")
    observed = scan_manifest.resolve_observed_imports(pkg, SLUG, installed_version="not a version", mode="package")
    assert (observed.source, observed.reason) == ("live_scan", "version_mismatch")
    assert observed.slugs == frozenset({"other_core"})
