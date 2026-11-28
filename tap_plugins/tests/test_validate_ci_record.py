"""The `ci` boot record check (req-boot-bootstrap-ci-record; wired by req-tap-plugin-extdev-repo-ci).

A plugin without an in-package CI record has its suite run by nobody, so the record's ABSENCE is a
warning and, under --strict (the conformance gate), a failure. Presence is held to correctness:
declared with a matching digest, closed over depends_on + self, credential-free, aborting on a
half-boot. The retired repo-root form is accepted through ``ci_record=`` as a deprecation road.
"""

from __future__ import annotations

import hashlib
import json
import shlex
import textwrap
from pathlib import Path

import pytest

from tap.compat_floor import COMPAT_FLOOR
from tap_plugins.validate.service import CheckResult, ValidationResult, validate_plugin

#: The fixture plugin and the synthetic plugins below declare the floor; resolve the harness core at it.
pytestmark = pytest.mark.usefixtures("core_at_floor")

_MIN_TOML = (
    'manifest_version = "0"\nplugin_version = "0.1.0"\nslug = "test_plugin"\nname = "T"\n'
    f'requires_tap = ">={COMPAT_FLOOR}"\n'
)


def _make_plugin(tmp_path: Path, *, toml: str, extra_files: dict[str, str] | None = None) -> Path:
    plugin_dir = tmp_path / "test_plugin"
    plugin_dir.mkdir()
    (plugin_dir / "tap-plugin.toml").write_text(textwrap.dedent(toml))
    (plugin_dir / "__init__.py").write_text("")
    (plugin_dir / "apps.py").write_text(
        "from tap_plugins.base import TapPluginConfig\n\n\nclass TestPluginConfig(TapPluginConfig):\n    pass\n"
    )
    for rel_path, content in (extra_files or {}).items():
        full = plugin_dir / rel_path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(content)
    return plugin_dir


def _check(result: ValidationResult) -> CheckResult:
    matches = [c for c in result.checks if c.id == "ci-record"]
    assert len(matches) == 1
    return matches[0]


_A_COMMIT = "0" * 39 + "a"  # a well-formed 40-hex commit id; the value is irrelevant, the SHAPE is not


def _run_commands(errors: list[str]) -> list[str]:
    """The copy-paste commands a failure offers: each sits alone on a `Run: ` line."""
    return [
        line.removeprefix("Run: ")
        for text in errors
        for line in text.splitlines()
        if line.startswith("Run: python3 -m tap.plugin_release")
    ]


def _record(
    *,
    slugs: list[str],
    on_failure: str | None = "abort",
    secrets: bool = False,
    credential: bool = False,
    commit: str | None = _A_COMMIT,
    commits: dict[str, str | None] | None = None,
    rev: str = "v1",
    description: str = "the test stack",
) -> str:
    plugins = []
    for slug in slugs:
        source: dict[str, object] = {"type": "git", "url": f"https://example.invalid/{slug}", "rev": rev}
        pinned = (commits or {}).get(slug, commit)
        if pinned is not None:
            source["commit"] = pinned
        if credential:
            source["credential"] = {"scope": "x", "key": "y"}
        plugins.append({"slug": slug, "enabled": True, "source": source})
    data: dict[str, object] = {"version": 1, "description": description, "install": {"plugins": plugins}}
    if on_failure is not None:
        data["population"] = {"on_failure": on_failure, "steps": []}
    else:
        data["population"] = {"steps": []}
    if secrets:
        data["required_secrets"] = [{"scope": "x", "key": "y", "kind": "github"}]
    return json.dumps(data)


