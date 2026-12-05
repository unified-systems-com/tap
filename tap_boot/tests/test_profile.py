"""Boot-profile load / schema-validate / parse (req-boot-profile)."""

from __future__ import annotations

import json

import pytest

from tap_boot.profile import (
    BootProfileError,
    FireCollectorStep,
    SeedPluginStep,
    load_profile,
)


def _write(boot_dir, profile_id: str, data: dict[str, object]) -> None:
    (boot_dir / f"{profile_id}.boot.json").write_text(json.dumps(data))


@pytest.fixture
def boot_dir(tmp_path, monkeypatch):
    monkeypatch.setattr("tap_boot.profile.boot_dir", lambda: tmp_path)
    return tmp_path


# The real-samsite-profile parse test moved with the record: the samsite profile
# re-homed into tap-plugin-samsite (req-boot-bootstrap-samsite-rehome), and its
# parse/resolve coverage now lives in that plugin's shipped suite
# (tap_plugin/samsite/tests/test_boot_record_resolves.py). Mixed seed+fire
# parsing stays covered here synthetically (the fixture-driven tests below), and
# on a real shipped file by test_core_ci_profile_is_seed_only.


def test_core_ci_profile_is_seed_only():
    profile = load_profile("core_ci")
    assert all(isinstance(s, SeedPluginStep) for s in profile.steps)
    assert profile.has_population


def test_missing_profile_raises(boot_dir):
    _write(boot_dir, "present", {"population": {"steps": []}})
    with pytest.raises(BootProfileError, match="not found") as excinfo:
        load_profile("does-not-exist")
    message = str(excinfo.value)
    assert "Available in boot/: present" in message
    # The rehomed-profile road (req-boot-bootstrap-samsite-rehome): a profile absent
    # from core may ship in its plugin repo — the error must teach the pointer form.
    assert "--from" in message


def test_enabled_steps_filters_disabled(boot_dir):
    _write(
        boot_dir,
        "p",
        {
            "version": 1,
            "population": {
                "steps": [
                    {"type": "seed-plugin", "plugin": "a", "enabled": True},
                    {"type": "seed-plugin", "plugin": "b", "enabled": False},
                ]
            },
        },
    )
    profile = load_profile("p")
    assert len(profile.steps) == 2
    assert [s.plugin for s in profile.enabled_steps if isinstance(s, SeedPluginStep)] == ["a"]


def test_on_failure_defaults_to_abort(boot_dir):
    _write(boot_dir, "p", {"version": 1, "population": {"steps": []}})
    assert load_profile("p").on_failure == "abort"


def test_collector_preflight_parses_and_defaults_to_undeclared(boot_dir):
    # Undeclared -> None (the orchestrator's variable ladder then defaults it true,
    # req-boot-obs-preflight-4); a declared false parses through.
    _write(boot_dir, "p", {"version": 1, "population": {"steps": []}})
    assert load_profile("p").collector_preflight is None
    _write(boot_dir, "q", {"version": 1, "population": {"collector_preflight": False, "steps": []}})
    assert load_profile("q").collector_preflight is False


def test_no_population_is_auth_only(boot_dir):
    _write(boot_dir, "p", {"version": 1})
    profile = load_profile("p")
    assert not profile.has_population
    assert profile.steps == ()


def test_schema_rejects_unknown_field(boot_dir):
    _write(
        boot_dir,
        "bad",
        {
            "version": 1,
            "population": {"steps": [{"type": "seed-plugin", "plugin": "a", "enabled": True, "bogus": 1}]},
        },
    )
    with pytest.raises(BootProfileError, match="schema validation"):
        load_profile("bad")


def test_schema_rejects_wrong_version(boot_dir):
    _write(boot_dir, "bad", {"version": 0, "population": {"steps": []}})
    with pytest.raises(BootProfileError, match="schema validation"):
        load_profile("bad")


def test_schema_rejects_bad_step_type(boot_dir):
    _write(
        boot_dir,
        "bad",
        {"version": 1, "population": {"steps": [{"type": "frobnicate", "enabled": True}]}},
    )
    with pytest.raises(BootProfileError, match="schema validation"):
        load_profile("bad")


