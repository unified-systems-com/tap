"""The generic ``saml`` provider type (req-tap-auth-saml-provider).

Governed by ``tap_auth/specs/spec-tap-auth-saml-v0.md``; the spec wins over this code. Nothing here is
specific to one IdP (owner ruling S12): Teleport is the first IdP, not a special case.

One TAP provider is one allauth SAML app whose slug (``client_id``) and ``provider_id`` are both the TAP
provider id, so allauth keeps each provider's request state apart. Every field is declared in the boot
record with no default (Q85c); the ``advanced`` block and ``attribute_mapping`` are written in full here so
no allauth default is relied on. TAP signs no requests and decrypts no assertions (S4), so the type has no
secret.

IdP trust comes from the metadata URL, which TAP fetches itself (``tap_auth.saml_metadata``) and hands to
allauth per request through the social adapter (``TapSocialAccountAdapter.list_apps``). Every SAML URL is
built from the canonical origin; requests on any other origin are refused before allauth runs
(``tap_auth.saml_gate``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from urllib.parse import urlsplit

from tap_auth.errors import GroupNotAllowed
from tap_auth.providers.base import (
    AccessDecision,
    ProfileSnapshot,
    ProviderConfig,
    ProviderError,
    SelfTestPhase,
    SelfTestResult,
    SelfTestStatus,
)

#: The fields a ``saml`` entry states, every one required by the boot schema (Q85c).
REQUIRED_FIELDS: Final[tuple[str, ...]] = (
    "idp_entity_id",
    "idp_metadata_url",
    "sp_entity_id",
    "want_message_signed",
    "subject_attribute",
    "email_attribute",
)

#: ``email_attribute`` value declaring that the IdP sends no email.
NO_EMAIL: Final = "none"

_RSA_SHA256: Final = "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256"
_SHA256: Final = "http://www.w3.org/2001/04/xmlenc#sha256"


def _origin_parts(url: str) -> tuple[str, str, int] | None:
    """``(scheme, host, port)`` with the default port explicit, or ``None`` for a URL with userinfo or no host."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:  # an unparseable host (e.g. an unclosed IPv6 bracket) or port is no origin at all
        return None
    if not parts.scheme or not parts.hostname or "@" in parts.netloc:
        return None
    default = {"https": 443, "http": 80}.get(parts.scheme)
    return parts.scheme, parts.hostname.lower(), port if port is not None else (default or 0)


def on_canonical_origin(url: str) -> bool:
    """Whether ``url`` is ``https`` on exactly the canonical origin's scheme, host and port (not a prefix check)."""
    from tap_auth.origin import canonical_origin

    mine = _origin_parts(url)
    canon = _origin_parts(canonical_origin())
    return mine is not None and canon is not None and mine[0] == "https" and mine == canon


def acs_url(provider_id: str) -> str:
    """The canonical ACS URL TAP advertises and requests: ``<canonical origin>/auth/saml/<id>/acs/``."""
    from tap_auth.origin import canonical_origin

    return f"{canonical_origin()}/auth/saml/{provider_id}/acs/"


def _result(check: str, status: SelfTestStatus, phase: SelfTestPhase, message: str) -> SelfTestResult:
    return SelfTestResult(check=check, status=status, phase=phase, message=message)


