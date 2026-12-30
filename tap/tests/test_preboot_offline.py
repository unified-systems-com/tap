"""Offline boot in pre-boot: the required ``install.offline`` and what it does when true.

Spec: specs/spec-tap-boot-offline.md (req-boot-offline-declared, req-boot-offline-recorded,
req-boot-offline-preflight, req-boot-offline-no-fetch, req-boot-offline-forge-check,
req-boot-offline-warn-configured). Everything here runs pre-boot's own code with uv and the forge
replaced: an install is a recorded argv, and the forge tag check fails the test if it is reached.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from tap import boot_settings, preboot
from tap.jsonfiles import JsonFileError, load_json_file

_SCHEMA = Path(preboot.REPO_ROOT) / "tap_boot" / "schemas" / "boot.schema.json"
URL = "https://forge.example/org/tap-plugin-widget"
COMMIT = "3356301e676094523943f2bbb055be501a6b42d6"
_OFFLINE_ENV = "TAP_BOOT_INSTALL__OFFLINE"

# What uv 0.13.12 prints for an offline install that needs a registry package it has not cached
# (the same capture tap/tests/test_preboot.py pins for the cache-first install).
_UV_REGISTRY_MISS = """\
  x No solution found when resolving dependencies:
  cause: Because toolz==0.11.0 needs to be downloaded from a registry and you require toolz==0.11.0, \
we can conclude that your requirements are unsatisfiable.

hint: Packages were unavailable because the network was disabled. When the network is disabled, \
registry packages may only be read from the cache.
"""
_UV_GIT_MISS = f"""error: Git operation failed
  cause: failed to fetch commit `{COMMIT}`
  cause: Remote Git fetches are not allowed because network connectivity is disabled (i.e., with `--offline`)
"""


class _Result:
    def __init__(self, returncode: int, stderr: str = "") -> None:
        self.returncode = returncode
        self.stderr = stderr


class _Uv:
    """Stands in for ``uv pip install``: records every argv, answers dry runs and installs by slug."""

    def __init__(self, dry: dict[str, _Result] | None = None, install: dict[str, list[_Result]] | None = None) -> None:
        self.dry = dry or {}
        self.install = install or {}
        self.ran: list[list[str]] = []

    @staticmethod
    def _slug(args: list[str]) -> str:
        target = args[-2] if args[-1] == "--dry-run" else args[-1]
        return target.rsplit("/", 1)[-1].removeprefix("tap-plugin-").split("@", 1)[0]

    def __call__(self, args: list[str], cred: object) -> _Result:
        self.ran.append(args)
        slug = self._slug(args)
        if args[-1] == "--dry-run":
            return self.dry.get(slug, _Result(0))
        queue = self.install.get(slug) or [_Result(0)]
        return queue.pop(0) if len(queue) > 1 else queue[0]

    @property
    def dry_runs(self) -> list[list[str]]:
        return [a for a in self.ran if a[-1] == "--dry-run"]

    @property
    def installs(self) -> list[list[str]]:
        return [a for a in self.ran if a[-1] != "--dry-run"]


def _git(slug: str = "widget", **source: Any) -> dict[str, Any]:
    url = URL.replace("widget", slug)
    return {"slug": slug, "enabled": True, "source": {"type": "git", "url": url, "rev": "v1.0.0", **source}}


def _editable(slug: str, path: Path) -> dict[str, Any]:
    return {"slug": slug, "enabled": True, "source": {"type": "editable", "path": str(path)}}


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Uv:
    """No forge, no credentials, nothing installed; uv is a `_Uv` the test configures."""
    uv = _Uv()
    monkeypatch.setattr(preboot, "_secrets_root", lambda: tmp_path / "absent")
    monkeypatch.setattr(preboot, "_is_satisfied", lambda entry: False)
    monkeypatch.setattr(preboot, "_run_install", uv)
    monkeypatch.setattr(preboot, "check_pin", lambda *a, **k: pytest.fail("the forge tag check was attempted"))
    return uv


@pytest.fixture(autouse=True)
def _hand_off_in_tmp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "run" / "preboot-resolved.json"
    monkeypatch.setenv("TAP_PREBOOT_RESOLVED_FILE", str(path))
    monkeypatch.delenv(_OFFLINE_ENV, raising=False)
    return path


def _plugin_dir(tmp_path: Path, name: str, pyproject: str) -> Path:
    path = tmp_path / name
    path.mkdir()
    (path / "pyproject.toml").write_text(pyproject)
    return path


def _base_record(**install: Any) -> dict[str, Any]:
    return {"version": 1, "identity": {"grid_id": "environment", "secret_key": "environment"}, "install": install}


# --- The setting is declared (req-boot-offline-declared) -----------------------------------------


def _run_preboot_on(monkeypatch: pytest.MonkeyPatch, record: dict[str, Any]) -> list[str]:
    monkeypatch.setattr(preboot, "_read_profile", lambda _pid: record)
    monkeypatch.setattr(preboot, "_install_plugins", lambda *a, **k: pytest.fail("an install ran"))
    return preboot.run_preboot("someprofile")


@pytest.mark.spec("req-boot-offline-bool-values-2")
@pytest.mark.parametrize("layer", ["env", "flag"])
def test_a_record_string_is_refused_even_under_an_override(monkeypatch: pytest.MonkeyPatch, layer: str) -> None:
    """A higher layer winning does not excuse the record's own value: "false" as a string never installs."""
    record = {"install": {"offline": "false", "plugins": [_git(commit=COMMIT)]}}
    if layer == "env":
        monkeypatch.setenv(_OFFLINE_ENV, "false")
        with pytest.raises(preboot.PrebootError, match=r"install\.offline"):
            _run_preboot_on(monkeypatch, record)
    else:
        with boot_settings.flags_in_force({("install", "offline"): "false"}):
            with pytest.raises(preboot.PrebootError, match=r"install\.offline"):
                _run_preboot_on(monkeypatch, record)