def test_required_secrets_parse_with_step_refs(boot_dir):
    _write(
        boot_dir,
        "p",
        {
            "version": 1,
            "required_secrets": [
                {"scope": "github_core", "key": "collector", "kind": "github_pat", "note": "read-only PAT"}
            ],
            "population": {
                "steps": [
                    {
                        "type": "fire-collector",
                        "key": "github_core:github_core",
                        "enabled": True,
                        "secrets": ["github_core:collector"],
                    }
                ]
            },
        },
    )
    profile = load_profile("p")
    assert profile.required_secrets[0].ref == "github_core:collector"
    assert profile.required_secrets[0].kind == "github_pat"
    step = profile.steps[0]
    assert isinstance(step, FireCollectorStep)
    assert step.secrets == ("github_core:collector",)


def test_unresolved_step_secret_ref_fails_loud(boot_dir):
    # Rule A (req-boot-required-secrets-3): an enabled step's ref must resolve.
    _write(
        boot_dir,
        "p",
        {
            "version": 1,
            "population": {
                "steps": [
                    {"type": "fire-collector", "key": "x:y", "enabled": True, "secrets": ["github_core:collector"]}
                ]
            },
        },
    )
    with pytest.raises(BootProfileError, match="declares no such entry"):
        load_profile("p")


def test_stale_required_secret_entry_fails_loud(boot_dir):
    # Rule B (req-boot-required-secrets-4): an entry no enabled step references is stale.
    _write(
        boot_dir,
        "p",
        {
            "version": 1,
            "required_secrets": [
                {"scope": "github_core", "key": "collector", "kind": "github_pat", "note": "read-only PAT"}
            ],
            "population": {"steps": []},
        },
    )
    with pytest.raises(BootProfileError, match="referenced by no enabled"):
        load_profile("p")


def test_disabled_step_ref_with_entry_removed_is_valid(boot_dir):
    # The rules compose: disabling a step drops its requirement (rule B forces the
    # entry's removal), and the disabled step's dangling ref must NOT invalidate the
    # profile — rule A is enabled-scoped. Re-enabling fails loud until the entry returns.
    _write(
        boot_dir,
        "p",
        {
            "version": 1,
            "population": {
                "steps": [
                    {"type": "fire-collector", "key": "x:y", "enabled": False, "secrets": ["github_core:collector"]}
                ]
            },
        },
    )
    load_profile("p")  # no raise


def test_duplicate_required_secret_entries_fail_loud(boot_dir):
    entry = {"scope": "github_core", "key": "collector", "kind": "github_pat", "note": "read-only PAT"}
    _write(
        boot_dir,
        "p",
        {
            "version": 1,
            "required_secrets": [entry, dict(entry)],
            "population": {
                "steps": [
                    {"type": "fire-collector", "key": "x:y", "enabled": True, "secrets": ["github_core:collector"]}
                ]
            },
        },
    )
    with pytest.raises(BootProfileError, match="duplicate secrets"):
        load_profile("p")


def test_schema_rejects_required_secret_missing_note(boot_dir):
    # note is load-bearing guidance for the provisioning flow — schema-required.
    _write(
        boot_dir,
        "bad",
        {
            "version": 1,
            "required_secrets": [{"scope": "github_core", "key": "collector", "kind": "github_pat"}],
            "population": {
                "steps": [
                    {"type": "fire-collector", "key": "x:y", "enabled": True, "secrets": ["github_core:collector"]}
                ]
            },
        },
    )
    with pytest.raises(BootProfileError, match="schema"):
        load_profile("bad")


# --------------------------------------------------------------------------- #
# The secrets section (req-tap-aws-secrets, tap#1498)
# --------------------------------------------------------------------------- #

_GH_STEP = {
    "type": "fire-collector",
    "key": "github_core:github_core",
    "enabled": True,
    "secrets": ["github_core:collector"],
}
_OKTA = {
    "id": "acme-okta",
    "type": "openid_connect",
    "display_name": "Acme",
    "description": "test",
    "server_url": "https://acme.okta.com",
    "scopes": ["openid", "email", "profile"],
    "domain_source": "email",
    "allowed_domains": ["acme.com"],
}


def _entry(**over: object) -> dict[str, object]:
    e: dict[str, object] = {
        "scope": "github_core",
        "key": "collector",
        "kind": "github_pat",
        "note": "read-only PAT",
        "source": "aws_secrets_manager",
        "secret_id": "tap/acme/github",
    }
    e.update(over)
    return e


