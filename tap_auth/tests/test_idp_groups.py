"""IdP group gate and group-to-role mapping on the openid_connect provider (req-tap-auth-idp-groups)."""

from __future__ import annotations

from typing import Any
from unittest import mock

import pytest
import requests
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.models import SocialAccount, SocialLogin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import RequestFactory

from tap_auth.adapter import TapSocialAccountAdapter
from tap_auth.boot import (
    AuthBootError,
    _declares_admin_path,
    _sweep_stale_idp_grants,
    _validate_group_roles,
    validate_auth_section,
)
from tap_auth.models import IdpGroupGrant
from tap_auth.providers import ProviderConfig, SelfTestStatus, get_provider
from tap_auth.providers.base import ProviderError
from tap_auth.providers.openid_connect import OpenIdConnectProvider

PROVIDER_ID = "acme-okta"


def _provider(**over: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "id": PROVIDER_ID,
        "type": "openid_connect",
        "display_name": "Acme (Okta)",
        "description": "test Okta provider",
        "server_url": "https://acme.okta.com",
        "scopes": ["openid", "email", "profile", "groups"],
        "domain_source": "email",
        "allowed_domains": ["acme.com"],
        "groups_claim": "groups",
        "group_roles": {"tap-admins": ["tap_admin"], "tap-viewers": ["tap_viewer"]},
    }
    raw.update(over)
    return raw


def _claims(groups: list[str] | None = None, **over: Any) -> dict[str, Any]:
    c: dict[str, Any] = {"sub": "okta-sub-1", "email": "pat@acme.com", "email_verified": True}
    if groups is not None:
        c["groups"] = groups
    c.update(over)
    return c


def _sociallogin(claims: dict[str, Any], user: Any = None, provider_id: str = PROVIDER_ID) -> SocialLogin:
    account = SocialAccount(provider=provider_id, uid=claims["sub"], extra_data=claims)
    sl = SocialLogin(account=account)
    sl.user = user if user is not None else get_user_model()(username="pending", email=claims.get("email", ""))
    sl.state = {}
    sl.account.pk = 1 if user is not None else None  # is_existing derives from account.pk
    return sl


def _request() -> Any:
    return RequestFactory().get(f"/auth/oidc/{PROVIDER_ID}/login/callback/")


def _decide(raw: dict[str, Any], claims: dict[str, Any]) -> Any:
    cfg = ProviderConfig.from_dict(raw)
    return get_provider(cfg.type).evaluate_access(cfg, claims)


def _roles(user: Any) -> set[str]:
    return set(user.groups.values_list("name", flat=True))


@pytest.fixture
def role_groups(db: Any) -> None:
    for name in ("tap_admin", "tap_viewer", "tap_bootloader"):
        Group.objects.get_or_create(name=name)


# --------------------------------------------------------------------------- #
# The gate: required_groups, read from the declared claim
# --------------------------------------------------------------------------- #


