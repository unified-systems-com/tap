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

# Every record declares its identity (tap#1731); these tests are about other sections, so they take
# the development declaration.
_DEV_IDENTITY = {"grid_id": "environment", "secret_key": "environment"}


def _write(boot_dir, profile_id: str, data: dict[str, object]) -> None:
    # Every record declares install.offline (req-boot-offline-declared); a test that is not about it gets false.
    record = {"identity": _DEV_IDENTITY, "install": {"offline": False}, **data}
    (boot_dir / f"{profile_id}.boot.json").write_text(json.dumps(record))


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
            "offline": False,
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


# --------------------------------------------------------------------------- #
# The identity declaration (req-tap-bake-identity-declared, tap#1731)
# --------------------------------------------------------------------------- #

_KEY_ENTRY = _entry(scope="tap.installation", key="secret_key", kind="django_secret_key", secret_id="tap-ami-x1/secret-key")
_POINTER = {"grid_id": "mint", "secret_key": {"secret": "tap.installation:secret_key"}}


@pytest.mark.spec("req-tap-bake-identity-declared-1")
def test_a_record_without_an_identity_is_refused_at_load(boot_dir):
    (boot_dir / "p.boot.json").write_text(json.dumps({"version": 1, "population": {"steps": []}}))
    with pytest.raises(BootProfileError, match="'identity' is a required property"):
        load_profile("p")


@pytest.mark.spec("req-tap-bake-identity-declared-2")
def test_the_secret_key_pointer_consumes_its_entry(boot_dir):
    # The entry's only consumer is the pointer: it is not stale (rule B).
    _write(boot_dir, "p", {"version": 1, "identity": _POINTER, "secrets": [_KEY_ENTRY]})
    profile = load_profile("p")
    assert profile.identity is not None and profile.identity.secret_ref == "tap.installation:secret_key"
    assert [e.ref for e in profile.required_secrets] == ["tap.installation:secret_key"]


@pytest.mark.spec("req-tap-bake-identity-declared-2")
def test_a_pointer_to_no_entry_or_the_wrong_kind_is_refused_at_load(boot_dir):
    _write(boot_dir, "p", {"version": 1, "identity": _POINTER})
    with pytest.raises(BootProfileError, match="declares no such entry"):
        load_profile("p")
    _write(boot_dir, "p", {"version": 1, "identity": _POINTER, "secrets": [{**_KEY_ENTRY, "kind": "github_pat"}]})
    with pytest.raises(BootProfileError, match="django_secret_key"):
        load_profile("p")


_MINT_IDENTITY = {"grid_id": "mint", "secret_key": "mint"}
_MINT_AUTH = {
    "agent_oauth": {
        "enabled": True,
        "access_token_lifetime_seconds": 3600,
        "refresh_token_lifetime_seconds": 2592000,
        "signing_key_ref": "agent-oauth",
    }
}


def _mint_secret(**over: str) -> dict[str, str]:
    return {"scope": "auth", "key": "agent-oauth", "kind": "oidc_signing_key", "note": "n", "source": "mint", **over}


@pytest.mark.spec("req-tap-bake-minted-secrets-1")
def test_a_record_may_have_its_signing_key_minted(boot_dir) -> None:
    _write(boot_dir, "p", {"version": 1, "identity": _MINT_IDENTITY, "auth": _MINT_AUTH, "secrets": [_mint_secret()]})
    (entry,) = load_profile("p").required_secrets
    assert (entry.scope, entry.key, entry.kind, entry.source) == ("auth", "agent-oauth", "oidc_signing_key", "mint")


@pytest.mark.spec("req-tap-bake-minted-secrets-3")
def test_minting_a_kind_with_no_generator_is_refused_at_load(boot_dir) -> None:
    _write(
        boot_dir,
        "p",
        {"version": 1, "identity": _MINT_IDENTITY, "auth": _MINT_AUTH, "secrets": [_mint_secret(kind="github_pat")]},
    )
    with pytest.raises(BootProfileError, match="kind 'github_pat' has no generator"):
        load_profile("p")


@pytest.mark.spec("req-tap-bake-minted-secrets")
def test_minting_on_a_record_with_no_initializer_is_refused_at_load(boot_dir) -> None:
    """With both identity fields `environment` no initializer runs, so nothing would ever mint it."""
    _write(boot_dir, "p", {"version": 1, "auth": _MINT_AUTH, "secrets": [_mint_secret()]})
    with pytest.raises(BootProfileError, match="no initializer runs"):
        load_profile("p")


@pytest.mark.spec("req-boot-required-secrets-8")
def test_a_saml_provider_consumes_no_secret(boot_dir, caplog):
    """A saml provider has no client credential (the schema forbids ``secret`` on it), so a record that
    declares one must not be warned, and next release refused, for a secrets entry it cannot have."""
    saml = {
        "id": "teleport",
        "type": "saml",
        "display_name": "Teleport",
        "description": "test",
        "auto_provision": False,
        "idp_entity_id": "https://idp.example.test/enterprise/saml-idp/metadata",
        "idp_metadata_url": "https://idp.example.test/enterprise/saml-idp/metadata",
        "sp_entity_id": "https://tap.example.test/auth/saml/teleport/metadata/",
        "want_message_signed": False,
        "subject_attribute": "urn:oid:0.9.2342.19200300.100.1.1",
        "email_attribute": "email",
        "email_match": None,
    }
    _write(boot_dir, "p", {"version": 1, "auth": {"description": "test", "providers": [saml]}})
    load_profile("p")
    assert "[b5e3]" not in caplog.text