class SamlProvider:
    """``saml``: any SAML 2.0 IdP, on allauth's stock ``saml`` provider (req-tap-auth-saml-provider)."""

    type = "saml"
    allauth_provider = "saml"

    def callback_url(self, config: ProviderConfig) -> str | None:
        """The ACS URL to register at the IdP (SAML's callback)."""
        return acs_url(config.id)

    # -- offline validation -------------------------------------------------------------------------------

    def validate_config(self, config: ProviderConfig) -> list[SelfTestResult]:
        """What the boot schema cannot say: the SP entity ID is on the canonical origin, and the type is
        link-only. Field presence, ``https`` metadata and ``auto_provision: false`` are the schema's."""
        off = SelfTestPhase.OFFLINE
        results = []
        missing = [name for name in REQUIRED_FIELDS if name not in config.config]
        if missing:
            results.append(_result("fields", SelfTestStatus.FAIL, off, f"missing required field(s): {missing}"))
        else:
            results.append(_result("fields", SelfTestStatus.PASS, off, "every required field is stated"))
        sp = str(config.config.get("sp_entity_id", ""))
        if on_canonical_origin(sp):
            results.append(_result("sp_entity_id", SelfTestStatus.PASS, off, "on the canonical origin"))
        else:
            results.append(
                _result(
                    "sp_entity_id",
                    SelfTestStatus.FAIL,
                    off,
                    "sp_entity_id must be an https URL whose scheme, host and port are exactly the canonical "
                    "origin's (TAP_PASSKEY_ORIGIN)",
                )
            )
        if config.auto_provision:
            results.append(
                _result("auto_provision", SelfTestStatus.FAIL, off, "a saml provider must not auto-provision")
            )
        if "group_roles" in config.config:
            results.append(
                _result("group_roles", SelfTestStatus.FAIL, off, "group_roles is not available for saml in v0")
            )
        return results

    def resolve_secrets(self, config: ProviderConfig) -> dict[str, str]:
        """No secret: TAP signs no requests and decrypts no assertions (S4)."""
        return {}

    # -- per login ----------------------------------------------------------------------------------------

    def groups(self, config: ProviderConfig, claims: Mapping[str, Any]) -> set[str]:
        """Every value of the declared ``groups_attribute``; none when it is undeclared or absent."""
        name = config.config.get("groups_attribute")
        if not name:
            return set()
        values = claims.get(name) or []
        if isinstance(values, str):
            values = [values]
        return {str(v).strip() for v in values if str(v).strip()}

    def evaluate_access(self, config: ProviderConfig, claims: Mapping[str, Any]) -> AccessDecision:
        """The group gate, when declared (S5: "gate yes, map later"). A SAML email is never verified
        (no ``email_verified`` in SAML), so ``verified_email`` stays ``None``: it never feeds
        ``initial_admins`` or ``initial_grants``. Who the person is comes from links (Identity And Linking)."""
        required = {str(g).strip() for g in (config.config.get("required_groups") or []) if str(g).strip()}
        if config.config.get("required_groups"):
            if not self.groups(config, claims) & required:
                return AccessDecision(
                    allowed=False,
                    reason=GroupNotAllowed.reason,
                    user_message="Your account is not in a group permitted on this deployment.",
                    log_detail="no required group in the declared groups attribute",
                    matched_rule="required_groups",
                )
        return AccessDecision(allowed=True, matched_rule="required_groups" if required else "saml")

    def profile_snapshot(self, config: ProviderConfig, claims: Mapping[str, Any]) -> ProfileSnapshot:
        """Nothing cosmetic is read in v0: SAML has no standard display-name attribute."""
        return ProfileSnapshot()

    # -- self-test ------------------------------------------------------------------------------------------

    def self_test(self, config: ProviderConfig, secrets: Mapping[str, str], *, live: bool) -> list[SelfTestResult]:
        """Offline checks always; live, fetch the metadata once and report the entity ID and the signing
        certificate's fingerprint, so a wrong URL is seen at boot rather than at the first login."""
        results = self.validate_config(config)
        results.append(self._xmlsec_check(config))
        if not live:
            results.append(_result("metadata", SelfTestStatus.SKIP, SelfTestPhase.LIVE, "live checks not run"))
            return results
        from tap_auth.saml_metadata import SamlMetadataUnavailable, fetch_idp

        try:
            block = fetch_idp(str(config.config["idp_metadata_url"]), str(config.config["idp_entity_id"]))
        except (SamlMetadataUnavailable, KeyError) as exc:
            results.append(_result("metadata", SelfTestStatus.FAIL, SelfTestPhase.LIVE, f"metadata unavailable: {exc}"))
            return results
        results.append(
            _result(
                "metadata",
                SelfTestStatus.PASS,
                SelfTestPhase.LIVE,
                f"IdP {block.entity_id}; SSO {block.sso_url}; signing certificate sha256 {block.certificate_fingerprint}",
            )
        )
        return results

    def _xmlsec_check(self, config: ProviderConfig) -> SelfTestResult:
        """req-tap-auth-saml-dependency-4: the signature library must import where a saml provider is named."""
        try:
            import xmlsec  # noqa: F401
        except Exception as exc:  # noqa: BLE001 - any import failure is the finding.
            return _result(
                "xmlsec",
                SelfTestStatus.FAIL,
                SelfTestPhase.OFFLINE,
                f"provider '{config.id}': xmlsec cannot be imported ({type(exc).__name__}); SAML signatures "
                "cannot be checked on this image",
            )
        return _result("xmlsec", SelfTestStatus.PASS, SelfTestPhase.OFFLINE, "xmlsec imports")

    # -- allauth ------------------------------------------------------------------------------------------

    def build_allauth_settings(self, config: ProviderConfig, secrets: Mapping[str, str]) -> dict[str, Any]:
        """One allauth SAML app, every setting stated. ``idp`` carries the entity ID only here: the adapter
        fills ``sso_url`` and ``x509cert`` per request from TAP's own metadata fetch."""
        c = config.config
        missing = [name for name in REQUIRED_FIELDS if name not in c]
        if missing:
            raise ProviderError(f"saml provider '{config.id}' is missing {missing}")
        email_attribute = str(c["email_attribute"])
        mapping: dict[str, Any] = {"uid": str(c["subject_attribute"])}
        if email_attribute != NO_EMAIL:
            mapping["email"] = email_attribute
        return {
            "provider_id": config.id,
            "name": config.display_name,
            "client_id": config.id,
            "settings": {
                "idp": {"entity_id": str(c["idp_entity_id"])},
                "sp": {"entity_id": str(c["sp_entity_id"])},
                "attribute_mapping": mapping,
                "use_nameid_for_email": False,
                "advanced": advanced_block(bool(c["want_message_signed"])),
            },
        }


def advanced_block(want_message_signed: bool) -> dict[str, Any]:
    """allauth's ``advanced`` block, every key stated (spec, Assertion Checks)."""
    return {
        "strict": True,
        "want_assertion_signed": True,
        "want_message_signed": want_message_signed,
        "reject_deprecated_algorithm": True,
        "signature_algorithm": _RSA_SHA256,
        "digest_algorithm": _SHA256,
        "reject_idp_initiated_sso": True,
        "want_assertion_encrypted": False,
        "authn_request_signed": False,
        "want_name_id": False,
        "want_attribute_statement": True,
        "logout_request_signed": False,
        "logout_response_signed": False,
        "metadata_signed": False,
        "name_id_encrypted": False,
        "want_name_id_encrypted": False,
        "allow_single_label_domains": False,
        "allow_repeat_attribute_name": True,
    }