class TestGroupGate:
    @pytest.mark.spec("req-tap-auth-idp-groups-1")
    def test_member_of_a_required_group_is_admitted(self) -> None:
        d = _decide(_provider(required_groups=["tap-users"]), _claims(groups=["tap-users", "other"]))
        assert d.allowed is True and d.matched_rule == "required_groups"

    @pytest.mark.spec("req-tap-auth-idp-groups-1")
    def test_non_member_is_denied(self) -> None:
        d = _decide(_provider(required_groups=["tap-users"]), _claims(groups=["other"]))
        assert d.allowed is False and d.reason == "group_not_allowed"

    @pytest.mark.spec("req-tap-auth-idp-groups-2")
    def test_absent_claim_is_denied(self) -> None:
        d = _decide(_provider(required_groups=["tap-users"]), _claims())
        assert d.allowed is False and d.reason == "group_not_allowed"

    @pytest.mark.spec("req-tap-auth-idp-groups-2")
    def test_custom_claim_name_is_honoured(self) -> None:
        raw = _provider(groups_claim="https://acme.example/roles", required_groups=["tap-users"])
        admitted = _decide(raw, _claims(**{"https://acme.example/roles": ["tap-users"]}))
        assert admitted.allowed is True
        # A `groups` claim is not read when the provider names a different claim.
        ignored = _decide(raw, _claims(groups=["tap-users"]))
        assert ignored.allowed is False and ignored.reason == "group_not_allowed"

    def test_gate_runs_after_the_domain_check(self) -> None:
        d = _decide(_provider(required_groups=["tap-users"]), _claims(groups=["tap-users"], email="x@evil.com"))
        assert d.allowed is False and d.reason == "domain_not_allowed"

    @pytest.mark.spec("req-tap-auth-idp-groups-1")
    def test_a_gate_of_only_blank_names_is_refused_and_denies(self) -> None:
        raw = _provider(required_groups=["  "])
        with pytest.raises(AuthBootError):
            validate_auth_section(_section(raw))
        # Past the schema: a declared gate that names no real group denies, never disappears.
        d = _decide(raw, _claims(groups=["tap-users"]))
        assert d.allowed is False and d.reason == "group_not_allowed"

    @pytest.mark.django_db
    @pytest.mark.spec("req-tap-auth-idp-groups-1")
    def test_adapter_denies_a_non_member_with_a_specific_reason(self, settings: Any) -> None:
        settings.TAP_AUTH_PROVIDERS = [_provider(required_groups=["tap-users"])]
        with pytest.raises(ImmediateHttpResponse) as exc:
            TapSocialAccountAdapter().pre_social_login(_request(), _sociallogin(_claims(groups=["other"])))
        assert exc.value.response.status_code == 403
        assert b"group_not_allowed" in exc.value.response.content


# --------------------------------------------------------------------------- #
# Reconciliation: group_roles on every login, removal bounded by provenance
# --------------------------------------------------------------------------- #


