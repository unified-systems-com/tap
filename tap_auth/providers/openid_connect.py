"""OpenID Connect provider (req-tap-auth-google-oidc — the RID keeps its historical name).

The OIDC provider type, for any standards-compliant IdP: Google Workspace, Okta,
Entra ID, Keycloak, Cognito. It IS allauth's stock ``openid_connect`` app (each TAP
provider is one OIDC app addressed by its stable ``provider_id``); TAP adds no OIDC
protocol code, only policy. Formerly ``google_oidc``, which was this same app with two
silent Google defaults (issuer and ``hd`` domain matching); both are now declared
(tap#1513). The security-critical login decisions — verified email,
``hd``-claim domain enforcement, ``allowed_emails`` pin, linking-disabled — live
in the TAP social adapter (req-tap-auth-external-identity), NOT here: this module
owns *configuration*, *secret resolution*, *self-tests*, and *allauth settings*.

Config fields (under the provider entry's type-specific ``config``):
    server_url            str        REQUIRED — the OIDC issuer (e.g.
                                     ``https://accounts.google.com``,
                                     ``https://<org>.okta.com``). No default: the
                                     issuer is the tenant boundary, so it is declared.
    scopes                list[str]  REQUIRED — the scopes the authorization request
                                     asks for, including ``openid`` (Google:
                                     ``openid email profile``; Okta with its reserved
                                     groups claim: add ``groups``). No default: what
                                     the IdP is asked to release is declared.
    allowed_domains       list[str]  REQUIRED — domains permitted to log in. No
                                     "any account" escape hatch.
    domain_source         str        REQUIRED — which assertion the domain is read
                                     from: ``hd`` (the returned Google Workspace
                                     hosted-domain claim; a login without one is
                                     denied) or ``email`` (the domain of the
                                     provider-asserted VERIFIED email; Okta, Entra,
                                     Keycloak, Cognito, which send no ``hd``).
    allowed_emails        list[str]  OPTIONAL — narrow to specific verified emails
                                     within allowed_domains (e.g. a single operator).
    groups_claim          str        REQUIRED with either group setting — the NAME of
                                     the token claim carrying IdP group membership
                                     (Okta: ``groups``). Never assumed.
    required_groups       list[str]  OPTIONAL — admit only members of at least one.
    group_roles           dict       OPTIONAL — IdP group -> TAP roles, reconciled on
                                     every login by the adapter (req-tap-auth-idp-groups).

PKCE is always on (allauth's ``oauth_pkce_enabled`` app setting).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

import requests
from django.conf import settings

from tap_auth.errors import AccountNotAllowlisted, DomainNotAllowed, EmailNotVerified, GroupNotAllowed
from tap_auth.providers.base import (
    AccessDecision,
    ProfileSnapshot,
    ProviderConfig,
    ProviderError,
    SelfTestPhase,
    SelfTestResult,
    SelfTestStatus,
)
from tap_auth.providers.secrets import resolve_oauth_client_secret, secret_exists

# One OAuth scope token (RFC 6749 section 3.3: %x21 / %x23-5B / %x5D-7E), the same rule as the
# schema's `scopes` items, so the offline check and boot validation agree.
_SCOPE_TOKEN = re.compile(r"[\x21\x23-\x5B\x5D-\x7E]+")

PROVIDER_TYPE = "openid_connect"
#: Where the domain checked against ``allowed_domains`` is read from (declared, never inferred).
DOMAIN_SOURCES = ("hd", "email")
DISCOVERY_PATH = "/.well-known/openid-configuration"
DOCS_URL = "spec-tap-auth-v0 § req-tap-auth-google-oidc"

_REQUIRED_DISCOVERY_KEYS = ("issuer", "authorization_endpoint", "token_endpoint", "jwks_uri")


def _result(check: str, status: SelfTestStatus, phase: SelfTestPhase, message: str) -> SelfTestResult:
    return SelfTestResult(check=check, status=status, phase=phase, message=message, docs_url=DOCS_URL)


def _truthy(value: Any) -> bool:
    """OIDC claims may carry ``email_verified`` as a JSON bool or a string
    ('true'/'false'); normalize both. Anything else is treated as not-verified."""
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() == "true"


class OpenIdConnectProvider:
    """openid_connect provider implementation (see module docstring).

    TAP-IMPLEMENTS: req-tap-auth-google-oidc@bb71c050d4c6/fc724c234591 (enforcement) — the declared issuer,
        declared domain source and PKCE on allauth's stock openid_connect app.
    """

    type = PROVIDER_TYPE
    allauth_provider = "openid_connect"

    # -- config helpers ----------------------------------------------------

    def _server_url(self, config: ProviderConfig) -> str:
        """The declared issuer. Raises ProviderError when absent — there is no default."""
        url = str(config.config.get("server_url") or "").strip().rstrip("/")
        if not url:
            raise ProviderError(f"provider {config.id}: server_url (the OIDC issuer) is required")
        if not url.startswith("https://"):
            raise ProviderError(f"provider {config.id}: server_url must be an https:// issuer, got {url!r}")
        return url

    def _scopes(self, config: ProviderConfig) -> list[str]:
        """The declared scopes. Raises ProviderError when absent, malformed or
        missing ``openid`` — there is no default scope list (req-tap-auth-google-oidc-13)."""
        raw = config.config.get("scopes")
        if not isinstance(raw, list) or not raw:
            raise ProviderError(f"provider {config.id}: scopes (the scopes to request, with openid) is required")
        scopes = [s for s in raw if isinstance(s, str) and _SCOPE_TOKEN.fullmatch(s)]
        if len(scopes) != len(raw) or len(set(scopes)) != len(scopes):
            raise ProviderError(
                f"provider {config.id}: scopes must be distinct OAuth scope tokens (RFC 6749 3.3), got {raw!r}"
            )
        if "openid" not in scopes:
            raise ProviderError(f"provider {config.id}: scopes must include openid, got {raw!r}")
        return scopes

    def _domain_source(self, config: ProviderConfig) -> str | None:
        value = str(config.config.get("domain_source") or "").strip()
        return value if value in DOMAIN_SOURCES else None

    def _allowed_domains(self, config: ProviderConfig) -> Sequence[str]:
        raw = config.config.get("allowed_domains") or []
        return [str(d).strip().lower() for d in raw if str(d).strip()]

    def groups(self, config: ProviderConfig, claims: Mapping[str, Any]) -> set[str]:
        """The IdP groups the token asserts, read from the DECLARED ``groups_claim``.

        No declared claim name, or no such claim in the token, means no groups. A claim
        that is a single string counts as one group; anything that is not a string or a
        list of strings contributes nothing (fail closed, never guess)."""
        name = str(config.config.get("groups_claim") or "").strip()
        if not name:
            return set()
        value = claims.get(name)
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list):
            return set()
        return {str(g).strip() for g in value if isinstance(g, str) and str(g).strip()}

    def mapped_roles(self, config: ProviderConfig, claims: Mapping[str, Any]) -> set[str] | None:
        """The TAP roles ``group_roles`` maps this token's groups to, or None when the
        provider declares no mapping (nothing to reconcile). Role filtering to the
        human-assignable set happens in the adapter, at the grant."""
        mapping = config.config.get("group_roles")
        if not isinstance(mapping, Mapping) or not mapping:
            return None
        member_of = self.groups(config, claims)
        roles: set[str] = set()
        for group, granted in mapping.items():
            if str(group) in member_of and isinstance(granted, list):
                roles.update(str(r) for r in granted)
        return roles

    def callback_url(self, config: ProviderConfig) -> str | None:
        """Derive the OIDC callback URL from TAP_BASE_URL (req-tap-auth-providers-7).
        Returns None if TAP_BASE_URL is unset (a FAIL is raised at validate time)."""
        base = getattr(settings, "TAP_BASE_URL", "") or ""
        if not base:
            return None
        return f"{base.rstrip('/')}/auth/oidc/{config.id}/login/callback/"

    # -- interface ---------------------------------------------------------

    def validate_config(self, config: ProviderConfig) -> list[SelfTestResult]:
        results: list[SelfTestResult] = []
        off = SelfTestPhase.OFFLINE

        if config.type != self.type:
            results.append(
                _result("type", SelfTestStatus.FAIL, off, f"expected type '{self.type}', got '{config.type}'")
            )
            return results

        domains = self._allowed_domains(config)
        if not domains:
            results.append(
                _result(
                    "allowed_domains",
                    SelfTestStatus.FAIL,
                    off,
                    "openid_connect requires a non-empty allowed_domains — there is no "
                    "'any account' login. List the permitted domain(s) explicitly.",
                )
            )
        else:
            results.append(
                _result("allowed_domains", SelfTestStatus.PASS, off, f"{len(domains)} domain(s): {', '.join(domains)}")
            )

        emails = config.config.get("allowed_emails") or []
        if emails:
            bad = [e for e in emails if "@" not in str(e)]
            if bad:
                results.append(_result("allowed_emails", SelfTestStatus.WARN, off, f"entries without '@': {bad}"))
            else:
                results.append(
                    _result(
                        "allowed_emails",
                        SelfTestStatus.PASS,
                        off,
                        f"pinned to {len(emails)} account(s) within allowed_domains",
                    )
                )

        server_url = str(config.config.get("server_url") or "").strip()
        if not server_url:
            results.append(
                _result(
                    "server_url",
                    SelfTestStatus.FAIL,
                    off,
                    "server_url (the OIDC issuer) is required — there is no default IdP. "
                    "Google is https://accounts.google.com; Okta is https://<org>.okta.com.",
                )
            )
        elif not server_url.startswith("https://"):
            results.append(
                _result(
                    "server_url", SelfTestStatus.FAIL, off, f"server_url must be an https:// issuer, got {server_url!r}"
                )
            )
        else:
            results.append(_result("server_url", SelfTestStatus.PASS, off, f"issuer {server_url}"))

        try:
            scopes = self._scopes(config)
        except ProviderError as exc:
            results.append(_result("scopes", SelfTestStatus.FAIL, off, str(exc)))
        else:
            results.append(_result("scopes", SelfTestStatus.PASS, off, "requests " + " ".join(scopes)))

        source = self._domain_source(config)
        if source is None:
            results.append(
                _result(
                    "domain_source",
                    SelfTestStatus.FAIL,
                    off,
                    f"domain_source must be declared as one of {', '.join(DOMAIN_SOURCES)}: "
                    "'hd' (Google Workspace hosted-domain claim) or 'email' (verified-email domain)",
                )
            )
        else:
            results.append(_result("domain_source", SelfTestStatus.PASS, off, f"domain read from {source}"))

        has_group_settings = bool(config.config.get("required_groups") or config.config.get("group_roles"))
        if has_group_settings and not str(config.config.get("groups_claim") or "").strip():
            results.append(
                _result(
                    "groups_claim",
                    SelfTestStatus.FAIL,
                    off,
                    "required_groups / group_roles need groups_claim: the name of the token claim "
                    "carrying group membership (Okta: 'groups'). It is never assumed.",
                )
            )
        elif has_group_settings:
            results.append(
                _result(
                    "groups_claim",
                    SelfTestStatus.PASS,
                    off,
                    f"groups read from claim {config.config['groups_claim']!r}",
                )
            )

        if self.callback_url(config) is None:
            results.append(
                _result(
                    "tap_base_url",
                    SelfTestStatus.FAIL,
                    off,
                    "TAP_BASE_URL is required to derive the OIDC callback URL for an external provider.",
                )
            )
        else:
            results.append(_result("tap_base_url", SelfTestStatus.PASS, off, f"callback: {self.callback_url(config)}"))

        return results

    def resolve_secrets(self, config: ProviderConfig) -> dict[str, str]:
        return resolve_oauth_client_secret(config.secret_key)

    def evaluate_access(self, config: ProviderConfig, claims: Mapping[str, Any]) -> AccessDecision:
        """The security core (req-tap-auth-google-oidc). Pure, claim-only.

        Order of checks (each fails closed with a distinct reason code):
          1. email present + ``email_verified`` true — a verified email is the
             precondition for everything else.
          2. domain: read from the DECLARED ``domain_source``. ``hd``: the RETURNED
             hosted-domain claim (never the request hint); a login with no ``hd``
             is denied — no silent email-domain matching. ``email``: the domain of
             the verified email from step 1. An undeclared source denies.
          3. allowed_emails: when configured, the verified email must be on the
             list. Narrows WITHIN allowed_domains, never widens; enforced on every
             login (email is mutable, so this is not a one-time provisioning gate).
          4. required_groups (req-tap-auth-idp-groups): when configured, the token's
             declared ``groups_claim`` must name at least one; an absent claim is no
             groups and denies. Enforced on every login.
        """
        email = str(claims.get("email") or "").strip().lower()
        verified = _truthy(claims.get("email_verified"))
        hd = claims.get("hd")
        hd_norm = str(hd).strip().lower() if hd else None

        if not email or not verified:
            return AccessDecision(
                allowed=False,
                reason=EmailNotVerified.reason,
                user_message="Your identity provider did not confirm a verified email address.",
                log_detail=f"email_verified={claims.get('email_verified')!r} email_present={bool(email)}",
                hd=hd_norm,
                matched_rule="email_verified",
            )

        allowed_domains = set(self._allowed_domains(config))
        source = self._domain_source(config)

        if source == "hd" and hd_norm:
            matched = hd_norm
        elif source == "email":
            matched = email.split("@")[-1]
        else:
            detail = (
                "domain_source is hd but no hd claim was returned"
                if source == "hd"
                else "domain_source is not declared (hd or email)"
            )
            return AccessDecision(
                allowed=False,
                reason=DomainNotAllowed.reason,
                user_message="Your account's domain is not permitted on this deployment.",
                log_detail=detail,
                verified_email=email,
                matched_rule="allowed_domains",
            )

        if matched not in allowed_domains:
            return AccessDecision(
                allowed=False,
                reason=DomainNotAllowed.reason,
                user_message="Your account's domain is not permitted on this deployment.",
                log_detail=f"domain {matched!r} not in allowed_domains {sorted(allowed_domains)}",
                hd=hd_norm,
                matched_domain=matched,
                verified_email=email,
                matched_rule="allowed_domains",
            )

        allowed_emails = {str(e).strip().lower() for e in (config.config.get("allowed_emails") or [])}
        if allowed_emails and email not in allowed_emails:
            return AccessDecision(
                allowed=False,
                reason=AccountNotAllowlisted.reason,
                user_message=(
                    "You authenticated correctly and your domain is allowed, but your "
                    "account is not on this deployment's allowlist. An administrator must add you."
                ),
                log_detail=f"email not in allowed_emails ({len(allowed_emails)} entr(ies))",
                hd=hd_norm,
                matched_domain=matched,
                verified_email=email,
                matched_rule="allowed_emails",
            )

        required_groups = {str(g).strip() for g in (config.config.get("required_groups") or []) if str(g).strip()}
        # The gate runs whenever it is DECLARED. A declared list whose entries are all blank
        # names no group anyone can be in, so it denies everyone rather than vanishing.
        gate_declared = bool(config.config.get("required_groups"))
        if gate_declared:
            member_of = self.groups(config, claims)
            if not member_of & required_groups:
                return AccessDecision(
                    allowed=False,
                    reason=GroupNotAllowed.reason,
                    user_message=(
                        "You authenticated correctly, but your identity provider does not list you in a "
                        "group permitted on this deployment. Ask your administrator to add you."
                    ),
                    log_detail=(
                        f"claim {config.config.get('groups_claim')!r} carried {len(member_of)} group(s), "
                        f"none of {len(required_groups)} required"
                    ),
                    hd=hd_norm,
                    matched_domain=matched,
                    verified_email=email,
                    matched_rule="required_groups",
                )

        return AccessDecision(
            allowed=True,
            hd=hd_norm,
            matched_domain=matched,
            verified_email=email,
            matched_rule="required_groups"
            if gate_declared
            else ("allowed_emails" if allowed_emails else "allowed_domains"),
        )

    def profile_snapshot(self, config: ProviderConfig, claims: Mapping[str, Any]) -> ProfileSnapshot:
        """The OIDC standard display claims (``name`` / ``given_name`` /
        ``family_name`` / ``picture``, plus Google's ``hd`` when present). Cosmetic: nothing here is an input
        to ``evaluate_access`` or to the identity key."""
        return ProfileSnapshot(
            display_name=str(claims.get("name") or ""),
            first_name=str(claims.get("given_name") or ""),
            last_name=str(claims.get("family_name") or ""),
            avatar_url=str(claims.get("picture") or ""),
            hosted_domain=str(claims.get("hd") or ""),
        )

    def self_test(self, config: ProviderConfig, secrets: Mapping[str, str], *, live: bool) -> list[SelfTestResult]:
        results = self.validate_config(config)
        off = SelfTestPhase.OFFLINE

        # Secret presence + shape (offline).
        if not secret_exists(config.secret_key):
            results.append(
                _result(
                    "secret",
                    SelfTestStatus.FAIL,
                    off,
                    f"no auth:{config.secret_key} secret file found under TAP_SECRETS_ROOT",
                )
            )
        elif not secrets.get("client_id") or not secrets.get("client_secret"):
            results.append(
                _result("secret", SelfTestStatus.FAIL, off, "resolved secret is missing client_id/client_secret")
            )
        else:
            results.append(_result("secret", SelfTestStatus.PASS, off, f"client_id …{secrets['client_id'][-14:]}"))

        # Live discovery-document check.
        results.append(self._discovery_check(config, live=live))
        return results

    def _discovery_check(self, config: ProviderConfig, *, live: bool) -> SelfTestResult:
        live_phase = SelfTestPhase.LIVE
        try:
            url = self._server_url(config) + DISCOVERY_PATH
        except ProviderError as exc:
            return _result("discovery", SelfTestStatus.FAIL, live_phase, str(exc))
        if not live:
            return _result("discovery", SelfTestStatus.SKIP, live_phase, f"live check skipped ({url})")
        try:
            resp = requests.get(url, timeout=10)
        except requests.RequestException as exc:
            return _result("discovery", SelfTestStatus.FAIL, live_phase, f"could not reach {url}: {exc}")
        if resp.status_code != 200:
            return _result("discovery", SelfTestStatus.FAIL, live_phase, f"{url} returned HTTP {resp.status_code}")
        try:
            doc = resp.json()
        except ValueError:
            return _result("discovery", SelfTestStatus.FAIL, live_phase, f"{url} did not return JSON")
        missing = [k for k in _REQUIRED_DISCOVERY_KEYS if k not in doc]
        if missing:
            return _result("discovery", SelfTestStatus.FAIL, live_phase, f"discovery doc missing keys: {missing}")
        # Exact comparison (OpenID Connect Discovery 1.0, section 4.3): a trailing slash is a
        # different issuer identifier. The slash is stripped only to build the request URL.
        declared = str(config.config.get("server_url") or "").strip()
        reported = str(doc.get("issuer") or "")
        if reported != declared:
            return _result(
                "discovery",
                SelfTestStatus.FAIL,
                live_phase,
                f"discovery at {url} reports issuer {doc.get('issuer')!r}, not the declared {declared!r}",
            )
        return _result("discovery", SelfTestStatus.PASS, live_phase, f"issuer {declared} reachable and matches")

    def build_allauth_settings(self, config: ProviderConfig, secrets: Mapping[str, str]) -> dict[str, Any]:
        if not secrets.get("client_id") or not secrets.get("client_secret"):
            raise ProviderError(f"cannot build allauth settings for {config.id}: secret not resolved")
        return {
            "provider_id": config.id,
            "name": config.display_name,
            "client_id": secrets["client_id"],
            "secret": secrets["client_secret"],
            # oauth_pkce_enabled is allauth's own per-app switch (OAuth2Provider.get_pkce_params);
            # off by default for OAuth2 apps, always on here.
            # scope is the declared list, so allauth's default (openid profile email) never
            # stands in for what the boot record asked for; a request-supplied ?scope= is refused
            # by tap_auth.middleware (req-tap-auth-google-oidc-13).
            "settings": {
                "server_url": self._server_url(config),
                "oauth_pkce_enabled": True,
                "scope": self._scopes(config),
            },
        }
