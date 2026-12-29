"""Unit tests for the settings-free pre-boot stage (tap/preboot.py).

These test the pre-Django kernel directly — variable resolution, the plain-JSON
profile reader, uv-install arg building + idempotency, entry-point discovery +
identity check, and the static coherence guard. No Django DB is needed; the one
test that touches settings only reads INSTALLED_APPS to keep the build-baked
transition set honest.

Spec: specs/spec-tap-boot-v0.md (req-boot-preboot, req-boot-install-section,
req-boot-variable-resolution, req-boot-snapshot).
"""

from __future__ import annotations

import importlib.metadata
import logging
import subprocess
from pathlib import Path

import pytest

from tap import preboot
from tap.boot_naming import RECORD_SUFFIX
from tap.compat_floor import COMPAT_FLOOR
from tap.jsonfiles import instance_id
from tap.plugin_identity import dist_names_for_slug

_SHIPPED_PROFILE_IDS = sorted(instance_id(p, role="boot") for p in preboot._boot_dir().glob(f"*{RECORD_SUFFIX}"))


def _tracked_boot_ids() -> set[str] | None:
    """Profile ids of the git-TRACKED boot/*.boot.json files, or None when git can't answer.

    The boot/ glob sees staged records too — a live session migrated per
    req-boot-bootstrap-samsite-rehome legitimately stages the samsite record into
    boot/ (uncommitted), so "what does the REPO ship" is a question only git can
    answer. In a worktree session the container has no resolvable .git (the gitdir
    pointer targets an unmounted host path) — return None and let the caller skip
    the repo-shipping assertion rather than false-alarm on the documented flow.
    """
    boot_dir = preboot._boot_dir()
    try:
        result = subprocess.run(
            ["git", "ls-files", "*.boot.json"],
            cwd=boot_dir,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except OSError, subprocess.TimeoutExpired:
        return None
    if result.returncode != 0:
        return None
    return {line.rsplit("/", 1)[-1].removesuffix(".boot.json") for line in result.stdout.splitlines() if line.strip()}


# --- Variable resolution (req-boot-variable-resolution) ----------------------


def testenv_var_name_mapping() -> None:
    assert preboot.env_var_name("install", "snapshot_before_migrate") == ("TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE")


def testresolve_var_precedence_env_over_profile_over_default(monkeypatch: pytest.MonkeyPatch) -> None:
    section = {"snapshot_before_migrate": True}
    # default wins when neither env nor profile present
    monkeypatch.delenv("TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE", raising=False)
    r = preboot.resolve_var("install", "missing_key", profile_section=section, default=False, is_bool=True)
    assert (r.value, r.source) == (False, "default")
    # profile wins over default
    r = preboot.resolve_var("install", "snapshot_before_migrate", profile_section=section, default=False, is_bool=True)
    assert (r.value, r.source) == (True, "profile")
    # env wins over profile
    monkeypatch.setenv("TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE", "false")
    r = preboot.resolve_var("install", "snapshot_before_migrate", profile_section=section, default=False, is_bool=True)
    assert (r.value, r.source) == (False, "env")


@pytest.mark.spec("req-boot-offline-bool-values-3")
def testresolve_var_empty_env_treated_as_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    # docker-compose materializes an unmapped ${VAR:-} as "" — must NOT read as False.
    monkeypatch.setenv("TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE", "")
    r = preboot.resolve_var("install", "snapshot_before_migrate", profile_section={}, default=True, is_bool=True)
    assert (r.value, r.source) == (True, "default")


@pytest.mark.parametrize(
    "raw,expected", [("true", True), ("1", True), ("on", True), ("false", False), ("no", False), ("0", False)]
)
def test_bool_coercion(monkeypatch: pytest.MonkeyPatch, raw: str, expected: bool) -> None:
    monkeypatch.setenv("TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE", raw)
    r = preboot.resolve_var("install", "snapshot_before_migrate", profile_section=None, default=None, is_bool=True)
    assert r.value is expected


@pytest.mark.spec("req-boot-offline-bool-values-3")
def test_whitespace_only_env_is_still_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE", "  \t")
    r = preboot.resolve_var(
        "install",
        "snapshot_before_migrate",
        profile_section={"snapshot_before_migrate": False},
        default=True,
        is_bool=True,
    )
    assert (r.value, r.source) == (False, "profile")


@pytest.mark.parametrize("raw,expected", [("TRUE", True), (" Off ", False), ("Yes", True)])
def test_bool_words_ignore_case_and_space(monkeypatch: pytest.MonkeyPatch, raw: str, expected: bool) -> None:
    monkeypatch.setenv("TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE", raw)
    r = preboot.resolve_var("install", "snapshot_before_migrate", profile_section=None, default=None, is_bool=True)
    assert r.value is expected


@pytest.mark.spec("req-boot-offline-bool-values-1")
@pytest.mark.parametrize("raw", ["ture", "flase", "2", "enabled"])
def test_an_env_word_that_is_not_boolean_is_refused(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    """A typo is refused, naming the setting, the variable and the value as given; it is never read as false."""
    monkeypatch.setenv("TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE", raw)
    with pytest.raises(preboot._BootSettingValueError) as excinfo:
        preboot.resolve_var("install", "snapshot_before_migrate", profile_section={}, default=True, is_bool=True)
    message = str(excinfo.value)
    assert "install.snapshot_before_migrate" in message
    assert "TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE" in message
    assert repr(raw) in message  # owner ruling Q400: the typo is shown, so it can be fixed from the message


@pytest.mark.spec("req-boot-offline-bool-values-1")
def test_an_env_typo_aborts_pre_boot_before_the_snapshot_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    """The snapshot switch was the silent case: ``ture`` used to turn the restore point off."""
    monkeypatch.setenv("TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE", "ture")
    taken: list[bool] = []
    monkeypatch.setattr(preboot, "_take_snapshot", lambda: taken.append(True))
    with pytest.raises(preboot.PrebootError, match="TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE"):
        preboot._maybe_snapshot({"install": {}})
    assert taken == []


@pytest.mark.spec("req-boot-offline-bool-values-1")
def test_an_env_typo_fails_the_schema_from_models_query(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The entrypoint's query exits non-zero, so the entrypoint aborts rather than reading "false"."""
    monkeypatch.setattr(preboot, "_read_profile", lambda _pid: {"install": {}})
    monkeypatch.setenv("TAP_BOOT_INSTALL__SCHEMA_FROM_MODELS", "ture")
    assert preboot.main(["--profile", "any", "--schema-from-models"]) == 1
    assert capsys.readouterr().out == ""


@pytest.mark.spec("req-boot-offline-bool-values-2")
def test_a_record_string_that_is_not_boolean_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE", raising=False)
    with pytest.raises(preboot._BootSettingValueError) as excinfo:
        preboot.resolve_var(
            "install",
            "snapshot_before_migrate",
            profile_section={"snapshot_before_migrate": "ture"},
            default=True,
            is_bool=True,
        )
    assert "the record's install.snapshot_before_migrate" in str(excinfo.value)
    assert "'ture'" in str(excinfo.value)
    assert "JSON true or false" in str(excinfo.value)


_LEAK_CANARY = "bool-values-leak-canary-7f3a"


@pytest.mark.spec("req-boot-offline-bool-values-2")
@pytest.mark.parametrize(
    "raw,kind",
    [({"token": _LEAK_CANARY}, "object"), ([_LEAK_CANARY], "array")],
    ids=["object", "array"],
)
def test_a_record_object_or_list_is_named_by_type_only(monkeypatch: pytest.MonkeyPatch, raw: object, kind: str) -> None:
    """A configuration block pasted into a boolean field is named by its JSON type and never reaches the log."""
    monkeypatch.delenv("TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE", raising=False)
    with pytest.raises(preboot._BootSettingValueError) as excinfo:
        preboot.resolve_var(
            "install",
            "snapshot_before_migrate",
            profile_section={"snapshot_before_migrate": raw},
            default=True,
            is_bool=True,
        )
    message = str(excinfo.value)
    assert "the record's install.snapshot_before_migrate" in message
    assert f"a JSON {kind}" in message
    assert _LEAK_CANARY not in message


@pytest.mark.spec("req-boot-offline-bool-values-2")
@pytest.mark.parametrize("raw,shown", [(2, "is 2"), (0.5, "is 0.5"), (None, "is null")])
def test_a_record_number_or_null_is_shown_as_given(monkeypatch: pytest.MonkeyPatch, raw: object, shown: str) -> None:
    """Short scalars cannot hold a pasted block, so they are shown as given (owner ruling Q400)."""
    monkeypatch.delenv("TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE", raising=False)
    with pytest.raises(preboot._BootSettingValueError) as excinfo:
        preboot.resolve_var(
            "install",
            "snapshot_before_migrate",
            profile_section={"snapshot_before_migrate": raw},
            default=True,
            is_bool=True,
        )
    assert shown in str(excinfo.value)


@pytest.mark.spec("req-boot-offline-bool-values-2")
@pytest.mark.parametrize("raw", ["false", "no", "true", "yes"])
def test_a_record_string_is_refused_even_when_it_is_a_boolean_word(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    """The record is JSON read before its schema is checked: only a JSON true or false is a boolean there."""
    monkeypatch.delenv("TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE", raising=False)
    with pytest.raises(preboot._BootSettingValueError) as excinfo:
        preboot.resolve_var(
            "install",
            "snapshot_before_migrate",
            profile_section={"snapshot_before_migrate": raw},
            default=True,
            is_bool=True,
        )
    assert repr(raw) in str(excinfo.value)
    assert "JSON true or false" in str(excinfo.value)


@pytest.mark.spec("req-boot-offline-bool-values-2")
def test_a_record_string_false_aborts_pre_boot_instead_of_skipping_the_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``"false"`` in the record must not switch the restore point off on a record the schema would refuse."""
    monkeypatch.delenv("TAP_BOOT_INSTALL__SNAPSHOT_BEFORE_MIGRATE", raising=False)
    taken: list[bool] = []
    monkeypatch.setattr(preboot, "_take_snapshot", lambda: taken.append(True))
    with pytest.raises(preboot.PrebootError, match="JSON true or false"):
        preboot._maybe_snapshot({"install": {"snapshot_before_migrate": "false"}})
    assert taken == []


@pytest.mark.spec("req-boot-schema-from-models-2")
def test_schema_from_models_defaults_on_and_follows_env_over_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every install builds an empty database from the models unless it opts out (D3); the env wins."""
    env = "TAP_BOOT_INSTALL__SCHEMA_FROM_MODELS"
    install: dict[str, object] = {}
    monkeypatch.setattr(preboot, "_read_profile", lambda _pid: {"install": install})
    monkeypatch.setenv(env, "")  # compose's unmapped ${VAR:-} must read as unset, not as false
    assert preboot.resolve_schema_from_models("any") == preboot.ResolvedVar(True, "default")
    install["schema_from_models"] = False
    assert preboot.resolve_schema_from_models("any") == preboot.ResolvedVar(False, "profile")
    monkeypatch.setenv(env, "false")
    assert preboot.resolve_schema_from_models("any") == preboot.ResolvedVar(False, "env")
    monkeypatch.setenv(env, "true")
    assert preboot.resolve_schema_from_models("any") == preboot.ResolvedVar(True, "env")


@pytest.mark.spec("req-boot-schema-from-models-2")
def test_the_schema_from_models_cli_prints_only_the_value(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The entrypoint reads stdout as the value, so nothing else may reach it — and nothing installs."""
    monkeypatch.setattr(preboot, "_read_profile", lambda _pid: {"install": {"schema_from_models": True}})
    monkeypatch.delenv("TAP_BOOT_INSTALL__SCHEMA_FROM_MODELS", raising=False)
    monkeypatch.setattr(preboot, "run_preboot", lambda _pid: pytest.fail("the value query ran pre-boot"))
    assert preboot.main(["--profile", "any", "--schema-from-models"]) == 0
    assert capsys.readouterr().out == "true\n"


# --- Install arg building + idempotency (req-boot-install-section, -preboot-3) --


def test_dist_name_for_slug() -> None:
    """req-tap-plugin-arch-identity-2: the ``<slug>-tap`` suffix leads; the prefix is legacy."""
    assert preboot.dist_name_for_slug("widget") == "widget-tap"
    assert preboot.dist_name_for_slug("aws_core") == "aws-core-tap"
    assert preboot.dist_name_for_slug("git_serious") == "git-serious-tap"
    assert dist_names_for_slug("aws_core") == ("aws-core-tap", "tap-plugin-aws-core")


def test_installed_plugin_dist_name_prefers_new_convention(monkeypatch: pytest.MonkeyPatch) -> None:
    both = {"aws-core-tap", "tap-plugin-aws-core"}
    monkeypatch.setattr(preboot, "_installed_distribution", lambda name: object() if name in both else None)
    assert preboot._installed_plugin_dist_name("aws_core") == "aws-core-tap"
    monkeypatch.setattr(
        preboot, "_installed_distribution", lambda name: object() if name.startswith("tap-plugin-") else None
    )
    assert preboot._installed_plugin_dist_name("aws_core") == "tap-plugin-aws-core"
    monkeypatch.setattr(preboot, "_installed_distribution", lambda name: None)
    assert preboot._installed_plugin_dist_name("aws_core") is None


UV_PIP_PREFIX = ["uv", "pip", "install", "--python", str(preboot._VENV_DIR)]


def test_uv_install_args_git() -> None:
    entry = {"slug": "widget", "source": {"type": "git", "url": "https://x/y.git", "rev": "abc123"}}
    args = preboot._uv_install_args(entry)
    # Bare direct-URL requirement: the distribution name comes from the checkout's own
    # pyproject, so pre-boot never guesses which naming convention the plugin carries.
    assert args == [*UV_PIP_PREFIX, "git+https://x/y.git@abc123"]


def test_uv_install_args_editable() -> None:
    entry = {"slug": "widget", "source": {"type": "editable", "path": "plugins/widget"}}
    args = preboot._uv_install_args(entry)
    assert args[:6] == [*UV_PIP_PREFIX, "--editable"]
    assert args[6].endswith("plugins/widget")


def test_uv_install_args_wheelhouse_relative_dir() -> None:
    entry = {
        "slug": "fedramp_20x_ksi",
        "source": {"type": "wheelhouse", "dir": "wheelhouse", "version": "0.1.1"},
    }
    args = preboot._uv_install_args(entry)
    assert args[:7] == [*UV_PIP_PREFIX, "--no-index", "--find-links"]
    assert args[7].endswith("/wheelhouse")  # resolved under the repo root
    assert args[8] == "fedramp-20x-ksi-tap==0.1.1"


def test_uv_install_args_wheelhouse_absolute_dir_used_as_is() -> None:
    entry = {
        "slug": "fedramp_20x_ksi",
        "source": {"type": "wheelhouse", "dir": "/run/tap-wheelhouse", "version": "0.1.1"},
    }
    args = preboot._uv_install_args(entry)
    assert args == [
        *UV_PIP_PREFIX,
        "--no-index",
        "--find-links",
        "/run/tap-wheelhouse",
        "fedramp-20x-ksi-tap==0.1.1",
    ]


def test_uv_install_args_wheelhouse_requests_the_convention_the_wheel_carries(tmp_path: Path) -> None:
    """Transition (req-tap-plugin-arch-identity-2): a wheelhouse holding a legacy-named wheel
    is asked for that name; one holding the new name — or both — gets the new name."""
    entry = {"slug": "fedramp_20x_ksi", "source": {"type": "wheelhouse", "dir": str(tmp_path), "version": "0.1.1"}}
    assert preboot._uv_install_args(entry)[-1] == "fedramp-20x-ksi-tap==0.1.1"  # empty dir: preferred, fails loud
    (tmp_path / "tap_plugin_fedramp_20x_ksi-0.1.1-py3-none-any.whl").write_bytes(b"")
    assert preboot._uv_install_args(entry)[-1] == "tap-plugin-fedramp-20x-ksi==0.1.1"
    # A NEW-convention wheel at a DIFFERENT version must not steal the pick (Copilot, PR #180).
    (tmp_path / "fedramp_20x_ksi_tap-0.1.0-py3-none-any.whl").write_bytes(b"")
    assert preboot._uv_install_args(entry)[-1] == "tap-plugin-fedramp-20x-ksi==0.1.1"
    (tmp_path / "fedramp_20x_ksi_tap-0.1.1-py3-none-any.whl").write_bytes(b"")
    assert preboot._uv_install_args(entry)[-1] == "fedramp-20x-ksi-tap==0.1.1"


def test_wheelhouse_dist_name_ignores_non_matching_and_malformed_files(tmp_path: Path) -> None:
    """Only a wheel whose PEP 427 project segment is one of the slug's names counts; other
    wheels, non-wheels, and a bare filename with no version segment are ignored."""
    for name in (
        "requests-2.32.0-py3-none-any.whl",
        "fedramp_20x_ksi_tap.whl",
        "fedramp_20x_ksi_tap-0.1.1.tar.gz",
        "notes.txt",
    ):
        (tmp_path / name).write_bytes(b"")
    assert (
        preboot._wheelhouse_dist_name(tmp_path, "fedramp_20x_ksi", "0.1.0") == "fedramp-20x-ksi-tap"
    )  # preferred, nothing matched
    assert preboot._wheelhouse_dist_name(tmp_path / "missing", "fedramp_20x_ksi", "0.1.0") == "fedramp-20x-ksi-tap"
    (tmp_path / "tap_plugin_fedramp_20x_ksi-0.1.0-py3-none-any.whl").write_bytes(b"")
    assert preboot._wheelhouse_dist_name(tmp_path, "fedramp_20x_ksi", "0.1.0") == "tap-plugin-fedramp-20x-ksi"
    assert preboot._wheelhouse_dist_name(tmp_path, "fedramp_20x_ksi", "9.9.9") == "fedramp-20x-ksi-tap"  # wrong version


def test_uv_install_args_unknown_source_raises() -> None:
    entry = {"slug": "x", "source": {"type": "svn"}}
    with pytest.raises(preboot.PrebootError):
        preboot._uv_install_args(entry)


# --- Profile reading (req-boot-install-section-2) ----------------------------


def test_read_profile_missing_raises() -> None:
    with pytest.raises(preboot.PrebootError) as excinfo:
        preboot._read_profile("does-not-exist-profile")
    message = str(excinfo.value)
    # Reads the real repo boot/ dir, so the shipped baseline must be enumerated.
    assert "Available in boot/:" in message
    assert "core_dev" in message
    # The rehomed-profile road (req-boot-bootstrap-samsite-rehome): a profile absent
    # from core may ship in its plugin repo — the error must teach the pointer form.
    assert "--from" in message


def test_read_plugin_owned_install_profile(tmp_path) -> None:
    # req-tap-plugin-arch-layout-6: a plugin may ship its own standalone boot profile that
    # is read as a plain file, NOT resolved through boot/ by id. Synthetic here so the
    # test stays decoupled from any specific plugin's records (the former genericom
    # example was deleted with that plugin).
    import json

    profile = {
        "version": 1,
        "description": "synthetic plugin-owned standalone profile",
        "install": {
            "plugins": [{"slug": "widget", "enabled": True, "source": {"type": "editable", "path": "plugins/widget"}}]
        },
    }
    path = tmp_path / "widget.boot.json"
    path.write_text(json.dumps(profile), encoding="utf-8")

    loaded = json.loads(path.read_text(encoding="utf-8"))
    entries = preboot._install_plugin_specs(loaded)
    assert [e["slug"] for e in entries] == ["widget"]
    assert entries[0]["source"]["type"] == "editable"


def test_install_plugin_specs_filters_disabled() -> None:
    profile = {
        "install": {
            "plugins": [
                {"slug": "a", "enabled": True, "source": {"type": "path", "path": "p"}},
                {"slug": "b", "enabled": False, "source": {"type": "path", "path": "p"}},
            ]
        }
    }
    assert [e["slug"] for e in preboot._install_plugin_specs(profile)] == ["a"]


def test_install_plugins_preflights_credentials_before_installing_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The install loop must not start when a declared credential is unsatisfiable
    (req-tap-plugin-arch-source-secret-7). `_run_install` is a tripwire: reaching it means
    the first plugin was already being pulled before the second one's missing credential
    was discovered — the failure mode the preflight exists to end."""
    empty_store = tmp_path / "secrets"
    empty_store.mkdir()
    monkeypatch.setattr(preboot, "_secrets_root", lambda: empty_store)
    monkeypatch.setattr(
        preboot,
        "_run_install",
        lambda *a, **k: pytest.fail("an install ran despite an unsatisfiable credential"),
    )
    entries = [
        {
            "slug": slug,
            "enabled": True,
            "source": {"type": "git", "url": f"https://example.invalid/{slug}", "rev": "v1", "credential": cred},
        }
        for slug, cred in (("a", "org-a-ro"), ("b", "org-b-ro"))
    ]

    with pytest.raises(preboot.PrebootError) as excinfo:
        preboot._install_plugins(entries, "someprofile")

    message = str(excinfo.value)
    assert "org-a-ro" in message and "org-b-ro" in message  # BOTH, in one verdict
    assert "someprofile" in message


def test_install_plugins_is_unaffected_when_no_credential_is_declared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A public git source declares nothing, so the preflight is a no-op and the install
    proceeds — the preflight must not invent a requirement (req-tap-plugin-arch-source-secret-5)."""
    monkeypatch.setattr(preboot, "_secrets_root", lambda: tmp_path / "absent")
    monkeypatch.setattr(preboot, "_is_satisfied", lambda entry: False)
    ran: list[str] = []

    class _Ok:
        returncode = 0
        stderr = ""

    def _record_install(args: list[str], cred: object) -> _Ok:
        ran.append(args[-1])
        return _Ok()

    monkeypatch.setattr(preboot, "_run_install", _record_install)
    entry = {"slug": "a", "enabled": True, "source": {"type": "git", "url": "https://example.invalid/a", "rev": "v1"}}

    preboot._install_plugins([entry], "someprofile")

    assert len(ran) == 1


def test_population_seed_slugs_filters_type_and_enabled() -> None:
    profile = {
        "population": {
            "steps": [
                {"type": "seed-plugin", "plugin": "a", "enabled": True},
                {"type": "seed-plugin", "plugin": "b", "enabled": False},
                {"type": "fire-collector", "key": "k", "enabled": True},
            ]
        }
    }
    assert preboot._population_seed_slugs(profile) == ["a"]


# --- Entry-point discovery identity check (req-boot-preboot) ------------------


def test_resolve_tap_plugins_identity_mismatch_raises() -> None:
    entries = [{"slug": "genericom", "source": {"type": "path", "path": "p"}}]
    # discovered has a DIFFERENT key than the declared slug
    with pytest.raises(preboot.PrebootError, match="identity mismatch"):
        preboot._resolve_tap_plugins(entries, {"other": "other.apps.OtherConfig"})


def test_resolve_tap_plugins_happy() -> None:
    entries = [{"slug": "genericom", "source": {"type": "path", "path": "p"}}]
    got = preboot._resolve_tap_plugins(entries, {"genericom": "tap_plugin.genericom.apps.GenericomConfig"})
    assert got == ["tap_plugin.genericom.apps.GenericomConfig"]


# --- Conformance gate (req-tap-plugin-arch-identity-5) ----------------------------


def test_namespace_segment() -> None:
    assert preboot._namespace_segment("tap_plugin.genericom.apps.GenericomConfig") == ("tap_plugin", "genericom")
    # A top-level (non-namespaced) AppConfig has the wrong shape.
    assert preboot._namespace_segment("genericom.apps.GenericomConfig") == ("genericom", "apps")


def _conformance_entries() -> list[dict[str, object]]:
    return [{"slug": "genericom", "source": {"type": "path", "path": "p"}}]


def test_conformance_gate_happy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preboot, "_installed_distribution", lambda name: object())
    monkeypatch.setattr(preboot, "_manifest_slug", lambda entry, dist: entry["slug"])
    discovered = {"genericom": "tap_plugin.genericom.apps.GenericomConfig"}
    preboot._conformance_gate(_conformance_entries(), discovered)  # no raise


def test_conformance_gate_missing_distribution(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preboot, "_installed_distribution", lambda name: None)
    monkeypatch.setattr(preboot, "_manifest_slug", lambda entry, dist: entry["slug"])
    discovered = {"genericom": "tap_plugin.genericom.apps.GenericomConfig"}
    with pytest.raises(preboot.PrebootError, match="no installed distribution") as excinfo:
        preboot._conformance_gate(_conformance_entries(), discovered)
    # The message names both conventions so an operator sees exactly what would have passed.
    assert "genericom-tap" in str(excinfo.value) and "tap-plugin-genericom" in str(excinfo.value)


def test_conformance_gate_accepts_legacy_distribution_with_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """req-tap-plugin-arch-identity-2 transition: a plugin still installed under the deprecated
    ``tap-plugin-<slug>`` name boots, and the gate says so at WARNING so the rename is visible."""
    monkeypatch.setattr(
        preboot, "_installed_distribution", lambda name: object() if name.startswith("tap-plugin-") else None
    )
    monkeypatch.setattr(preboot, "_manifest_slug", lambda entry, dist: entry["slug"])
    discovered = {"genericom": "tap_plugin.genericom.apps.GenericomConfig"}
    with caplog.at_level(logging.WARNING, logger="tap.preboot"):
        preboot._conformance_gate(_conformance_entries(), discovered)  # no raise
    assert any("deprecated distribution name 'tap-plugin-genericom'" in r.getMessage() for r in caplog.records)


def test_conformance_gate_new_convention_is_silent(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(preboot, "_installed_distribution", lambda name: object() if name.endswith("-tap") else None)
    monkeypatch.setattr(preboot, "_manifest_slug", lambda entry, dist: entry["slug"])
    discovered = {"genericom": "tap_plugin.genericom.apps.GenericomConfig"}
    with caplog.at_level(logging.WARNING, logger="tap.preboot"):
        preboot._conformance_gate(_conformance_entries(), discovered)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_conformance_gate_wrong_namespace(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preboot, "_installed_distribution", lambda name: object())
    monkeypatch.setattr(preboot, "_manifest_slug", lambda entry, dist: entry["slug"])
    # A top-level (non-namespaced) AppConfig — the MVP's old shape — must fail closed.
    discovered = {"genericom": "genericom.apps.GenericomConfig"}
    with pytest.raises(preboot.PrebootError, match="namespace"):
        preboot._conformance_gate(_conformance_entries(), discovered)


def test_conformance_gate_manifest_slug_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preboot, "_installed_distribution", lambda name: object())
    monkeypatch.setattr(preboot, "_manifest_slug", lambda entry, dist: "impostor")
    discovered = {"genericom": "tap_plugin.genericom.apps.GenericomConfig"}
    with pytest.raises(preboot.PrebootError, match="manifest slug"):
        preboot._conformance_gate(_conformance_entries(), discovered)


# --- Compatibility-floor gate (req-tap-plugin-extdev-compat-floor) ----------------


def _compat_entries() -> list[dict[str, object]]:
    return [{"slug": "genericom", "source": {"type": "path", "path": "p"}}]


def _floor(monkeypatch: pytest.MonkeyPatch, requires_tap: str | None, core: str = "0.6.0") -> None:
    monkeypatch.setattr(preboot, "_installed_distribution", lambda name: object())
    monkeypatch.setattr(preboot, "_manifest_path_for", lambda entry, dist: "unused")
    monkeypatch.setattr(preboot, "_read_manifest_requires_tap", lambda path: requires_tap)
    monkeypatch.setattr("tap.core_version.core_tap_version", lambda: core)


@pytest.mark.spec("req-tap-plugin-extdev-compat-floor-2")
def test_requires_tap_gate_satisfied(monkeypatch: pytest.MonkeyPatch) -> None:
    _floor(monkeypatch, ">=0.6,<0.7", core="0.6.1")
    preboot._requires_tap_gate(_compat_entries())  # no raise


@pytest.mark.spec("req-tap-plugin-extdev-compat-floor-2")
def test_requires_tap_gate_violated_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    _floor(monkeypatch, ">=0.7", core="0.6.0")
    with pytest.raises(preboot.PrebootError, match="requires TAP >=0.7 but the running core is 0.6.0"):
        preboot._requires_tap_gate(_compat_entries())


@pytest.mark.spec("req-tap-plugin-extdev-compat-floor-4")
def test_requires_tap_gate_refuses_a_plugin_that_declares_no_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    _floor(monkeypatch, None)

    def _boom() -> str:
        raise AssertionError("the refusal comes before the core version is resolved")

    monkeypatch.setattr("tap.core_version.core_tap_version", _boom)
    with pytest.raises(preboot.PrebootError, match="genericom' declares no requires_tap") as refused:
        preboot._requires_tap_gate(_compat_entries())
    assert f'">={COMPAT_FLOOR}"' in str(refused.value), "the refusal names what to declare"


@pytest.mark.spec("req-tap-plugin-extdev-compat-floor-4")
@pytest.mark.parametrize("requires_tap", [">=0.5.1", ">=0.5,<0.7", "~=0.5", "==0.1.0", ">=0.6.0rc1"])
def test_requires_tap_gate_refuses_a_floor_below_the_compatibility_floor(
    monkeypatch: pytest.MonkeyPatch, requires_tap: str
) -> None:
    # The running core satisfies some of these ranges; the floor refuses them all the same.
    _floor(monkeypatch, requires_tap, core="0.6.0")
    with pytest.raises(preboot.PrebootError, match=f"below TAP's compatibility floor {COMPAT_FLOOR}"):
        preboot._requires_tap_gate(_compat_entries())


@pytest.mark.spec("req-tap-plugin-extdev-compat-floor-4")
def test_requires_tap_gate_refuses_a_range_with_no_lower_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    _floor(monkeypatch, "<0.7")
    with pytest.raises(preboot.PrebootError, match="declares no lower bound"):
        preboot._requires_tap_gate(_compat_entries())


@pytest.mark.spec("req-tap-plugin-extdev-compat-floor-4")
@pytest.mark.parametrize("requires_tap", [">=0.6.0", "~=0.6", ">=0.6,<0.7"])
def test_requires_tap_gate_admits_a_floor_at_the_compatibility_floor(
    monkeypatch: pytest.MonkeyPatch, requires_tap: str
) -> None:
    _floor(monkeypatch, requires_tap, core="0.6.0")
    preboot._requires_tap_gate(_compat_entries())


def test_requires_tap_gate_unresolvable_core_with_floor_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    from tap.core_version import CoreVersionError

    _floor(monkeypatch, f">={COMPAT_FLOOR}")

    def _unresolvable() -> str:
        raise CoreVersionError("no version")

    monkeypatch.setattr("tap.core_version.core_tap_version", _unresolvable)
    with pytest.raises(preboot.PrebootError, match="running core version cannot be determined"):
        preboot._requires_tap_gate(_compat_entries())


# --- Install reconciliation guard (req-boot-install-section-5) ----------------


def test_reconciliation_guard_happy() -> None:
    # Installed set exactly equals the declared+enabled set → no raise.
    entries = [{"slug": "genericom", "source": {"type": "path", "path": "p"}}]
    preboot._reconciliation_guard(entries, {"genericom": "tap_plugin.genericom.apps.GenericomConfig"})


def test_reconciliation_guard_undeclared_extra_fails() -> None:
    # A package-mode plugin installed on disk but not in the profile's `install` set.
    entries = [{"slug": "genericom", "source": {"type": "path", "path": "p"}}]
    discovered = {
        "genericom": "tap_plugin.genericom.apps.GenericomConfig",
        "rogue": "tap_plugin.rogue.apps.RogueConfig",
    }
    with pytest.raises(preboot.PrebootError, match="reconciliation"):
        preboot._reconciliation_guard(entries, discovered)


def test_reconciliation_guard_installed_but_disabled_fails() -> None:
    # _install_plugin_specs drops disabled entries, so a disabled-but-still-installed
    # plugin surfaces here as an undeclared extra (venv/profile drift), and fails closed.
    entries: list[dict[str, object]] = []
    with pytest.raises(preboot.PrebootError, match="reconciliation"):
        preboot._reconciliation_guard(entries, {"genericom": "tap_plugin.genericom.apps.GenericomConfig"})


# --- Static coherence guard (req-boot-install-section-3) ----------------------


def test_static_coherence_guard_passes_for_build_baked(monkeypatch: pytest.MonkeyPatch) -> None:
    # A build-baked slug seeded in population, absent from `install`, must pass.
    # BUILD_BAKED_PLUGIN_SLUGS is empty as of 2026-07-02 (initial plugin migration
    # complete — gryphon_playground, the last build-baked plugin, went package-mode),
    # so there is no real build-baked slug to exercise the branch with. Monkeypatch a
    # synthetic one in to keep the guard's "build-baked counts as available" path
    # covered against a future re-introduced build-baked plugin.
    monkeypatch.setattr(preboot, "BUILD_BAKED_PLUGIN_SLUGS", frozenset({"synthetic_build_baked"}))
    profile = {"population": {"steps": [{"type": "seed-plugin", "plugin": "synthetic_build_baked", "enabled": True}]}}
    preboot._static_coherence_guard(profile, install_slugs=set())  # no raise


def test_static_coherence_guard_passes_for_installed() -> None:
    profile = {"population": {"steps": [{"type": "seed-plugin", "plugin": "genericom", "enabled": True}]}}
    preboot._static_coherence_guard(profile, install_slugs={"genericom"})  # no raise


def test_static_coherence_guard_fails_for_unknown() -> None:
    profile = {"population": {"steps": [{"type": "seed-plugin", "plugin": "typo_plugin", "enabled": True}]}}
    with pytest.raises(preboot.PrebootError, match="static coherence guard"):
        preboot._static_coherence_guard(profile, install_slugs={"genericom"})


# --- Build-baked transition set stays honest against settings ----------------


def test_build_baked_matches_installed_apps() -> None:
    """BUILD_BAKED_PLUGIN_SLUGS must equal the plugins hardcoded in INSTALLED_APPS.

    Keeps the transition constant from silently drifting as plugins migrate to
    package-mode (a stale entry would make the coherence guard wave through an
    uninstalled slug). genericom is package-mode, so it is intentionally absent.
    """
    from django.conf import settings

    hardcoded = {
        app.split(".")[1] for app in settings.INSTALLED_APPS if app.startswith("plugins.") and app.endswith("Config")
    }
    assert preboot.BUILD_BAKED_PLUGIN_SLUGS == hardcoded


# --- Every SHIPPED profile is coherent (guards profile↔migration drift) -------


def test_shipped_profiles_exist() -> None:
    """Sanity: the enumeration found the real boot/ profiles (not an empty glob).

    samsite is deliberately absent from the TRACKED set: its record ships inside
    tap-plugin-samsite (req-boot-bootstrap-samsite-rehome); the plugin's own suite
    covers it. The negative assert consults git, not the glob — a migrated live
    session legitimately STAGES the samsite record into boot/ (uncommitted), and
    that documented flow must not red the suite. Where git cannot answer (worktree
    sessions in-container), the repo-shipping half is skipped; CI's real-clone
    checkout enforces it.
    """
    assert "core_ci" in _SHIPPED_PROFILE_IDS
    tracked = _tracked_boot_ids()
    if tracked is None:
        pytest.skip("git unavailable — cannot distinguish staged from tracked boot records")
    assert "samsite" not in tracked


@pytest.mark.parametrize("profile_id", _SHIPPED_PROFILE_IDS)
def test_shipped_profile_is_coherent(profile_id: str) -> None:
    """Every real boot/<id>.boot.json passes the static coherence guard.

    This is the test that would have caught the `base` regression: after the
    package-mode migration, plugins the profile seeds are no longer build-baked,
    so a profile that seeds them without an `install` entry fatally aborts
    pre-boot at spawn time. The unit tests above exercise the guard with
    synthetic profiles and `test_profile.py` load/parses the real ones, but
    nothing crossed the two — so profile↔migration drift shipped and only
    surfaced on a fresh spawn elsewhere. Mirror exactly what `run_preboot` feeds
    the guard (parse the `install` section → slugs → guard), reading the real
    shipped profile, without touching the venv.
    """
    profile = preboot._read_profile(profile_id)
    install_slugs = {e["slug"] for e in preboot._install_plugin_specs(profile)}
    # Raises PrebootError if a seeded plugin is neither installed nor build-baked.
    preboot._static_coherence_guard(profile, install_slugs)


class TestWheelhouseDigestPin:
    """A wheelhouse source pins a coordinate; the digest pins the bytes.

    Spec: specs/spec-tap-boot-v0.md (req-tap-plugin-arch-sources-6). The git arm is
    content-addressed by its rev; these cover the offline arm, which is the one an
    airgapped operator relies on and which had no content check at all.
    """

    @staticmethod
    def _wheelhouse(tmp_path, body: bytes = b"wheel-bytes"):
        (tmp_path / "demo_tap-1.2.3-py3-none-any.whl").write_bytes(body)
        return {
            "slug": "demo",
            "source": {"type": "wheelhouse", "dir": str(tmp_path), "version": "1.2.3"},
        }

    def test_matching_digest_passes(self, tmp_path):
        import hashlib

        entry = self._wheelhouse(tmp_path)
        entry["source"]["sha256"] = hashlib.sha256(b"wheel-bytes").hexdigest()
        preboot._verify_wheelhouse_digest(entry)  # no raise

    def test_mismatched_digest_is_fatal(self, tmp_path):
        entry = self._wheelhouse(tmp_path)
        entry["source"]["sha256"] = "00" * 32
        with pytest.raises(preboot.PrebootError, match="does not match the declared"):
            preboot._verify_wheelhouse_digest(entry)

    def test_swapped_bytes_at_the_same_version_are_caught(self, tmp_path):
        """The actual attack: same coordinate, different content."""
        import hashlib

        entry = self._wheelhouse(tmp_path, body=b"honest")
        entry["source"]["sha256"] = hashlib.sha256(b"honest").hexdigest()
        (tmp_path / "demo_tap-1.2.3-py3-none-any.whl").write_bytes(b"swapped")
        with pytest.raises(preboot.PrebootError):
            preboot._verify_wheelhouse_digest(entry)

    def test_absent_digest_warns_and_proceeds(self, tmp_path, caplog):
        """Optional today so existing records boot; the absence must be visible, not silent."""
        entry = self._wheelhouse(tmp_path)
        with caplog.at_level(logging.WARNING):
            preboot._verify_wheelhouse_digest(entry)
        assert "declares no sha256" in caplog.text

    def test_declared_digest_with_no_matching_wheel_is_FATAL(self, tmp_path):
        """The bypass window: a declared digest with nothing to check it against.

        The first version of this function returned quietly here, deferring to uv's
        not-found error. That is fail-OPEN — if this matcher and uv's disagree, uv
        installs bytes nothing verified. Caught in review of PR #226.
        """
        entry = {
            "slug": "demo",
            "source": {"type": "wheelhouse", "dir": str(tmp_path), "version": "9.9.9", "sha256": "00" * 32},
        }
        with pytest.raises(preboot.PrebootError, match="refusing to install unverified"):
            preboot._verify_wheelhouse_digest(entry)

    def test_no_digest_and_no_wheel_still_defers_to_uv(self, tmp_path):
        """With nothing declared there is nothing to bypass; uv owns not-found."""
        entry = {"slug": "demo", "source": {"type": "wheelhouse", "dir": str(tmp_path), "version": "9.9.9"}}
        preboot._verify_wheelhouse_digest(entry)  # no raise

    def test_every_matching_wheel_is_verified_not_just_the_first(self, tmp_path):
        """A coordinate can resolve to several wheels (platform tags); one pass is not enough."""
        import hashlib

        (tmp_path / "demo_tap-1.2.3-py3-none-any.whl").write_bytes(b"honest")
        (tmp_path / "demo_tap-1.2.3-py3-none-manylinux1.whl").write_bytes(b"IMPOSTOR")
        entry = {
            "slug": "demo",
            "source": {
                "type": "wheelhouse",
                "dir": str(tmp_path),
                "version": "1.2.3",
                "sha256": hashlib.sha256(b"honest").hexdigest(),
            },
        }
        with pytest.raises(preboot.PrebootError, match="does not match the declared"):
            preboot._verify_wheelhouse_digest(entry)

    def test_pep503_normalised_names_match(self, tmp_path):
        """`-`, `_` and `.` runs collapse — the matcher must not miss a legitimate wheel."""
        import hashlib

        (tmp_path / "demo.tap-1.2.3-py3-none-any.whl").write_bytes(b"wheel-bytes")
        entry = {
            "slug": "demo",
            "source": {
                "type": "wheelhouse",
                "dir": str(tmp_path),
                "version": "1.2.3",
                "sha256": hashlib.sha256(b"wheel-bytes").hexdigest(),
            },
        }
        preboot._verify_wheelhouse_digest(entry)  # no raise


# ---------------------------------------------------------------------------
# A restart reinstalls its plugins from the cache, with no network (Issue# 1551 - tap), and a
# DNS failure says so (Issue# 1543 - tap)
# ---------------------------------------------------------------------------


class _Dist:
    def __init__(self, dist_name: str, version: str) -> None:
        self.metadata = {"Name": dist_name}
        self.version = version


def _plugin_src(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    requires: str | None,
    venv: list[_Dist],
    backend: str = "hatchling.build",
) -> Path:
    if requires is not None:
        (tmp_path / "pyproject.toml").write_text(
            f'[project]\nname = "widget-tap"\n[build-system]\nrequires = {requires}\nbuild-backend = "{backend}"\n'
        )
    monkeypatch.setattr(importlib.metadata, "distributions", lambda path=None: iter(venv))
    monkeypatch.setattr(preboot, "_venv_site_packages", lambda: [])
    return tmp_path


_BACKENDS = [_Dist("hatchling", "1.33.0"), _Dist("hatch-vcs", "0.5.0"), _Dist("editables", "0.6")]


def test_a_plugin_whose_backend_the_venv_holds_builds_without_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The restart path: the locked backends are in the venv, so the reinstall needs no index."""
    src = _plugin_src(tmp_path, monkeypatch, '["hatchling>=1.27", "hatch-vcs"]', _BACKENDS)

    assert preboot._build_isolation_args(src, "widget") == ["--no-build-isolation-package", "widget-tap"]


@pytest.mark.parametrize(
    "requires",
    [
        '["setuptools>=61"]',  # another backend, not in the venv
        '["hatchling>=99"]',  # a version outside the locked one
        '["hatchling[extra]"]',  # extras cannot be checked against the venv
        '["not a requirement!"]',
        '["hatchling @ https://example.invalid/hatchling-1.33.0-py3-none-any.whl"]',  # provenance unprovable
        None,  # no build-system table: PEP 517's setuptools fallback
    ],
)
def test_a_plugin_whose_backend_the_venv_does_not_satisfy_keeps_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, requires: str | None
) -> None:
    src = _plugin_src(tmp_path, monkeypatch, requires, _BACKENDS)

    with caplog.at_level(logging.INFO, logger="tap.preboot"):
        assert preboot._build_isolation_args(src, "widget") == []

    assert "builds in isolation (needs the package index)" in caplog.text


def test_a_backend_other_than_hatchling_keeps_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hook-time build requirements are known for hatchling only; setuptools may ask for more."""
    src = _plugin_src(tmp_path, monkeypatch, '["hatchling"]', _BACKENDS, backend="setuptools.build_meta")

    assert preboot._build_isolation_args(src, "widget") == []


def test_the_isolation_log_never_carries_the_raw_requirement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A direct URL can carry credentials; the log names the package only."""
    src = _plugin_src(
        tmp_path, monkeypatch, '["hatchling @ https://user:s3cret@example.invalid/hatchling.whl"]', _BACKENDS
    )

    with caplog.at_level(logging.INFO, logger="tap.preboot"):
        assert preboot._build_isolation_args(src, "widget") == []

    assert "does not satisfy hatchling" in caplog.text
    assert "s3cret" not in caplog.text and "example.invalid" not in caplog.text


def test_a_requirement_whose_marker_does_not_apply_is_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = _plugin_src(tmp_path, monkeypatch, '["hatchling", "pywin32; sys_platform == \'win32\'"]', _BACKENDS)

    assert preboot._build_isolation_args(src, "widget") == ["--no-build-isolation-package", "widget-tap"]


def test_editable_and_path_installs_carry_the_decision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = _plugin_src(tmp_path, monkeypatch, '["hatchling"]', _BACKENDS)
    monkeypatch.setattr(preboot, "REPO_ROOT", tmp_path.parent)

    editable = preboot._uv_install_args({"slug": "w", "source": {"type": "editable", "path": src.name}})
    path = preboot._uv_install_args({"slug": "w", "source": {"type": "path", "path": src.name}})

    assert editable == [*UV_PIP_PREFIX, "--no-build-isolation-package", "widget-tap", "--editable", str(src)]
    assert path == [*UV_PIP_PREFIX, "--no-build-isolation-package", "widget-tap", str(src)]


def test_a_dns_failure_names_name_resolution_and_gvproxy() -> None:
    message = preboot._dns_hint("cause: Failed to fetch: https://pypi.org/simple/hatchling/\n  cause: dns error")

    assert "name resolution failed" in message and "gvproxy" in message
    assert "UV_CONCURRENT_DOWNLOADS" in message and "local network policy" in message


def test_any_other_failure_carries_no_dns_hint() -> None:
    assert preboot._dns_hint("No solution found when resolving") == ""


class _Result:
    def __init__(self, returncode: int, stderr: str = "") -> None:
        self.returncode = returncode
        self.stderr = stderr


def _install_with(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, results: list[_Result], source: dict[str, str] | None = None
) -> list[list[str]]:
    monkeypatch.setattr(preboot, "_secrets_root", lambda: tmp_path / "absent")
    monkeypatch.setattr(preboot, "_is_satisfied", lambda entry: False)
    ran: list[list[str]] = []

    def _run(args: list[str], cred: object) -> _Result:
        ran.append(args)
        return results[len(ran) - 1]

    monkeypatch.setattr(preboot, "_run_install", _run)
    entry = {"slug": "w", "enabled": True, "source": source or {"type": "editable", "path": "plugins/w"}}
    preboot._install_plugins([entry], "someprofile")
    return ran


def test_a_reinstall_reads_the_cache_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The restart path: everything is in the uv cache, so the one install never touches the network."""
    ran = _install_with(monkeypatch, tmp_path, [_Result(0)])

    assert len(ran) == 1 and ran[0][:4] == ["uv", "pip", "install", "--offline"]


def test_a_cache_miss_retries_with_the_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="tap.preboot"):
        ran = _install_with(
            monkeypatch,
            tmp_path,
            [_Result(1, "hint: Packages were unavailable because the network was disabled."), _Result(0)],
        )

    assert [a[3] == "--offline" for a in ran] == [True, False]
    assert ran[1] == preboot._uv_install_args({"slug": "w", "source": {"type": "editable", "path": "plugins/w"}})
    assert "not all in the uv cache" in caplog.text


def test_when_both_attempts_fail_the_online_error_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(preboot.PrebootError, match="name resolution failed"):
        _install_with(
            monkeypatch, tmp_path, [_Result(1, "  cause: x was not found in the cache"), _Result(1, "dns error")]
        )


def test_an_offline_failure_that_is_not_a_cache_miss_is_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A build error is reported as it stands; it never quietly becomes a network install."""
    with pytest.raises(preboot.PrebootError, match="install failed"):
        _install_with(monkeypatch, tmp_path, [_Result(1, "Failed to build `w` with hatchling")])


def test_cache_miss_words_inside_build_output_do_not_trigger_the_online_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only uv's own `error:`/`cause:`/`hint:` lines count; a build log that says the words does not."""
    build_log = "  [stderr] my_hook: the network was disabled, so I give up\nerror: Failed to build `w`"
    with pytest.raises(preboot.PrebootError, match="install failed"):
        _install_with(monkeypatch, tmp_path, [_Result(1, build_log)])


@pytest.mark.parametrize(
    "hatch",
    [
        '[tool.hatch.build.hooks.custom]\npath = "hook.py"',
        '[tool.hatch.build.targets.wheel.hooks.vcs]\nversion-file = "_v.py"',
        '[tool.hatch.build.targets.wheel]\ndependencies = ["cython"]',
    ],
)
def test_hatch_build_hooks_or_target_dependencies_keep_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hatch: str
) -> None:
    """Hatchling can ask for more build requirements from these at build time than requires lists."""
    src = _plugin_src(tmp_path, monkeypatch, '["hatchling"]', _BACKENDS)
    with open(src / "pyproject.toml", "a", encoding="utf-8") as fh:
        fh.write(hatch + "\n")

    assert preboot._build_isolation_args(src, "widget") == []


# Verbatim stderr of `uv pip install --offline` (uv 0.13.12, in the session container) for the two
# cache misses pre-boot meets: a registry package it has not cached, and a git commit it has not
# fetched. If a uv upgrade rewords these, this test fails rather than a dev boot.
_UV_REGISTRY_MISS = """error: No solution found when resolving dependencies
  cause: Because toolz==0.11.0 needs to be downloaded from a registry and you require toolz==0.11.0, \
we can conclude that your requirements are unsatisfiable.

hint: Packages were unavailable because the network was disabled. When the network is disabled, \
registry packages may only be read from the cache.
"""
_UV_GIT_MISS = """   Updating https://github.com/unified-systems-com/grid-fixtures-tap (0000000000000000000000000000000000000001)
error: Git operation failed
  cause: failed to fetch into: <cache>/git-v2/db/<hash>
  cause: failed to fetch commit `0000000000000000000000000000000000000001`
  cause: Remote Git fetches are not allowed because network connectivity is disabled (i.e., with `--offline`)
"""


@pytest.mark.parametrize("stderr", [_UV_REGISTRY_MISS, _UV_GIT_MISS, _UV_REGISTRY_MISS.upper()])
def test_real_uv_cache_miss_output_is_retried_online(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stderr: str
) -> None:
    """uv's own cache-miss output, registry and git, takes the online retry; so does a change of case."""
    ran = _install_with(monkeypatch, tmp_path, [_Result(1, stderr), _Result(0)])

    assert [a[3] == "--offline" for a in ran] == [True, False]


def test_a_wheelhouse_install_gets_one_offline_attempt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Air-gapped by design: --offline as well as --no-index, and no online retry on any failure."""
    monkeypatch.setattr(preboot, "_verify_wheelhouse_digest", lambda entry: None)
    monkeypatch.setattr(preboot, "_uv_install_args", lambda entry: [*UV_PIP_PREFIX, "--no-index", "w==1"])
    ran: list[list[str]] = []
    monkeypatch.setattr(preboot, "_secrets_root", lambda: tmp_path / "absent")
    monkeypatch.setattr(preboot, "_is_satisfied", lambda entry: False)

    def _run(args: list[str], cred: object) -> _Result:
        ran.append(args)
        return _Result(1, _UV_REGISTRY_MISS)  # a real cache miss: elsewhere it would be retried online

    monkeypatch.setattr(preboot, "_run_install", _run)

    with pytest.raises(preboot.PrebootError):
        preboot._install_plugins([{"slug": "w", "enabled": True, "source": {"type": "wheelhouse"}}], "p")

    assert len(ran) == 1 and ran[0][:4] == ["uv", "pip", "install", "--offline"] and "--no-index" in ran[0]