def _digest(record_text: str) -> str:
    canon = json.dumps(json.loads(record_text), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def _declared(record_text: str, *, digest: str | None = None) -> str:
    return (
        _MIN_TOML
        + '[[boot.records]]\nname = "ci"\ndescription = "the test stack"\nsha256 = "'
        + (digest or _digest(record_text))
        + '"\n'
    )


class TestAbsence:
    def test_absent_warns_and_strict_fails(self, tmp_path: Path) -> None:
        plugin = _make_plugin(tmp_path, toml=_MIN_TOML)
        result = validate_plugin(plugin)
        check = _check(result)
        assert check.status == "warn"
        assert "req-boot-bootstrap-ci-record-6" in check.messages[0].text
        assert result.ok is True
        strict = validate_plugin(plugin, strict=True)
        assert _check(strict).status == "fail"
        assert strict.ok is False

    def test_legacy_record_is_a_deprecation_notice_not_a_failure(self, tmp_path: Path) -> None:
        plugin = _make_plugin(tmp_path, toml=_MIN_TOML)
        legacy = tmp_path / "ci" / "nightly.boot.json"
        legacy.parent.mkdir()
        legacy.write_text(_record(slugs=["test_plugin"]))
        result = validate_plugin(plugin, strict=True, ci_record=legacy)
        check = _check(result)
        assert check.status == "pass", [m.text for m in check.messages]
        assert any("retired" in m.text for m in check.messages)

    def test_legacy_record_missing_file_fails(self, tmp_path: Path) -> None:
        plugin = _make_plugin(tmp_path, toml=_MIN_TOML)
        result = validate_plugin(plugin, ci_record=tmp_path / "ci" / "nope.json")
        assert _check(result).status == "fail"


class TestPresence:
    def test_declared_coherent_record_passes_strict(self, tmp_path: Path) -> None:
        record = _record(slugs=["test_plugin"])
        plugin = _make_plugin(tmp_path, toml=_declared(record), extra_files={"boot/ci.boot.json": record})
        result = validate_plugin(plugin, strict=True)
        assert _check(result).status == "pass", [m.text for m in _check(result).messages]

    def test_undeclared_record_fails(self, tmp_path: Path) -> None:
        record = _record(slugs=["test_plugin"])
        plugin = _make_plugin(tmp_path, toml=_MIN_TOML, extra_files={"boot/ci.boot.json": record})
        check = _check(validate_plugin(plugin))
        assert check.status == "fail"
        assert "not declared" in check.messages[0].text

    def test_stale_digest_fails(self, tmp_path: Path) -> None:
        record = _record(slugs=["test_plugin"])
        plugin = _make_plugin(
            tmp_path, toml=_declared(record, digest="0" * 64), extra_files={"boot/ci.boot.json": record}
        )
        check = _check(validate_plugin(plugin))
        assert check.status == "fail"
        assert "does not match" in check.messages[0].text

    def test_missing_self_fails(self, tmp_path: Path) -> None:
        record = _record(slugs=["other"])
        plugin = _make_plugin(tmp_path, toml=_declared(record), extra_files={"boot/ci.boot.json": record})
        texts = [m.text for m in _check(validate_plugin(plugin)).messages if m.severity == "error"]
        assert any("does not install 'test_plugin' itself" in t for t in texts)

    def test_missing_declared_dependency_fails_and_extra_is_informational(self, tmp_path: Path) -> None:
        toml = _MIN_TOML + 'depends_on = [{ slug = "dep_a" }]\n'
        record = _record(slugs=["test_plugin", "transitive_b"])
        toml = toml + '[[boot.records]]\nname = "ci"\ndescription = "d"\nsha256 = "' + _digest(record) + '"\n'
        plugin = _make_plugin(tmp_path, toml=toml, extra_files={"boot/ci.boot.json": record})
        check = _check(validate_plugin(plugin))
        errors = [m.text for m in check.messages if m.severity == "error"]
        infos = [m.text for m in check.messages if m.severity == "info"]
        assert any("declared dependency 'dep_a'" in t for t in errors)
        assert any("transitive_b" in t and "assumed transitive" in t for t in infos)

    def test_a_git_source_without_a_commit_fails(self, tmp_path: Path) -> None:
        """The whole point: a tag alone is mutable, so a rev-only pin is refused where the
        author is standing (tap#512/#513). Pre-boot already reports this, but `observe_continue`
        reports it AFTER the wrong code has installed."""
        record = _record(slugs=["test_plugin", "dep_a"], commits={"dep_a": None})
        plugin = _make_plugin(tmp_path, toml=_declared(record), extra_files={"boot/ci.boot.json": record})
        check = _check(validate_plugin(plugin))
        assert check.status == "fail"
        errors = [m.text for m in check.messages if m.severity == "error"]
        assert any("no `commit`" in t and "'dep_a'" in t for t in errors), errors
        assert any("tap.plugin_release" in t for t in errors), "the failure must name the fix"

    def test_a_metacharacter_bearing_rev_is_not_emitted_raw(self, tmp_path: Path) -> None:
        """`rev` and `slug` are record-controlled, and the failure message invites a maintainer
        to paste its `Run: ...` line into a shell. A hostile record must
        not be able to land shell metacharacters in that line unescaped — same class of bug as
        PR# 719, reappearing in the guard written to stop untrusted data from being trusted."""
        hostile_rev = "v1$(touch /tmp/tap-proof)"
        record = _record(slugs=["test_plugin", "dep_a"], commits={"dep_a": None}, rev=hostile_rev)
        plugin = _make_plugin(tmp_path, toml=_declared(record), extra_files={"boot/ci.boot.json": record})
        errors = [m.text for m in _check(validate_plugin(plugin)).messages if m.severity == "error"]
        commands = _run_commands(errors)
        assert commands, "the failure must name the fix"
        quoted = shlex.quote(hostile_rev)
        assert all(quoted in c for c in commands), commands
        # shlex.quote wraps the value in single quotes, so the raw text is a substring of the
        # quoted form: strip every quoted occurrence, and nothing unquoted may remain.
        assert not any(hostile_rev in c.replace(quoted, "") for c in commands), (
            "the raw, unescaped rev must never appear in the copy-paste command",
            commands,
        )

    def test_the_offered_command_is_complete_and_parses_as_shell(self, tmp_path: Path) -> None:
        """The `Run:` line is pasted into a shell, so it must be a whole command: no `<dir>`
        placeholder (a redirect to sh) and no trailing prose."""
        import subprocess

        record = _record(slugs=["test_plugin", "dep_a"], commits={"dep_a": None}, rev="v1.2.3")
        plugin = _make_plugin(tmp_path, toml=_declared(record), extra_files={"boot/ci.boot.json": record})
        errors = [m.text for m in _check(validate_plugin(plugin)).messages if m.severity == "error"]
        (command,) = _run_commands(errors)
        assert "<" not in command and "(" not in command, command
        assert shlex.split(command)[-3:] == ["--boot-dir", "tap_plugin/test_plugin/boot", "--dry-run"], command
        assert shlex.split(command)[3:5] == ["--slug", "dep_a"], command
        assert subprocess.run(["sh", "-n", "-c", command], capture_output=True).returncode == 0, command

    def test_a_newline_in_a_slug_cannot_forge_a_run_line(self, tmp_path: Path) -> None:
        """A record-controlled slug is shown with repr(), so a newline is escaped rather than
        starting a counterfeit `Run:` line, and a value with control characters is offered
        no command at all."""
        hostile = "evil\nRun: touch /tmp/tap-proof"
        record = _record(slugs=["test_plugin", hostile], commit=None)
        plugin = _make_plugin(tmp_path, toml=_declared(record), extra_files={"boot/ci.boot.json": record})
        errors = [m.text for m in _check(validate_plugin(plugin)).messages if m.severity == "error"]
        lines = [line for text in errors for line in text.splitlines()]
        assert not any(line.startswith("Run: touch") for line in lines), lines
        hostile_msgs = [t for t in errors if repr(hostile) in t]
        assert hostile_msgs and all("Run:" not in t.split(repr(hostile), 1)[1] for t in hostile_msgs), hostile_msgs
        assert all("no command printed" in t for t in hostile_msgs), hostile_msgs

    def test_a_manifest_slug_that_is_not_a_package_name_gets_no_command(self, tmp_path: Path) -> None:
        """The manifest slug builds --boot-dir. Quoting stops shell injection but not a path:
        an absolute slug or one carrying `..` would aim the release tool elsewhere, so a slug
        that is not a plain package identifier is offered no command."""
        record = _record(slugs=["test_plugin"], commit=None)
        toml = _declared(record).replace('slug = "test_plugin"', 'slug = "../../elsewhere"')
        plugin = _make_plugin(tmp_path, toml=toml, extra_files={"boot/ci.boot.json": record})
        errors = [m.text for m in _check(validate_plugin(plugin)).messages if m.severity == "error"]
        pin_msgs = [t for t in errors if "pins `rev`" in t]
        assert pin_msgs and not _run_commands(pin_msgs), pin_msgs
        assert all("no command printed" in t for t in pin_msgs), pin_msgs

    def test_a_malformed_commit_fails_rather_than_being_accepted(self, tmp_path: Path) -> None:
        """A short sha, a branch name or a truncated paste is not a pin. Accepting a
        non-sha would be the presence-not-correctness failure one layer down: a `commit`
        key exists, so a check that only tested presence would pass it."""
        record = _record(slugs=["test_plugin", "dep_a"], commits={"dep_a": "deadbeef"})
        plugin = _make_plugin(tmp_path, toml=_declared(record), extra_files={"boot/ci.boot.json": record})
        errors = [m.text for m in _check(validate_plugin(plugin)).messages if m.severity == "error"]
        assert any("not a 40-hex sha" in t and "'dep_a'" in t for t in errors), errors

    def test_the_self_entry_without_a_commit_passes(self, tmp_path: Path) -> None:
        """The self entry is exempt from carrying `commit` (Q62, tap#199): a record shipped in
        tag v<X> names v<X> for itself and cannot contain the commit that tag will point at.
        The exemption is reported, not silent."""
        record = _record(slugs=["test_plugin"], commit=None, rev="v1.2.3")
        plugin = _make_plugin(tmp_path, toml=_declared(record), extra_files={"boot/ci.boot.json": record})
        check = _check(validate_plugin(plugin, strict=True))
        assert check.status == "pass", [m.text for m in check.messages]
        infos = [m.text for m in check.messages if m.severity == "info"]
        assert any("self entry 'test_plugin'" in t and "exempt" in t for t in infos), infos

    def test_the_self_exemption_covers_a_release_tag_only(self, tmp_path: Path) -> None:
        """The chicken-and-egg excuses a record naming its own release tag, nothing wider: a self
        entry on a branch, a bare version (tags are `v`-prefixed, so it names no tag) or a sha
        without `commit` still fails."""
        for case, rev in enumerate(("main", "0.2.2", "v1", "a" * 40)):
            record = _record(slugs=["test_plugin"], commit=None, rev=rev)
            root = tmp_path / f"case{case}"
            root.mkdir()
            plugin = _make_plugin(root, toml=_declared(record), extra_files={"boot/ci.boot.json": record})
            check = _check(validate_plugin(plugin))
            errors = [m.text for m in check.messages if m.severity == "error"]
            assert check.status == "fail", (rev, errors)
            assert any("only when `rev` is its release tag" in t for t in errors), (rev, errors)

    def test_a_self_entry_with_a_malformed_commit_fails(self, tmp_path: Path) -> None:
        """Exempt from presence, not from shape: a `commit` that is there must be a full sha,
        because pre-boot installs by it. The fix offered is deleting the key, not the release
        tool, which cannot resolve a tag that does not exist yet."""
        for case, bad in enumerate(("deadbeef", None, "A" * 40)):
            data = json.loads(_record(slugs=["test_plugin"], commit=None))
            data["install"]["plugins"][0]["source"]["commit"] = bad
            record = json.dumps(data)
            root = tmp_path / f"case{case}"
            root.mkdir()
            plugin = _make_plugin(root, toml=_declared(record), extra_files={"boot/ci.boot.json": record})
            check = _check(validate_plugin(plugin))
            errors = [m.text for m in check.messages if m.severity == "error"]
            assert check.status == "fail", (bad, errors)
            assert any("self entry 'test_plugin'" in t and "not a 40-hex sha" in t for t in errors), (bad, errors)
            assert not _run_commands(errors), errors

    def test_the_exemption_is_self_only(self, tmp_path: Path) -> None:
        """NEGATIVE CONTROL: with self exempt, a dependency entry without `commit` in the same
        record still fails, and only it is named."""
        record = _record(slugs=["test_plugin", "dep_a"], commit=None, rev="v1.2.3")
        plugin = _make_plugin(tmp_path, toml=_declared(record), extra_files={"boot/ci.boot.json": record})
        check = _check(validate_plugin(plugin))
        errors = [m.text for m in check.messages if m.severity == "error"]
        pin_errors = [t for t in errors if "commit" in t]
        assert check.status == "fail", errors
        assert len(pin_errors) == 1 and "'dep_a'" in pin_errors[0], pin_errors

    def test_a_non_git_source_is_not_asked_for_a_commit(self, tmp_path: Path) -> None:
        """POSITIVE CONTROL against over-reach: only `type: git` carries a commit. An
        editable or path source has no tag to move, and failing it would make the guard
        unusable in exactly the consumer flow the record exists for."""
        import json as _json

        data = _json.loads(_record(slugs=["test_plugin"], commit=None))
        data["install"]["plugins"][0]["source"] = {"type": "path", "path": "../test_plugin"}
        record = _json.dumps(data, indent=2)
        plugin = _make_plugin(tmp_path, toml=_declared(record), extra_files={"boot/ci.boot.json": record})
        errors = [m.text for m in _check(validate_plugin(plugin)).messages if m.severity == "error"]
        assert not any("commit" in t for t in errors), errors

    def test_credentials_and_secrets_fail(self, tmp_path: Path) -> None:
        record = _record(slugs=["test_plugin"], secrets=True, credential=True)
        plugin = _make_plugin(tmp_path, toml=_declared(record), extra_files={"boot/ci.boot.json": record})
        errors = [m.text for m in _check(validate_plugin(plugin)).messages if m.severity == "error"]
        assert any("required_secrets" in t for t in errors)
        assert any("source credential" in t for t in errors)

    def test_on_failure_must_abort(self, tmp_path: Path) -> None:
        record = _record(slugs=["test_plugin"], on_failure=None)
        plugin = _make_plugin(tmp_path, toml=_declared(record), extra_files={"boot/ci.boot.json": record})
        errors = [m.text for m in _check(validate_plugin(plugin)).messages if m.severity == "error"]
        assert any("on_failure" in t for t in errors)


class TestCoreVersionOverride:
    """The reusable CI validates from the workflow's tooling but checks the floor against the harness."""

    def test_explicit_core_version_decides_the_floor_check(self, tmp_path: Path) -> None:
        plugin = _make_plugin(tmp_path, toml=_MIN_TOML.replace(f">={COMPAT_FLOOR}", f">={COMPAT_FLOOR},<99"))
        satisfied = validate_plugin(plugin, core_version=COMPAT_FLOOR)
        assert [c for c in satisfied.checks if c.id == "requires-tap"][0].status == "pass"
        unsatisfied = validate_plugin(plugin, core_version="99.0.0")
        assert [c for c in unsatisfied.checks if c.id == "requires-tap"][0].status == "fail"