@pytest.mark.spec("req-boot-offline-declared-1")
def test_a_record_without_the_key_is_refused_before_any_install(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(preboot.PrebootError, match=r"install\.offline: the boot record does not declare it"):
        _run_preboot_on(monkeypatch, {"install": {"plugins": [_git(commit=COMMIT)]}})


@pytest.mark.spec("req-boot-offline-declared-1")
@pytest.mark.parametrize("install", [{"plugins": []}, None])
def test_the_schema_refuses_a_record_without_the_key(tmp_path: Path, install: dict[str, Any] | None) -> None:
    record = _base_record(offline=False)
    if install is None:
        del record["install"]
    else:
        record["install"] = install
    path = tmp_path / "r.boot.json"
    path.write_text(json.dumps(record))
    with pytest.raises(JsonFileError, match="offline|install"):
        load_json_file(path, schema=_SCHEMA)
    path.write_text(json.dumps(_base_record(offline=False)))
    assert load_json_file(path, schema=_SCHEMA)["install"] == {"offline": False}


@pytest.mark.spec("req-boot-offline-declared-2")
def test_a_record_without_the_install_section_is_refused_naming_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(preboot.PrebootError, match=r"install\.offline"):
        _run_preboot_on(monkeypatch, {"version": 1})


@pytest.mark.spec("req-boot-offline-declared-3")
@pytest.mark.parametrize("layer", ["flag", "env"])
def test_a_layer_above_does_not_excuse_the_record(monkeypatch: pytest.MonkeyPatch, layer: str) -> None:
    if layer == "env":
        monkeypatch.setenv(_OFFLINE_ENV, "false")
        with pytest.raises(preboot.PrebootError, match=r"install\.offline"):
            _run_preboot_on(monkeypatch, {"install": {}})
    else:
        with boot_settings.flags_in_force({("install", "offline"): "false"}):
            with pytest.raises(preboot.PrebootError, match=r"install\.offline"):
                _run_preboot_on(monkeypatch, {"install": {}})


@pytest.mark.spec("req-boot-offline-declared-4")
def test_the_ladder_turns_it_either_way(monkeypatch: pytest.MonkeyPatch) -> None:
    with boot_settings.flags_in_force({("install", "offline"): "true"}):
        resolved = preboot._resolve_offline({"install": {"offline": False}})
    assert (resolved.value, resolved.source) == (True, "flag")
    with boot_settings.flags_in_force({("install", "offline"): "false"}):
        resolved = preboot._resolve_offline({"install": {"offline": True}})
    assert (resolved.value, resolved.source) == (False, "flag")
    monkeypatch.setenv(_OFFLINE_ENV, "true")
    resolved = preboot._resolve_offline({"install": {"offline": False}})
    assert (resolved.value, resolved.source) == (True, "env")
    monkeypatch.setenv(_OFFLINE_ENV, "false")
    resolved = preboot._resolve_offline({"install": {"offline": True}})
    assert (resolved.value, resolved.source) == (False, "env")
    monkeypatch.delenv(_OFFLINE_ENV)
    resolved = preboot._resolve_offline({"install": {"offline": True}})
    assert (resolved.value, resolved.source) == (True, "profile")


@pytest.mark.spec("req-boot-offline-declared-5")
def test_the_flag_is_taken_by_pre_boot_only() -> None:
    flags = boot_settings.parse_set_flags(["install.offline=true"], command=boot_settings.READ_BY_PREBOOT)
    assert flags == {("install", "offline"): "true"}
    with pytest.raises(boot_settings.BootFlagError, match=r"python -m tap\.preboot reads this setting"):
        boot_settings.parse_set_flags(["install.offline=true"], command=boot_settings.READ_BY_BOOT)


@pytest.mark.spec("req-boot-offline-declared-6")
def test_true_is_taken_only_with_the_preflight_in_force(monkeypatch: pytest.MonkeyPatch) -> None:
    """The release that accepts ``true`` hands it to the install with the preflight, never to the online path."""
    seen: list[bool] = []
    monkeypatch.setattr(preboot, "_read_profile", lambda _pid: {"install": {"offline": True, "plugins": []}})
    monkeypatch.setattr(preboot, "_product_manifest", lambda _pid: None)
    monkeypatch.setattr(preboot, "_install_plugins", lambda entries, pid, *, offline: seen.append(offline))
    for gate in ("_resolve_tap_plugins", "_conformance_gate", "_requires_tap_gate", "_reconciliation_guard"):
        monkeypatch.setattr(preboot, gate, lambda *a, **k: [])
    monkeypatch.setattr(preboot, "_dependency_consistency_guard", lambda *a, **k: None)
    monkeypatch.setattr(preboot, "_static_coherence_guard", lambda *a, **k: None)
    monkeypatch.setattr(preboot, "_maybe_snapshot", lambda *a, **k: None)
    monkeypatch.setattr(preboot, "discover_entry_points", dict)
    preboot.run_preboot("someprofile")
    assert seen == [True]


# --- The mode is recorded (req-boot-offline-recorded) -------------------------------------------


@pytest.mark.spec("req-boot-offline-recorded-1")
def test_pre_boot_logs_the_value_and_its_source(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="tap.preboot"):
        with boot_settings.flags_in_force({("install", "offline"): "true"}):
            preboot._resolve_offline({"install": {"offline": False}})
    (line,) = [r.getMessage() for r in caplog.records if "[0f1a]" in r.getMessage()]
    assert line == "[0f1a] install.offline = True (source: flag)"


@pytest.mark.spec("req-boot-offline-recorded-2")
def test_pre_boot_hands_the_value_and_source_on(_hand_off_in_tmp: Path) -> None:
    preboot._hand_on_resolved("someprofile", [preboot.ResolvedVar(True, "env")])
    assert json.loads(_hand_off_in_tmp.read_text()) == {
        "profile": "someprofile",
        "settings": [{"section": "install", "key": "offline", "value": True, "source": "env"}],
    }
    assert boot_settings.read_preboot_resolved() == (
        "someprofile",
        [{"section": "install", "key": "offline", "value": True, "source": "env"}],
    )


@pytest.mark.spec("req-boot-offline-recorded-2")
def test_a_hand_off_that_cannot_be_written_stops_pre_boot(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    blocker = tmp_path / "a-file"
    blocker.write_text("")
    monkeypatch.setenv("TAP_PREBOOT_RESOLVED_FILE", str(blocker / "preboot-resolved.json"))
    with pytest.raises(preboot.PrebootError, match="could not hand the resolved install.offline on"):
        preboot._hand_on_resolved("someprofile", [preboot.ResolvedVar(False, "profile")])


@pytest.mark.parametrize("body", ["[]", "{}", '{"profile": "p", "settings": [{"section": "install"}]}', "not json"])
def test_a_damaged_hand_off_is_refused(_hand_off_in_tmp: Path, body: str) -> None:
    _hand_off_in_tmp.parent.mkdir(parents=True)
    _hand_off_in_tmp.write_text(body)
    with pytest.raises(ValueError):
        boot_settings.read_preboot_resolved()


def test_no_hand_off_reads_as_none() -> None:
    assert boot_settings.read_preboot_resolved() is None


@pytest.mark.spec("req-boot-offline-recorded-2")
def test_a_hand_off_speaks_for_one_boot_only(_hand_off_in_tmp: Path) -> None:
    """Read once: a later boot with no fresh pre-boot finds no hand-off, not an earlier launch's value."""
    preboot._hand_on_resolved("someprofile", [preboot.ResolvedVar(True, "flag")])
    assert boot_settings.read_preboot_resolved() is not None
    assert not _hand_off_in_tmp.exists()
    assert boot_settings.read_preboot_resolved() is None


def test_a_damaged_hand_off_is_left_in_place(_hand_off_in_tmp: Path) -> None:
    _hand_off_in_tmp.parent.mkdir(parents=True)
    _hand_off_in_tmp.write_text("{}")
    with pytest.raises(ValueError):
        boot_settings.read_preboot_resolved()
    assert _hand_off_in_tmp.read_text() == "{}"


# --- One verdict before any install (req-boot-offline-preflight) ---------------------------------


@pytest.mark.spec("req-boot-offline-preflight-1")
def test_every_entry_that_cannot_install_is_named_before_any_install(host: _Uv) -> None:
    host.dry = {"widget": _Result(1, _UV_GIT_MISS), "gadget": _Result(1, _UV_REGISTRY_MISS)}
    with pytest.raises(preboot.PrebootError) as caught:
        preboot._install_plugins([_git(commit=COMMIT), _git("gadget", commit=COMMIT)], "p", offline=True)
    message = str(caught.value)
    assert "2 plugin entries cannot be installed with no outside system; nothing was installed" in message
    assert "'widget'" in message and "'gadget'" in message
    assert host.installs == []


@pytest.mark.spec("req-boot-offline-preflight-2")
def test_an_installed_git_entry_needs_no_forge(host: _Uv, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preboot, "_is_satisfied", lambda entry: True)
    preboot._install_plugins([_git(commit=COMMIT)], "p", offline=True)
    assert host.ran == []


@pytest.mark.spec("req-boot-offline-preflight-3")
def test_a_cached_commit_passes_and_installs_from_the_cache(host: _Uv) -> None:
    preboot._install_plugins([_git(commit=COMMIT)], "p", offline=True)
    (dry,) = host.dry_runs
    (install,) = host.installs
    assert dry[:4] == install[:4] == ["uv", "pip", "install", "--offline"]
    assert install[-1] == f"git+{URL}@{COMMIT}"


@pytest.mark.spec("req-boot-offline-preflight-3")
def test_a_cached_commit_missing_a_dependency_is_named_with_the_package(host: _Uv) -> None:
    host.dry = {"widget": _Result(1, _UV_REGISTRY_MISS)}
    with pytest.raises(
        preboot.PrebootError, match=r"'widget' is not installed at commit .*not in the uv cache: toolz==0\.11\.0"
    ):
        preboot._install_plugins([_git(commit=COMMIT)], "p", offline=True)


@pytest.mark.spec("req-boot-offline-preflight-3")
def test_an_uncached_commit_is_named_with_its_fixes(host: _Uv) -> None:
    host.dry = {"widget": _Result(1, _UV_GIT_MISS)}
    with pytest.raises(preboot.PrebootError) as caught:
        preboot._install_plugins([_git(commit=COMMIT)], "p", offline=True)
    assert f"not in the uv cache: {COMMIT}" in str(caught.value)
    assert "install it ahead of time" in str(caught.value) and "`wheelhouse`" in str(caught.value)


@pytest.mark.spec("req-boot-offline-preflight-4")
def test_a_tag_only_entry_is_named_with_the_fixes_that_apply(host: _Uv) -> None:
    with pytest.raises(preboot.PrebootError) as caught:
        preboot._install_plugins([_git()], "p", offline=True)
    message = str(caught.value)
    assert "pins tag v1.0.0 with no commit, so it needs the forge on every boot" in message
    assert "pin a `commit`" in message and "`wheelhouse` or `path` source" in message
    assert "ahead of time" not in message
    assert host.ran == []


@pytest.mark.spec("req-boot-offline-preflight-5")
def test_an_isolated_build_whose_backend_is_not_cached_is_named_with_its_reason(host: _Uv, tmp_path: Path) -> None:
    src = _plugin_dir(
        tmp_path,
        "w",
        '[project]\nname = "w"\n[build-system]\nrequires = ["setuptools"]\nbuild-backend = "setuptools.build_meta"\n',
    )
    host.dry = {"w": _Result(1, "  cause: setuptools was not found in the cache\n")}
    with pytest.raises(preboot.PrebootError) as caught:
        preboot._install_plugins([_editable("w", src)], "p", offline=True)
    message = str(caught.value)
    assert "'w' builds in isolation (its build backend is not hatchling.build)" in message
    assert "not in the uv cache: setuptools" in message


# uv 0.14's own words for an isolated build whose backend is not cached, from a real offline install.
_UV_BACKEND_MISS = """\
error: Failed to build `w @ file:///src/w`
  cause: Failed to resolve requirements from `build-system.requires`
  cause: No solution found when resolving: `flit-core>=3.2`
  cause: Because flit-core was not found in the cache and you require flit-core>=3.2, we can conclude \
that your requirements are unsatisfiable.
"""


@pytest.mark.spec("req-boot-offline-preflight-3")
@pytest.mark.spec("req-boot-offline-preflight-5")
def test_a_backend_the_dry_run_cannot_see_stops_the_install_named_and_offline(host: _Uv, tmp_path: Path) -> None:
    """Static metadata: the dry run passes, and the build backend's miss surfaces at the install."""
    src = _plugin_dir(
        tmp_path,
        "w",
        '[project]\nname = "w"\nversion = "1"\n[build-system]\nrequires = ["flit-core>=3.2"]\n'
        'build-backend = "flit_core.buildapi"\n',
    )
    host.install = {"w": [_Result(1, _UV_BACKEND_MISS)]}
    with pytest.raises(preboot.PrebootError) as caught:
        preboot._install_plugins([_editable("w", src)], "p", offline=True)
    message = str(caught.value)
    assert "plugin 'w' could not install from the uv cache, and install.offline is true" in message
    assert "not in the uv cache: flit-core" in message
    assert len(host.dry_runs) == 1
    assert len(host.installs) == 1
    assert all("--offline" in argv for argv in host.installs)


def test_a_wheelhouse_is_digest_checked_before_the_dry_run_reads_it(host: _Uv, tmp_path: Path) -> None:
    """uv reads the wheelhouse in the dry run, so a wheel whose bytes are not the declared ones stops first."""
    (tmp_path / "demo_tap-1.2.3-py3-none-any.whl").write_bytes(b"swapped")
    entry = {
        "slug": "demo",
        "enabled": True,
        "source": {"type": "wheelhouse", "dir": str(tmp_path), "version": "1.2.3", "sha256": "00" * 32},
    }
    with pytest.raises(preboot.PrebootError, match="does not match the declared"):
        preboot._install_plugins([entry], "p", offline=True)
    assert host.ran == []


@pytest.mark.spec("req-boot-offline-preflight-1")
def test_a_wheelhouse_mismatch_is_one_problem_and_the_rest_are_still_named(host: _Uv, tmp_path: Path) -> None:
    """A wheel whose bytes are wrong is named in the verdict, beside the entries after it; uv never reads it."""
    (tmp_path / "demo_tap-1.2.3-py3-none-any.whl").write_bytes(b"swapped")
    wheel = {
        "slug": "demo",
        "enabled": True,
        "source": {"type": "wheelhouse", "dir": str(tmp_path), "version": "1.2.3", "sha256": "00" * 32},
    }
    missing = _editable("gone", tmp_path / "gone")
    with pytest.raises(preboot.PrebootError) as caught:
        preboot._install_plugins([wheel, missing], "p", offline=True)
    message = str(caught.value)
    assert "2 plugin entries cannot be installed" in message
    assert "'demo'" in message and "does not match the declared" in message
    assert "'gone'" in message and "is not present" in message
    assert host.ran == []


@pytest.mark.spec("req-boot-offline-preflight-8")
def test_an_entry_is_checked_with_the_earlier_entries_it_may_depend_on(host: _Uv) -> None:
    """The installs run in record order, so a plugin needing a sibling earlier in the record is checked with it."""
    base, dependent = _git("base", commit=COMMIT), _git("dependent", commit=COMMIT)
    preboot._install_plugins([base, dependent], "p", offline=True)
    base_spec, dependent_spec = (f"git+{URL.replace('widget', s)}@{COMMIT}" for s in ("base", "dependent"))
    first, second = host.dry_runs
    assert base_spec in first and dependent_spec not in first
    assert second.index(base_spec) < second.index(dependent_spec) == len(second) - 2
    assert second[3] == "--offline"


@pytest.mark.spec("req-boot-offline-preflight-8")
def test_an_earlier_entry_that_is_named_is_not_counted(host: _Uv) -> None:
    """An earlier entry that cannot install offline is named, and is not carried into the later entry's check."""
    host.dry = {"base": _Result(1, _UV_GIT_MISS)}
    base, dependent = _git("base", commit=COMMIT), _git("dependent", commit=COMMIT)
    with pytest.raises(preboot.PrebootError, match="'base' is not installed at commit"):
        preboot._install_plugins([base, dependent], "p", offline=True)
    assert not any("base" in arg for arg in host.dry_runs[1])
    assert host.installs == []


@pytest.mark.spec("req-boot-offline-preflight-6")
@pytest.mark.spec("req-boot-offline-no-fetch-3")
def test_with_the_flag_off_there_is_no_preflight_and_a_miss_goes_online(
    host: _Uv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tap.git_pin import TAG_MATCHES, TagCheck

    monkeypatch.setattr(preboot, "check_pin", lambda *a, **k: TagCheck(TAG_MATCHES, observed=COMMIT))
    host.install = {"widget": [_Result(1, _UV_REGISTRY_MISS), _Result(0)]}
    preboot._install_plugins([_git(commit=COMMIT)], "p", offline=False)
    assert host.dry_runs == []
    assert [a[3] == "--offline" for a in host.installs] == [True, False]


@pytest.mark.spec("req-boot-offline-preflight-7")
def test_build_hooks_are_named_as_a_warning_and_do_not_fail(
    host: _Uv, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    src = _plugin_dir(
        tmp_path,
        "w",
        '[project]\nname = "w"\n[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n'
        "[tool.hatch.build.hooks.custom]\n",
    )
    with caplog.at_level(logging.INFO, logger="tap.preboot"):
        preboot._install_plugins([_editable("w", src)], "p", offline=True)
    (warning,) = [r.getMessage() for r in caplog.records if "[0f1b]" in r.getMessage()]
    assert "'w'" in warning and "hatch build hooks or target dependencies" in warning
    assert len(host.installs) == 1


def test_an_absent_editable_directory_is_named(host: _Uv, tmp_path: Path) -> None:
    with pytest.raises(preboot.PrebootError, match="its editable directory .* is not present"):
        preboot._install_plugins([_editable("w", tmp_path / "gone")], "p", offline=True)


# --- No outside call, no fallback (req-boot-offline-no-fetch) ------------------------------------


@pytest.mark.spec("req-boot-offline-no-fetch-1")
def test_a_miss_the_preflight_did_not_foresee_is_fatal_and_never_retried(host: _Uv, tmp_path: Path) -> None:
    """The forced miss: the dry run passes, then the install misses the cache."""
    src = _plugin_dir(tmp_path, "w", '[project]\nname = "w"\n')
    host.install = {"w": [_Result(1, _UV_REGISTRY_MISS)]}
    with pytest.raises(preboot.PrebootError) as caught:
        preboot._install_plugins([_editable("w", src)], "p", offline=True)
    assert "could not install from the uv cache, and install.offline is true" in str(caught.value)
    assert "toolz==0.11.0" in str(caught.value)
    assert len(host.installs) == 1


@pytest.mark.spec("req-boot-offline-no-fetch-2")
def test_every_install_carries_offline(host: _Uv, tmp_path: Path) -> None:
    src = _plugin_dir(tmp_path, "w", '[project]\nname = "w"\n')
    preboot._install_plugins([_git(commit=COMMIT), _editable("w", src)], "p", offline=True)
    assert len(host.ran) == 4
    assert all(a[3] == "--offline" for a in host.ran)


# --- Tag check not attempted (req-boot-offline-forge-check) --------------------------------------


@pytest.mark.spec("req-boot-offline-forge-check-1")
@pytest.mark.spec("req-boot-offline-forge-check-2")
def test_no_tag_check_and_one_info_line(host: _Uv, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="tap.preboot"):
        preboot._install_plugins([_git(commit=COMMIT), _git("gadget", commit=COMMIT)], "p", offline=True)
    lines = [r for r in caplog.records if "tag check" in r.getMessage()]
    assert [(r.levelno, r.getMessage()) for r in lines] == [
        (logging.INFO, "[0f1e] pre-boot install: the forge tag check was not made, because install.offline is true")
    ]
    assert not [r for r in caplog.records if "[2e67]" in r.getMessage()]


@pytest.mark.spec("req-boot-offline-forge-check-3")
def test_the_unpinned_flaw_is_still_raised(host: _Uv, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger="tap.preboot"), pytest.raises(preboot.PrebootError):
        preboot._install_plugins([_git()], "p", offline=True)
    flaws = [r for r in caplog.records if getattr(r, "message_code", None) == "FLAW"]
    assert [f.message_data["invariant_id"] for f in flaws] == ["git_source_pins_commit"]  # type: ignore[attr-defined]


# --- Configured dependencies listed (req-boot-offline-warn-configured) ---------------------------


def _with_outside_dependencies() -> dict[str, Any]:
    return {
        "install": {"offline": True},
        "secrets": [
            {"scope": "aws", "key": "creds", "kind": "aws", "note": "n", "source": "aws_secrets_manager"},
            {"scope": "local", "key": "k", "kind": "x", "note": "n", "source": "disk"},
        ],
        "population": {"steps": [{"type": "fire-collector", "key": "aws.pull", "enabled": True}]},
    }


@pytest.mark.spec("req-boot-offline-warn-configured-1")
@pytest.mark.spec("req-boot-offline-warn-configured-2")
def test_one_warning_names_each_and_the_boot_goes_on(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="tap.preboot"):
        preboot._warn_configured(_with_outside_dependencies())
    (warning,) = [r.getMessage() for r in caplog.records]
    assert "secret aws/creds (source aws_secrets_manager)" in warning
    assert "fire-collector step aws.pull" in warning
    assert "population.collector_preflight" in warning
    assert "local/k" not in warning


def test_the_list_covers_the_secret_key_pointer_and_critical_providers() -> None:
    record = _with_outside_dependencies()
    record["identity"] = {"grid_id": "mint", "secret_key": {"secret": "aws:creds"}}
    record["auth"] = {
        "providers": [
            {"id": "corp", "type": "openid_connect"},
            {"id": "spare", "type": "github_oauth", "critical_for_boot": False},
        ]
    }
    found = preboot._configured_outside_dependencies(record)
    assert "identity.secret_key -> aws:creds (source aws_secrets_manager)" in found
    assert "sign-in provider corp (openid_connect, critical_for_boot)" in found
    assert not [f for f in found if "spare" in f]


@pytest.mark.spec("req-boot-offline-warn-configured-3")
def test_quiet_when_there_is_nothing_to_list(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="tap.preboot"):
        preboot._warn_configured({"install": {"offline": True}})
    assert caplog.records == []
