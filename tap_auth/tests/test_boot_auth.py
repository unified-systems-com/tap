"""Auth boot section tests (increment 4 — req-tap-auth-boot).

Covers the settings-time readers, fragment validation, provider self-test
gating, the deploy-posture gate, and the last-admin invariant. Also asserts the
shipped operator_sso profile's auth section is valid against the fragment.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group

from tap.secret_naming import SECRET_SUFFIX
from tap_auth.boot import (
    AuthBootError,
    apply_auth_boot_section,
    initial_admins_for_settings,
    providers_for_settings,
    read_auth_section,
    validate_auth_section,
)
from tap_auth.models import UserKind

_NOOP = lambda _msg: None  # noqa: E731


def _section(**over) -> dict:
    s = {
        "description": "test auth section",
        "providers": [],
        "initial_admins": [],
    }
    s.update(over)
    return s


def _provider(**over) -> dict:
    p = {
        "id": "example-google",
        "type": "openid_connect",
        "display_name": "example.com",
        "description": "test provider",
        "allowed_domains": ["example.com"],
        "server_url": "https://accounts.google.com",
        "scopes": ["openid", "email", "profile"],
        "domain_source": "hd",
    }
    p.update(over)
    return p


def _write_secret(root: Path, key: str = "example-google") -> None:
    (root / f"{key}{SECRET_SUFFIX}").write_text(
        json.dumps(
            {
                "scope": "auth",
                "key": key,
                "kind": "oidc_client",
                "description": "t",
                "data": {"client_id": "cid.apps.googleusercontent.com", "client_secret": "GOCSPX-x"},
            }
        )
    )


# --------------------------------------------------------------------------- #
# settings-time readers (against the shipped operator_sso profile)
# --------------------------------------------------------------------------- #


class TestSettingsReaders:
    def test_read_operator_sso_profile(self):
        section = read_auth_section("operator_sso")
        assert section["providers"][0]["id"] == "example-google"
        assert "operator@example.com" in section["initial_admins"]

    def test_providers_for_settings(self):
        assert providers_for_settings("operator_sso")[0]["type"] == "openid_connect"

    def test_initial_admins_for_settings(self):
        assert initial_admins_for_settings("operator_sso") == ["operator@example.com"]

    def test_missing_profile_is_empty(self):
        assert read_auth_section("does-not-exist") == {}
        assert providers_for_settings("") == []


# --------------------------------------------------------------------------- #
# fragment validation
# --------------------------------------------------------------------------- #


class TestValidation:
    def test_valid_section_passes(self):
        validate_auth_section(_section(providers=[_provider()]))

    def test_missing_description_fails(self):
        with pytest.raises(AuthBootError):
            validate_auth_section({"providers": []})

    def test_unknown_provider_type_fails(self):
        with pytest.raises(AuthBootError):
            validate_auth_section(_section(providers=[_provider(type="saml")]))

    def test_provider_missing_required_fails(self):
        bad = {"id": "p", "type": "openid_connect"}  # no display_name/description
        with pytest.raises(AuthBootError):
            validate_auth_section(_section(providers=[bad]))

    @pytest.mark.spec("req-tap-auth-google-oidc-10")
    def test_openid_connect_without_server_url_fails_schema(self):
        p = _provider()
        p.pop("server_url")
        with pytest.raises(AuthBootError):
            validate_auth_section(_section(providers=[p]))

    @pytest.mark.spec("req-tap-auth-google-oidc-11")
    def test_openid_connect_without_domain_source_fails_schema(self):
        p = _provider()
        p.pop("domain_source")
        with pytest.raises(AuthBootError):
            validate_auth_section(_section(providers=[p]))

    @pytest.mark.spec("req-tap-auth-google-oidc-11")
    def test_unknown_domain_source_fails_schema(self):
        with pytest.raises(AuthBootError):
            validate_auth_section(_section(providers=[_provider(domain_source="claim")]))

    def test_old_type_name_is_refused(self):
        # No alias: the renamed type is the only OIDC type (tap#1513).
        with pytest.raises(AuthBootError):
            validate_auth_section(_section(providers=[_provider(type="google_oidc")]))

    def test_shipped_operator_sso_profile_is_valid(self):
        section = read_auth_section("operator_sso")
        validate_auth_section(section)  # must not raise


# --------------------------------------------------------------------------- #
# apply: provider self-tests + last-admin invariant + deploy gate
# --------------------------------------------------------------------------- #


@pytest.mark.django_db
class TestApply:
    def _make_admin(self, *, active: bool = True, human: bool = True) -> Any:
        group, _ = Group.objects.get_or_create(name="tap_admin")
        u = get_user_model().objects.create_user(
            username="admin-x",
            is_active=active,
            user_kind=UserKind.HUMAN if human else UserKind.PROGRAM,
        )
        u.groups.add(group)
        return u

    def test_apply_with_provider_passes_offline(self, tmp_path, settings):
        settings.TAP_SECRETS_ROOT = str(tmp_path)
        settings.TAP_BASE_URL = "https://x"
        _write_secret(tmp_path)
        self._make_admin()
        # deploy=False → offline self-tests only; valid provider + secret + admin
        apply_auth_boot_section(_section(providers=[_provider()]), deploy=False, echo=_NOOP)

    def test_apply_critical_provider_bad_secret_aborts(self, tmp_path, settings):
        settings.TAP_SECRETS_ROOT = str(tmp_path)  # no secret written
        settings.TAP_BASE_URL = "https://x"
        self._make_admin()
        with pytest.raises(AuthBootError):
            apply_auth_boot_section(_section(providers=[_provider(critical_for_boot=True)]), deploy=False, echo=_NOOP)

    @pytest.mark.spec("req-tap-auth-providers-6")
    @pytest.mark.parametrize("critical", [False, True])
    def test_malformed_static_config_fails_boot_whatever_the_criticality(
        self, tmp_path, settings, monkeypatch, critical
    ):
        """Owner ruling Q237a: critical_for_boot covers live availability only (AI review, PR# 2017 - tap)."""
        from tap_auth.providers.base import SelfTestPhase, SelfTestResult, SelfTestStatus
        from tap_auth.providers.openid_connect import OpenIdConnectProvider

        settings.TAP_SECRETS_ROOT = str(tmp_path)
        settings.TAP_BASE_URL = "https://x"
        _write_secret(tmp_path)
        self._make_admin()
        section = _section(providers=[_provider(critical_for_boot=critical)])
        apply_auth_boot_section(section, deploy=False, echo=_NOOP)  # control: the same config boots
        malformed = SelfTestResult("server_url", SelfTestStatus.FAIL, SelfTestPhase.OFFLINE, "malformed")
        monkeypatch.setattr(OpenIdConnectProvider, "validate_config", lambda self, config: [malformed])
        with pytest.raises(AuthBootError, match=r"config is malformed: \['server_url'\]"):
            apply_auth_boot_section(section, deploy=False, echo=_NOOP)

    def test_last_admin_ok_with_active_human_admin(self):
        self._make_admin()
        apply_auth_boot_section(_section(), deploy=False, echo=_NOOP)

    def test_last_admin_ok_with_declared_initial_admin(self):
        # no admin exists, but initial_admins declares a path → OK
        apply_auth_boot_section(_section(initial_admins=["operator@example.com"]), deploy=False, echo=_NOOP)

    def test_last_admin_fails_with_no_admin_no_path(self):
        with pytest.raises(AuthBootError, match="active human tap_admin"):
            apply_auth_boot_section(_section(), deploy=False, echo=_NOOP)

    def test_last_admin_lockout_breakglass_allows(self):
        apply_auth_boot_section(_section(allow_admin_lockout=True), deploy=False, echo=_NOOP)

    def test_program_admin_does_not_satisfy_invariant(self):
        # an inactive or program admin must NOT count as a human admin
        self._make_admin(human=False)
        with pytest.raises(AuthBootError):
            apply_auth_boot_section(_section(), deploy=False, echo=_NOOP)


def test_an_enabled_agent_server_with_no_usable_key_fails_boot(settings, tmp_path):
    """PR #1796 review (Codex): the signing key is checked at boot, not at the first token request."""
    import pytest

    from tap_auth.boot import AuthBootError, check_agent_oauth

    settings.TAP_SECRETS_ROOT = str(tmp_path)
    block = {
        "agent_oauth": {
            "enabled": True,
            "access_token_lifetime_seconds": 3600,
            "refresh_token_lifetime_seconds": 2592000,
            "signing_key_ref": "agent-oauth-dev",
        }
    }
    with pytest.raises(AuthBootError, match="mint_dev_oidc_signing_key"):
        check_agent_oauth(block, echo=lambda _line: None)
    check_agent_oauth({"agent_oauth": {"enabled": False}}, echo=lambda _line: None)
    check_agent_oauth({}, echo=lambda _line: None)