@pytest.mark.spec("req-boot-required-secrets-7")
def test_secrets_section_parses_source_and_secret_id(boot_dir):
    _write(boot_dir, "p", {"version": 1, "secrets": [_entry()], "population": {"steps": [_GH_STEP]}})
    entry = load_profile("p").required_secrets[0]
    assert (entry.source, entry.secret_id) == ("aws_secrets_manager", "tap/acme/github")


@pytest.mark.spec("req-boot-required-secrets-7")
@pytest.mark.parametrize(
    "entry",
    [
        _entry(secret_id="arn:aws-us-gov:secretsmanager:us-gov-west-1:123456789012:secret:tap/acme/github"),
        {k: v for k, v in _entry().items() if k != "secret_id"},
        _entry(source="disk"),  # disk with a secret_id
        {k: v for k, v in _entry().items() if k not in ("source", "secret_id")},  # `secrets` requires source
        _entry(value="hunter2"),  # no value field, ever
    ],
)
@pytest.mark.spec("req-boot-required-secrets-7")
def test_schema_refuses_a_malformed_secrets_entry(boot_dir, entry):
    _write(boot_dir, "bad", {"version": 1, "secrets": [entry], "population": {"steps": [_GH_STEP]}})
    with pytest.raises(BootProfileError, match="schema validation"):
        load_profile("bad")


@pytest.mark.spec("req-boot-required-secrets-7")
def test_secrets_and_required_secrets_together_are_refused(boot_dir):
    _write(
        boot_dir,
        "bad",
        {"version": 1, "secrets": [_entry()], "required_secrets": [_entry()], "population": {"steps": [_GH_STEP]}},
    )
    with pytest.raises(BootProfileError, match="schema validation"):
        load_profile("bad")


@pytest.mark.spec("req-boot-required-secrets-7")
def test_legacy_required_secrets_warns_and_reads_as_disk(boot_dir, caplog):
    legacy = {"scope": "github_core", "key": "collector", "kind": "github_pat", "note": "read-only PAT"}
    _write(boot_dir, "p", {"version": 1, "required_secrets": [legacy], "population": {"steps": [_GH_STEP]}})
    entry = load_profile("p").required_secrets[0]
    assert entry.source == "disk"
    assert "[b5e1]" in caplog.text and "[b5e2]" in caplog.text


@pytest.mark.spec("req-boot-required-secrets-8")
def test_auth_and_install_credentials_count_as_consumers(boot_dir, caplog):
    record = {
        "version": 1,
        "secrets": [
            _entry(scope="auth", key="acme-okta", kind="oidc_client", secret_id="tap/acme/okta"),
            _entry(scope="tap_plugins.source", key="acme_repo", secret_id="tap/acme/repo"),
        ],
        "auth": {"description": "test", "providers": [_OKTA]},
        "install": {
            "plugins": [
                {
                    "slug": "acme",
                    "enabled": True,
                    "source": {
                        "type": "git",
                        "url": "https://github.com/acme/acme-tap",
                        "rev": "0" * 40,
                        "credential": "acme_repo",
                    },
                }
            ]
        },
    }
    _write(boot_dir, "p", record)
    try:
        load_profile("p")  # neither entry is stale: an auth provider and an install source consume them
    except BootProfileError as exc:  # pragma: no cover - surfaces a schema mismatch in the fixture
        pytest.fail(str(exc))
    assert "[b5e3]" not in caplog.text


@pytest.mark.spec("req-boot-required-secrets-8")
def test_an_undeclared_auth_secret_warns_for_one_release(boot_dir, caplog):
    _write(boot_dir, "p", {"version": 1, "auth": {"description": "test", "providers": [_OKTA]}})
    load_profile("p")
    assert "[b5e3]" in caplog.text and "1 auth provider or install source consumer" in caplog.text


@pytest.mark.spec("req-boot-required-secrets-8")
def test_a_device_flow_provider_consumes_no_secret(boot_dir, caplog):
    gh = {
        "id": "demo-github",
        "type": "github_oauth",
        "display_name": "GitHub",
        "description": "test",
        "allowed_user_ids": [1],
        "device_flow": True,
        "client_id": "Ov23liEXAMPLE",
    }
    _write(boot_dir, "p", {"version": 1, "auth": {"description": "test", "providers": [gh]}})
    load_profile("p")
    assert "[b5e3]" not in caplog.text


def test_shipped_operator_sso_declares_its_oidc_secret():
    entry = load_profile("operator_sso").required_secrets[0]
    assert (entry.ref, entry.kind, entry.source) == ("auth:example-google", "oidc_client", "disk")
