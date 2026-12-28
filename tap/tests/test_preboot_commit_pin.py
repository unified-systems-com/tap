"""Pre-boot installs git plugins by the pinned commit and reports tag drift (tap#512, epic tap#493).

Rulings (George, 2026-09-16/17): the commit decides what installs; a moved or missing tag is a
security ``AppFlaw``, a git source without ``commit`` a security ``InstanceFlaw`` — both
observe-continue, boot proceeds; an unreachable forge is not observable, neither verdict.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest

from tap import preboot
from tap.git_pin import (
    TAG_MATCHES,
    TAG_MISSING,
    TAG_MOVED,
    TAG_NOT_OBSERVABLE,
    TagCheck,
    detail_looks_like_auth_failure,
)

URL = "https://forge.example/org/tap-plugin-widget"
COMMIT = "3356301e676094523943f2bbb055be501a6b42d6"
OTHER = "7f08d0780d7468590507df2a5562fe730d76e8c8"


def _entry(**source: Any) -> dict[str, Any]:
    return {"slug": "widget", "enabled": True, "source": {"type": "git", "url": URL, "rev": "v1.0.0", **source}}


class _Dist:
    def __init__(self, commit_id: str) -> None:
        self._direct_url = json.dumps(
            {"url": URL, "vcs_info": {"vcs": "git", "commit_id": commit_id, "requested_revision": "v1.0.0"}}
        )

    def read_text(self, name: str) -> str | None:
        return self._direct_url if name == "direct_url.json" else None


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture
def records():
    handler = _Capture()
    preboot.logger.addHandler(handler)
    previous = preboot.logger.level
    preboot.logger.setLevel(logging.DEBUG)
    try:
        yield handler.records
    finally:
        preboot.logger.removeHandler(handler)
        preboot.logger.setLevel(previous)


def _flaws(records: list[logging.LogRecord]) -> list[dict[str, Any]]:
    return [r.message_data for r in records if getattr(r, "message_code", None) == "FLAW"]  # type: ignore[attr-defined]


@pytest.mark.spec("req-boot-bootstrap-install-commit-pin")
class TestInstallByCommit:
    def test_the_install_argv_names_the_commit_not_the_tag(self) -> None:
        args = preboot._uv_install_args(_entry(commit=COMMIT))
        assert args[-1] == f"git+{URL}@{COMMIT}"

    def test_an_unpinned_source_still_installs_by_rev(self) -> None:
        assert preboot._uv_install_args(_entry())[-1] == f"git+{URL}@v1.0.0"

    def test_installed_at_the_pinned_commit_is_satisfied(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """POSITIVE CONTROL for the idempotency bug: against the old `commit_id == rev`
        comparison this is False — a tag never equals a commit id, so every boot reinstalled."""
        monkeypatch.setattr(preboot, "_installed_plugin_distribution", lambda slug: _Dist(COMMIT))
        assert preboot._is_satisfied(_entry(commit=COMMIT)) is True

    def test_installed_at_another_commit_is_not_satisfied(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(preboot, "_installed_plugin_distribution", lambda slug: _Dist(OTHER))
        assert preboot._is_satisfied(_entry(commit=COMMIT)) is False

    def test_a_reboot_at_the_pinned_commit_runs_no_install(self, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
        monkeypatch.setattr(preboot, "_secrets_root", lambda: tmp_path / "absent")
        monkeypatch.setattr(preboot, "_installed_plugin_distribution", lambda slug: _Dist(COMMIT))
        monkeypatch.setattr(preboot, "check_pin", lambda *a, **k: TagCheck(TAG_MATCHES, observed=COMMIT))
        monkeypatch.setattr(preboot, "_run_install", lambda *a, **k: pytest.fail("reboot must be a no-op"))
        preboot._install_plugins([_entry(commit=COMMIT)], "someprofile")

    @pytest.mark.parametrize("bad", [COMMIT.upper(), COMMIT[:12], "v1.0.0", 7])
    def test_a_malformed_commit_aborts_before_anything_runs(self, bad: object) -> None:
        with pytest.raises(preboot.PrebootError, match=r"source\.commit"):
            preboot._install_plugin_specs({"install": {"plugins": [_entry(commit=bad)]}})


@pytest.mark.spec("req-boot-bootstrap-install-commit-pin")
class TestTagDriftIsReportedNotBlocking:
    def _check(self, monkeypatch: pytest.MonkeyPatch, result: TagCheck, entry: dict[str, Any]) -> None:
        monkeypatch.setattr(preboot, "check_pin", lambda *a, **k: result)
        preboot._check_git_pin(entry, None, {})

    @pytest.mark.parametrize("state", [TAG_MOVED, TAG_MISSING])
    def test_moved_or_missing_tag_is_a_security_app_flaw(
        self, monkeypatch: pytest.MonkeyPatch, records: list[logging.LogRecord], state: str
    ) -> None:
        self._check(
            monkeypatch,
            TagCheck(state, observed=OTHER if state == TAG_MOVED else None, detail="d"),
            _entry(commit=COMMIT),
        )
        (flaw,) = _flaws(records)
        assert flaw["flaw_class"] == "app"
        assert flaw["flaw_tags"] == ["security"]
        assert flaw["handling"] == "observe_continue"
        assert flaw["context"]["pinned_commit"] == COMMIT
        assert flaw["context"]["tag_state"] == state

    def test_no_commit_is_a_security_instance_flaw_and_asks_no_forge(
        self, monkeypatch: pytest.MonkeyPatch, records: list[logging.LogRecord]
    ) -> None:
        monkeypatch.setattr(preboot, "check_pin", lambda *a, **k: pytest.fail("nothing to compare against"))
        preboot._check_git_pin(_entry(), None, {})
        (flaw,) = _flaws(records)
        assert (flaw["flaw_class"], flaw["flaw_tags"], flaw["handling"]) == (
            "instance",
            ["security"],
            "observe_continue",
        )

    def test_forge_text_is_one_line_at_the_log_site(
        self, monkeypatch: pytest.MonkeyPatch, records: list[logging.LogRecord]
    ) -> None:
        self._check(monkeypatch, TagCheck(TAG_NOT_OBSERVABLE, detail="a\r\n[961d] FLAW forged"), _entry(commit=COMMIT))
        (warning,) = [r for r in records if r.levelno == logging.WARNING]
        assert "\n" not in warning.getMessage() and "\r" not in warning.getMessage()

    def test_a_matching_tag_emits_no_flaw(
        self, monkeypatch: pytest.MonkeyPatch, records: list[logging.LogRecord]
    ) -> None:
        self._check(monkeypatch, TagCheck(TAG_MATCHES, observed=COMMIT), _entry(commit=COMMIT))
        assert _flaws(records) == []

    def test_unobservable_is_a_warning_and_neither_verdict(
        self, monkeypatch: pytest.MonkeyPatch, records: list[logging.LogRecord]
    ) -> None:
        self._check(monkeypatch, TagCheck(TAG_NOT_OBSERVABLE, detail="offline"), _entry(commit=COMMIT))
        assert _flaws(records) == []
        warnings = [r for r in records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "could not verify" in warnings[0].getMessage()

    def test_a_moved_tag_still_installs_the_pinned_commit(self, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
        monkeypatch.setattr(preboot, "_secrets_root", lambda: tmp_path / "absent")
        monkeypatch.setattr(preboot, "_is_satisfied", lambda entry: False)
        monkeypatch.setattr(preboot, "check_pin", lambda *a, **k: TagCheck(TAG_MOVED, observed=OTHER, detail="d"))
        ran: list[str] = []

        class _Ok:
            returncode = 0
            stderr = ""

        def _record(args: list[str], cred: object) -> _Ok:
            ran.append(args[-1])
            return _Ok()

        monkeypatch.setattr(preboot, "_run_install", _record)
        preboot._install_plugins([_entry(commit=COMMIT)], "someprofile")
        assert ran == [f"git+{URL}@{COMMIT}"]

    def test_an_unreachable_forge_costs_one_timeout_per_host_not_per_plugin(
        self, monkeypatch: pytest.MonkeyPatch, records: list[logging.LogRecord]
    ) -> None:
        calls: list[str] = []

        def offline(url: str, *a: Any, **k: Any) -> TagCheck:
            calls.append(url)
            return TagCheck(TAG_NOT_OBSERVABLE, detail="timed out", unreachable=True)

        monkeypatch.setattr(preboot, "check_pin", offline)
        unreachable: dict[str, str] = {}
        other_forge = "https://elsewhere.example/org/tap-plugin-other"
        for entry in (_entry(commit=COMMIT), _entry(commit=COMMIT), _entry(url=other_forge, commit=COMMIT)):
            preboot._check_git_pin(entry, None, unreachable)
        assert calls == [URL, other_forge]
        assert _flaws(records) == []
        assert len([r for r in records if r.levelno == logging.WARNING]) == 3


@pytest.mark.spec("req-boot-bootstrap-install-commit-pin")
class TestAuthShapedFailureNamesTheCredentialAtInstall:
    """tap#2115 and tap#2122. An auth-shaped failure with no declared ``credential`` is named by an
    actionable PrebootError on the INSTALL path, where the install itself was refused. The pin check
    is observe-continue: it warns and never aborts, so a satisfied private entry still boots."""

    _AUTH_DETAIL = "fatal: could not read Username for 'https://github.com': terminal prompts disabled"

    def test_the_pin_check_warns_and_never_aborts_on_auth_without_credential(
        self, monkeypatch: pytest.MonkeyPatch, records: list[logging.LogRecord]
    ) -> None:
        monkeypatch.setattr(
            preboot, "check_pin", lambda *a, **k: TagCheck(TAG_NOT_OBSERVABLE, detail=self._AUTH_DETAIL)
        )
        preboot._check_git_pin(_entry(commit=COMMIT), None, {})  # no raise
        warnings = [r for r in records if r.levelno == logging.WARNING]
        assert len(warnings) == 1 and "could not verify" in warnings[0].getMessage()

    def test_an_unsatisfied_private_entry_with_no_credential_gets_the_actionable_error_at_install(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path
    ) -> None:
        """(d) The install is refused for authentication and the entry declares no credential: the
        operator sees the slug, the URL, both remedies and a shell-quoted probe, at install."""
        monkeypatch.setattr(preboot, "_secrets_root", lambda: tmp_path / "absent")
        monkeypatch.setattr(preboot, "_is_satisfied", lambda entry: False)
        monkeypatch.setattr(
            preboot, "check_pin", lambda *a, **k: TagCheck(TAG_NOT_OBSERVABLE, detail=self._AUTH_DETAIL)
        )

        class _Refused:
            returncode = 128
            stderr = f"fatal: could not read Username for '{URL}': terminal prompts disabled"

        monkeypatch.setattr(preboot, "_run_install", lambda args, cred: _Refused())
        with pytest.raises(preboot.PrebootError) as info:
            preboot._install_plugins([_entry(commit=COMMIT, rev="v1;rm")], "someprofile")
        message = str(info.value)
        assert "widget" in message and URL in message  # slug + URL
        assert '"credential"' in message  # the record edit
        assert "~/tap-secrets/" in message  # the host edit
        assert "PRIVATE" in message and "PUBLIC" in message  # names both outcomes
        assert "'v1;rm'" in message  # the probe's rev is shell-quoted, never spliced raw

    def test_another_sources_auth_failure_on_an_uncredentialed_entry_gets_the_original_error(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path
    ) -> None:
        """tap#2122: an auth failure from a package index (not this entry's git URL or host) must not be
        answered with this plugin's credential advice. It keeps the install error as it stands."""
        monkeypatch.setattr(preboot, "_secrets_root", lambda: tmp_path / "absent")
        monkeypatch.setattr(preboot, "_is_satisfied", lambda entry: False)
        monkeypatch.setattr(
            preboot, "check_pin", lambda *a, **k: TagCheck(TAG_NOT_OBSERVABLE, detail=self._AUTH_DETAIL)
        )

        class _Refused:
            returncode = 1
            stderr = "error: Failed to fetch: https://packages.other.example/simple/dep/ ... 401 Unauthorized"

        monkeypatch.setattr(preboot, "_run_install", lambda args, cred: _Refused())
        with pytest.raises(preboot.PrebootError) as info:
            preboot._install_plugins([_entry(commit=COMMIT)], "someprofile")
        message = str(info.value)
        assert message == "plugin 'widget' install failed (exit 1)"
        assert "credential" not in message

    def test_the_plugin_host_and_a_dependency_index_401_on_separate_lines_get_no_advice(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path
    ) -> None:
        """tap#2122 round 2: the plugin's URL and a package index's 401 on separate lines are two facts about two
        sources. No single line carries both an auth signature and this plugin, so the original error stands."""
        monkeypatch.setattr(preboot, "_secrets_root", lambda: tmp_path / "absent")
        monkeypatch.setattr(preboot, "_is_satisfied", lambda entry: False)

        class _Refused:
            returncode = 1
            stderr = (
                f"error: failed to resolve git dependency {URL}\n"
                "error: Failed to fetch: https://packages.other.example/simple/dep/ ... 401 Unauthorized"
            )

        monkeypatch.setattr(preboot, "_run_install", lambda args, cred: _Refused())
        with pytest.raises(preboot.PrebootError) as info:
            preboot._install_plugins([_entry(commit=COMMIT)], "someprofile")
        assert str(info.value) == "plugin 'widget' install failed (exit 1)"

    def test_an_ssh_refusal_does_not_skip_the_https_check_to_the_same_host(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """tap#2122 round 2: the outage cache is keyed on scheme, host and port. A refused SSH connection says
        nothing about HTTPS to the same hostname, so the HTTPS check still runs."""
        https_url = "https://forge.example/org/tap-plugin-https"
        ssh_url = "ssh://forge.example/org/tap-plugin-ssh"
        calls: list[str] = []

        def check(url: str, rev: str, commit: str, **k: Any) -> TagCheck:
            calls.append(url)
            if url.startswith("ssh://"):
                # Our own subprocess timed out on the SSH endpoint: the only outage evidence the cache accepts.
                return TagCheck(TAG_NOT_OBSERVABLE, detail="git ls-remote timed out after 30s", unreachable=True)
            return TagCheck(TAG_MATCHES, observed=COMMIT)

        monkeypatch.setattr(preboot, "check_pin", check)
        unreachable: dict[str, str] = {}
        preboot._check_git_pin(_entry(url=ssh_url, commit=COMMIT), None, unreachable)
        preboot._check_git_pin(_entry(url=https_url, commit=COMMIT), None, unreachable)
        assert calls == [ssh_url, https_url]
        assert list(unreachable) == ["ssh://forge.example"]

    def test_an_out_of_range_port_does_not_abort_the_advisory_check(self) -> None:
        """tap#2122 round 3: the endpoint key is built without urlparse(...).port, which raises on a bad port."""
        assert preboot._endpoint("https://forge.example:99999/org/x") == "https://forge.example:99999"
        assert preboot._endpoint("https://forge.example/org/x") == "https://forge.example"

    def test_a_dependency_index_on_a_lookalike_host_gets_no_advice(self) -> None:
        """tap#2122 round 3: the host must match as a whole label run, not as a substring of another hostname."""
        url = "https://forge.example/org/widget"
        lookalike = "error: Failed to fetch: https://forge.example.attacker.test/simple/dep ... 401 Unauthorized"
        assert preboot._auth_failure_names_this_source(lookalike, url) is False
        own = "fatal: could not read Username for 'https://forge.example/org/widget': terminal prompts disabled"
        assert preboot._auth_failure_names_this_source(own, url) is True

    def test_a_satisfied_private_entry_with_no_credential_boots_with_a_warning(
        self, monkeypatch: pytest.MonkeyPatch, records: list[logging.LogRecord], tmp_path
    ) -> None:
        """(c) Installed already, and the forge cannot say whether its tag still names the pin: the boot
        carries on with a warning. Nothing is installed, and nothing aborts."""
        monkeypatch.setattr(preboot, "_secrets_root", lambda: tmp_path / "absent")
        monkeypatch.setattr(preboot, "_is_satisfied", lambda entry: True)
        monkeypatch.setattr(
            preboot, "check_pin", lambda *a, **k: TagCheck(TAG_NOT_OBSERVABLE, detail=self._AUTH_DETAIL)
        )
        ran: list[object] = []

        def _record(args: list[str], cred: object) -> None:
            ran.append(args)

        monkeypatch.setattr(preboot, "_run_install", _record)
        preboot._install_plugins([_entry(commit=COMMIT)], "someprofile")  # no raise
        assert ran == []
        assert any(r.levelno == logging.WARNING and "could not verify" in r.getMessage() for r in records)

    def test_a_refusal_for_one_repo_does_not_hide_a_later_public_repo_on_the_same_host(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """(a) Private entry A is refused for auth. It is not a host failure, so it is not cached: public
        entry B on the same host gets its own fresh check and its own verdict."""
        public = "https://forge.example/org/tap-plugin-public"
        seen: list[tuple[str, str]] = []

        def check(url: str, rev: str, commit: str, **k: Any) -> TagCheck:
            seen.append((url, rev))
            if url == URL:
                return TagCheck(TAG_NOT_OBSERVABLE, detail=self._AUTH_DETAIL)
            return TagCheck(TAG_MATCHES, observed=COMMIT)

        monkeypatch.setattr(preboot, "check_pin", check)
        unreachable: dict[str, str] = {}
        preboot._check_git_pin(_entry(commit=COMMIT), None, unreachable)
        preboot._check_git_pin(_entry(url=public, commit=COMMIT), None, unreachable)
        assert [url for url, _ in seen] == [URL, public]
        assert unreachable == {}

    def test_auth_shaped_with_declared_credential_does_not_escalate(
        self, monkeypatch: pytest.MonkeyPatch, records: list[logging.LogRecord]
    ) -> None:
        """When a credential WAS declared and the install-credential preflight resolved it, an
        auth failure here means the credential itself is invalid or revoked — a different class
        the operator reaches for via /provision-secrets, not an escalation at this site."""
        from tap.plugin_source_auth import GitCredential

        cred = GitCredential(host="github.com", username="x", token="ghp_x" * 7)
        monkeypatch.setattr(
            preboot, "check_pin", lambda *a, **k: TagCheck(TAG_NOT_OBSERVABLE, detail=self._AUTH_DETAIL)
        )
        preboot._check_git_pin(_entry(commit=COMMIT, credential="declared"), cred, {})
        warnings = [r for r in records if r.levelno == logging.WARNING]
        assert len(warnings) == 1 and "could not verify" in warnings[0].getMessage()

    def test_non_auth_unobservable_without_credential_still_only_warns(
        self, monkeypatch: pytest.MonkeyPatch, records: list[logging.LogRecord]
    ) -> None:
        """A forge-down / network-timeout fail is NOT auth-shaped — it stays a warning, because
        a forge outage must not turn into a hard abort (tap#512 ruling preserved)."""
        monkeypatch.setattr(preboot, "check_pin", lambda *a, **k: TagCheck(TAG_NOT_OBSERVABLE, detail="timed out"))
        preboot._check_git_pin(_entry(commit=COMMIT), None, {})  # no raise
        warnings = [r for r in records if r.levelno == logging.WARNING]
        assert len(warnings) == 1

    @pytest.mark.parametrize(
        "sig",
        [
            "fatal: could not read Username for 'https://github.com': terminal prompts disabled",
            "fatal: Authentication failed for 'https://github.com/foo/bar'",
            "remote: Invalid username or token. Password authentication is not supported for Git operations.",
            "HTTP 401",
            "401 Unauthorized",
            "FATAL: COULD NOT READ USERNAME ...",  # case-insensitive
        ],
    )
    def test_auth_signatures_recognised(self, sig: str) -> None:
        assert detail_looks_like_auth_failure(sig)

    @pytest.mark.parametrize(
        "non_auth",
        [
            "timed out",
            "Could not resolve host: github.com",
            "offline",
            "skipped: github.com did not answer earlier this boot (timed out)",
            "remote: Repository not found.",  # 404 ambiguous, excluded by design
            "",
            None,
        ],
    )
    def test_non_auth_signatures_not_recognised(self, non_auth: str | None) -> None:
        assert not detail_looks_like_auth_failure(non_auth)