@pytest.mark.django_db
class TestGroupRoles:
    @pytest.mark.spec("req-tap-auth-idp-groups-3")
    def test_mapped_role_is_added_and_recorded(self, settings: Any, role_groups: None) -> None:
        settings.TAP_AUTH_PROVIDERS = [_provider()]
        user = get_user_model().objects.create_user(username="pat", email="pat@acme.com")
        TapSocialAccountAdapter()._reconcile_group_roles(_sociallogin(_claims(groups=["tap-admins"])), user)
        assert _roles(user) == {"tap_admin"}
        assert IdpGroupGrant.objects.filter(user=user, group__name="tap_admin", provider_id=PROVIDER_ID).exists()

    @pytest.mark.spec("req-tap-auth-idp-groups-4")
    def test_role_is_removed_at_the_next_login_after_the_group_is_dropped(
        self, settings: Any, role_groups: None
    ) -> None:
        settings.TAP_AUTH_PROVIDERS = [_provider()]
        user = get_user_model().objects.create_user(username="pat", email="pat@acme.com")
        adapter = TapSocialAccountAdapter()
        adapter.pre_social_login(_request(), _sociallogin(_claims(groups=["tap-admins", "tap-viewers"]), user))
        assert _roles(user) == {"tap_admin", "tap_viewer"}
        # Next login: Okta no longer lists tap-admins.
        adapter.pre_social_login(_request(), _sociallogin(_claims(groups=["tap-viewers"]), user))
        assert _roles(user) == {"tap_viewer"}
        assert not IdpGroupGrant.objects.filter(user=user, group__name="tap_admin").exists()

    @pytest.mark.spec("req-tap-auth-idp-groups-4")
    def test_initial_admin_role_survives_leaving_the_group(self, settings: Any, role_groups: None) -> None:
        settings.TAP_AUTH_PROVIDERS = [_provider()]
        settings.TAP_AUTH_INITIAL_GRANTS = {"pat@acme.com": ["tap_admin"]}
        user = get_user_model().objects.create_user(username="pat", email="pat@acme.com")
        adapter = TapSocialAccountAdapter()
        adapter._apply_initial_grants(user)  # the save_user order: initial grants, then the mapping
        adapter._reconcile_group_roles(_sociallogin(_claims(groups=["tap-admins"])), user)
        assert not IdpGroupGrant.objects.filter(user=user).exists(), "held from elsewhere: not recorded"
        adapter.pre_social_login(_request(), _sociallogin(_claims(groups=[]), user))
        assert "tap_admin" in _roles(user)

    @pytest.mark.spec("req-tap-auth-idp-groups-4")
    def test_an_administrator_grant_is_never_revoked_by_the_mapping(self, settings: Any, role_groups: None) -> None:
        settings.TAP_AUTH_PROVIDERS = [_provider()]
        user = get_user_model().objects.create_user(username="pat", email="pat@acme.com")
        user.groups.add(Group.objects.get(name="tap_viewer"))  # granted by hand
        TapSocialAccountAdapter().pre_social_login(_request(), _sociallogin(_claims(groups=["other"]), user))
        assert _roles(user) == {"tap_viewer"}

    @pytest.mark.spec("req-tap-auth-idp-groups-4")
    def test_removing_group_roles_revokes_what_it_granted(self, settings: Any, role_groups: None) -> None:
        settings.TAP_AUTH_PROVIDERS = [_provider()]
        user = get_user_model().objects.create_user(username="pat", email="pat@acme.com")
        adapter = TapSocialAccountAdapter()
        adapter.pre_social_login(_request(), _sociallogin(_claims(groups=["tap-admins"]), user))
        assert _roles(user) == {"tap_admin"}
        raw = _provider()
        raw.pop("group_roles")
        settings.TAP_AUTH_PROVIDERS = [raw]
        adapter.pre_social_login(_request(), _sociallogin(_claims(groups=["tap-admins"]), user))
        assert _roles(user) == set() and not IdpGroupGrant.objects.exists()

    @pytest.mark.spec("req-tap-auth-idp-groups-4")
    def test_an_initial_admin_added_after_the_mapping_keeps_the_role(self, settings: Any, role_groups: None) -> None:
        settings.TAP_AUTH_PROVIDERS = [_provider()]
        user = get_user_model().objects.create_user(username="pat", email="pat@acme.com")
        adapter = TapSocialAccountAdapter()
        adapter.pre_social_login(_request(), _sociallogin(_claims(groups=["tap-admins"]), user))
        assert IdpGroupGrant.objects.filter(user=user).exists()
        settings.TAP_AUTH_INITIAL_GRANTS = {"pat@acme.com": ["tap_admin"]}  # declared later
        adapter.pre_social_login(_request(), _sociallogin(_claims(groups=[]), user))
        assert _roles(user) == {"tap_admin"}
        assert not IdpGroupGrant.objects.filter(user=user).exists(), "the declaration holds it now"

    @pytest.mark.spec("req-tap-auth-idp-groups-7")
    def test_a_returning_user_refused_by_the_gate_loses_mapped_roles(self, settings: Any, role_groups: None) -> None:
        settings.TAP_AUTH_PROVIDERS = [_provider(required_groups=["tap-users"])]
        user = get_user_model().objects.create_user(username="pat", email="pat@acme.com")
        user.groups.add(Group.objects.get(name="tap_viewer"))  # granted by hand: untouched
        adapter = TapSocialAccountAdapter()
        adapter.pre_social_login(_request(), _sociallogin(_claims(groups=["tap-users", "tap-admins"]), user))
        assert _roles(user) == {"tap_admin", "tap_viewer"}
        # Okta drops the user from tap-users (and so the gate) but the token still says tap-admins.
        with pytest.raises(ImmediateHttpResponse) as exc:
            adapter.pre_social_login(_request(), _sociallogin(_claims(groups=["tap-admins"]), user))
        assert exc.value.response.status_code == 403
        assert _roles(user) == {"tap_viewer"} and not IdpGroupGrant.objects.exists()

    @pytest.mark.spec("req-tap-auth-idp-groups-7")
    def test_a_provider_removed_from_the_record_takes_its_grants(self, settings: Any, role_groups: None) -> None:
        settings.TAP_AUTH_PROVIDERS = [_provider()]
        user = get_user_model().objects.create_user(username="pat", email="pat@acme.com")
        adapter = TapSocialAccountAdapter()
        adapter.pre_social_login(_request(), _sociallogin(_claims(groups=["tap-admins"]), user))
        settings.TAP_AUTH_PROVIDERS = []
        with pytest.raises(ImmediateHttpResponse):
            adapter.pre_social_login(_request(), _sociallogin(_claims(groups=["tap-admins"]), user))
        assert _roles(user) == set()

    @pytest.mark.spec("req-tap-auth-idp-groups-8")
    def test_a_role_restored_by_hand_survives_the_mapping(self, settings: Any, role_groups: None) -> None:
        settings.TAP_AUTH_PROVIDERS = [_provider()]
        user = get_user_model().objects.create_user(username="pat", email="pat@acme.com")
        adapter = TapSocialAccountAdapter()
        adapter.pre_social_login(_request(), _sociallogin(_claims(groups=["tap-admins"]), user))
        admin = Group.objects.get(name="tap_admin")
        user.groups.remove(admin)  # an administrator removes it ...
        assert not IdpGroupGrant.objects.exists(), "provenance goes with the membership"
        user.groups.add(admin)  # ... and later restores it by hand
        adapter.pre_social_login(_request(), _sociallogin(_claims(groups=[]), user))
        assert _roles(user) == {"tap_admin"}

    @pytest.mark.spec("req-tap-auth-idp-groups-8")
    def test_a_membership_two_providers_map_stays_until_neither_does(self, settings: Any, role_groups: None) -> None:
        other = "acme-okta-2"
        settings.TAP_AUTH_PROVIDERS = [_provider(), _provider(id=other)]
        user = get_user_model().objects.create_user(username="pat", email="pat@acme.com")
        adapter = TapSocialAccountAdapter()
        adapter.pre_social_login(_request(), _sociallogin(_claims(groups=["tap-admins"]), user))
        adapter.pre_social_login(_request(), _sociallogin(_claims(groups=["tap-admins"]), user, provider_id=other))
        assert IdpGroupGrant.objects.filter(user=user, group__name="tap_admin").count() == 2
        adapter.pre_social_login(_request(), _sociallogin(_claims(groups=[]), user))
        assert _roles(user) == {"tap_admin"}, "the other provider still maps it"
        adapter.pre_social_login(_request(), _sociallogin(_claims(groups=[]), user, provider_id=other))
        assert _roles(user) == set()

    @pytest.mark.spec("req-tap-auth-idp-groups-7")
    def test_boot_sweeps_the_grants_of_a_removed_provider(self, settings: Any, role_groups: None) -> None:
        other = "acme-okta-2"
        settings.TAP_AUTH_PROVIDERS = [_provider(), _provider(id=other)]
        user = get_user_model().objects.create_user(username="pat", email="pat@acme.com")
        adapter = TapSocialAccountAdapter()
        adapter.pre_social_login(_request(), _sociallogin(_claims(groups=["tap-admins"]), user))
        adapter.pre_social_login(_request(), _sociallogin(_claims(groups=["tap-admins"]), user, provider_id=other))
        # The record drops the second provider; no callback for it can ever arrive again.
        _sweep_stale_idp_grants(_section(_provider()), echo=lambda _m: None)
        assert set(IdpGroupGrant.objects.values_list("provider_id", flat=True)) == {PROVIDER_ID}
        # The surviving provider stops indicating the role: nothing else pins it now.
        adapter.pre_social_login(_request(), _sociallogin(_claims(groups=[]), user))
        assert _roles(user) == set()

    @pytest.mark.spec("req-tap-auth-idp-groups-7")
    def test_boot_sweep_keeps_a_declared_role_and_drops_an_unmapped_one(self, settings: Any, role_groups: None) -> None:
        settings.TAP_AUTH_PROVIDERS = [_provider()]
        user = get_user_model().objects.create_user(username="pat", email="pat@acme.com")
        TapSocialAccountAdapter().pre_social_login(
            _request(), _sociallogin(_claims(groups=["tap-admins", "tap-viewers"]), user)
        )
        section = _section(_provider(group_roles={"tap-others": ["tap_viewer"]}))  # tap_admin left the mapping
        section["initial_admins"] = ["pat@acme.com"]  # ... but configuration declares it
        _sweep_stale_idp_grants(section, echo=lambda _m: None)
        assert _roles(user) == {"tap_admin", "tap_viewer"}
        assert list(IdpGroupGrant.objects.values_list("group__name", flat=True)) == ["tap_viewer"]

    def test_a_provider_without_group_roles_reconciles_nothing(self, settings: Any, role_groups: None) -> None:
        raw = _provider()
        raw.pop("group_roles")
        settings.TAP_AUTH_PROVIDERS = [raw]
        user = get_user_model().objects.create_user(username="pat", email="pat@acme.com")
        user.groups.add(Group.objects.get(name="tap_admin"))
        TapSocialAccountAdapter()._reconcile_group_roles(_sociallogin(_claims(groups=["tap-admins"])), user)
        assert _roles(user) == {"tap_admin"} and not IdpGroupGrant.objects.exists()

    @pytest.mark.spec("req-tap-auth-idp-groups-5")
    def test_a_leaked_non_human_role_is_refused_at_the_grant(self, settings: Any, role_groups: None) -> None:
        # Past the schema and boot guards: the adapter still refuses a program role.
        settings.TAP_AUTH_PROVIDERS = [_provider(group_roles={"ops": ["tap_bootloader", "tap_viewer"]})]
        user = get_user_model().objects.create_user(username="pat", email="pat@acme.com")
        TapSocialAccountAdapter()._reconcile_group_roles(_sociallogin(_claims(groups=["ops"])), user)
        assert _roles(user) == {"tap_viewer"}


# --------------------------------------------------------------------------- #
# Declaration: schema, boot validation, self-test
# --------------------------------------------------------------------------- #


def _section(*providers: dict[str, Any]) -> dict[str, Any]:
    return {"description": "test auth", "providers": list(providers)}


class TestDeclaration:
    @pytest.mark.spec("req-tap-auth-idp-groups-2")
    @pytest.mark.parametrize("setting", ["required_groups", "group_roles"])
    def test_groups_claim_is_required_with_either_group_setting(self, setting: str) -> None:
        raw = _provider(required_groups=["tap-users"])
        raw.pop("groups_claim")
        if setting == "required_groups":
            raw.pop("group_roles")
        else:
            raw.pop("required_groups")
        with pytest.raises(AuthBootError):
            validate_auth_section(_section(raw))
        with pytest.raises(AuthBootError, match="groups_claim"):
            _validate_group_roles(_section(raw))
        results = get_provider("openid_connect").validate_config(ProviderConfig.from_dict(raw))
        assert {r.check: r for r in results}["groups_claim"].status is SelfTestStatus.FAIL

    def test_a_full_okta_entry_validates(self) -> None:
        validate_auth_section(_section(_provider(required_groups=["tap-users", "tap-admins"])))

    @pytest.mark.spec("req-tap-auth-idp-groups-5")
    def test_non_human_role_is_refused_by_schema_and_boot(self) -> None:
        raw = _provider(group_roles={"ops": ["tap_bootloader"]})
        with pytest.raises(AuthBootError):
            validate_auth_section(_section(raw))
        with pytest.raises(AuthBootError, match="non-human"):
            _validate_group_roles(_section(raw))

    def test_github_refuses_the_group_settings(self) -> None:
        gh = {
            "id": "gh",
            "type": "github_oauth",
            "display_name": "GitHub",
            "description": "test",
            "allowed_user_ids": [1],
            "groups_claim": "groups",
        }
        with pytest.raises(AuthBootError):
            validate_auth_section(_section(gh))

    @pytest.mark.spec("req-tap-auth-idp-groups-6")
    def test_a_mapping_to_tap_admin_is_a_declared_admin_path(self) -> None:
        assert _declares_admin_path(_section(_provider())) is True
        assert _declares_admin_path(_section(_provider(group_roles={"tap-viewers": ["tap_viewer"]}))) is False

    @pytest.mark.spec("req-tap-auth-idp-groups-6")
    def test_a_non_provisioning_mapping_is_not_a_first_admin_path(self) -> None:
        assert _declares_admin_path(_section(_provider(auto_provision=False))) is False

    @pytest.mark.spec("req-tap-auth-google-oidc-10")
    def test_the_issuer_must_be_https(self) -> None:
        raw = _provider(server_url="http://acme.okta.com")
        with pytest.raises(AuthBootError):
            validate_auth_section(_section(raw))
        results = get_provider("openid_connect").validate_config(ProviderConfig.from_dict(raw))
        assert {r.check: r for r in results}["server_url"].status is SelfTestStatus.FAIL

    @pytest.mark.spec("req-tap-auth-google-oidc-10")
    def test_discovery_reporting_another_issuer_fails(self) -> None:
        cfg = ProviderConfig.from_dict(_provider())
        doc = {
            "issuer": "https://evil.okta.com",
            "authorization_endpoint": "x",
            "token_endpoint": "x",
            "jwks_uri": "x",
        }
        resp = mock.Mock(status_code=200, json=mock.Mock(return_value=doc))
        with mock.patch.object(requests, "get", return_value=resp):
            result = OpenIdConnectProvider()._discovery_check(cfg, live=True)
        assert result.status is SelfTestStatus.FAIL
        assert result.message.endswith(
            "reports issuer 'https://evil.okta.com', not the declared 'https://acme.okta.com'"
        )
        doc["issuer"] = "https://acme.okta.com/"  # a trailing slash is a different issuer identifier
        with mock.patch.object(requests, "get", return_value=resp):
            assert OpenIdConnectProvider()._discovery_check(cfg, live=True).status is SelfTestStatus.FAIL
        doc["issuer"] = "https://acme.okta.com"
        with mock.patch.object(requests, "get", return_value=resp):
            assert OpenIdConnectProvider()._discovery_check(cfg, live=True).status is SelfTestStatus.PASS

    @pytest.mark.spec("req-tap-auth-google-oidc-10")
    def test_an_authorization_server_issuer_with_a_path_validates(self) -> None:
        validate_auth_section(_section(_provider(server_url="https://acme.okta.com/oauth2/default")))


# --------------------------------------------------------------------------- #
# Scopes declared (req-tap-auth-google-oidc-13): Okta releases its reserved groups
# claim only when `groups` is requested, so the request is declared, never defaulted.
# --------------------------------------------------------------------------- #

_SECRETS = {"client_id": "0oa-test", "client_secret": "x"}


def _without(key: str) -> dict[str, Any]:
    raw = _provider()
    del raw[key]
    return raw


class TestScopesDeclared:
    @pytest.mark.spec("req-tap-auth-google-oidc-13")
    def test_the_allauth_app_requests_exactly_the_declared_scopes(self) -> None:
        cfg = ProviderConfig.from_dict(_provider())
        entry = OpenIdConnectProvider().build_allauth_settings(cfg, _SECRETS)
        assert entry["settings"]["scope"] == ["openid", "email", "profile", "groups"]

    @pytest.mark.spec("req-tap-auth-google-oidc-13")
    @pytest.mark.parametrize(
        "raw",
        [
            pytest.param(_without("scopes"), id="absent"),
            pytest.param(_provider(scopes=[]), id="empty"),
            pytest.param(_provider(scopes=["email", "profile"]), id="no-openid"),
            pytest.param(_provider(scopes=["openid", "openid"]), id="duplicate"),
            pytest.param(_provider(scopes=["openid", "email profile"]), id="space"),
            pytest.param(_provider(scopes=["openid", "email\tprofile"]), id="tab"),
            pytest.param(_provider(scopes=["openid", "email\n"]), id="trailing-newline"),
        ],
    )
    def test_a_missing_or_malformed_scope_list_is_refused_everywhere(self, raw: dict[str, Any]) -> None:
        with pytest.raises(AuthBootError):
            validate_auth_section(_section(raw))
        cfg = ProviderConfig.from_dict(raw)
        with pytest.raises(ProviderError, match="scopes"):
            OpenIdConnectProvider().build_allauth_settings(cfg, _SECRETS)
        failed = [
            r.check
            for r in OpenIdConnectProvider().self_test(cfg, _SECRETS, live=False)
            if r.status is SelfTestStatus.FAIL
        ]
        assert "scopes" in failed

    @pytest.mark.spec("req-tap-auth-google-oidc-13")
    def test_github_oauth_refuses_the_field(self) -> None:
        """`["openid"]` passes the shared `scopes` rule, so only github_oauth's own refusal stops it."""
        raw = {
            "id": "gh",
            "type": "github_oauth",
            "display_name": "GitHub",
            "description": "test",
            "owner_only": True,
            "scopes": ["openid"],
        }
        with pytest.raises(AuthBootError):
            validate_auth_section(_section(raw))

    @pytest.mark.spec("req-tap-auth-google-oidc-13")
    def test_a_custom_claim_name_needs_no_groups_scope(self) -> None:
        """The sandbox's Okta app emits `tap-groups` (Okta reserves `groups` for its own claim)."""
        validate_auth_section(_section(_provider(groups_claim="tap-groups", scopes=["openid", "email", "profile"])))
