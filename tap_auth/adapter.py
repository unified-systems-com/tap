"""TAP-owned allauth adapters — the social-login security chokepoint.

allauth's defaults are not safe for TAP's posture: left alone it would
auto-connect a social login to an existing local account by verified email, and
it has no notion of TAP's domain/allowlist policy. This module overrides the
relevant hooks so that EVERY social login is gated by TAP policy before a user
is ever created or connected (req-tap-auth-external-identity,
req-tap-auth-google-oidc):

  - ``pre_social_login`` is the chokepoint. It resolves the provider's access
    policy and runs the provider's ``evaluate_access`` BEFORE any auto-signup; a
    disallowed account is denied here, never after a user exists. The POLICY is the
    provider's (openid_connect: verified email + ``hd`` domain + ``allowed_emails``;
    github_oauth: numeric-id / login / owner allowlist) — this module knows only
    that a decision was made, never a provider's claim vocabulary. It also enforces
    linking-disabled: a new social account whose verified email matches an existing
    TAP user is refused (no silent auto-connect).
  - ``is_auto_signup_allowed`` gates provisioning on the provider's
    ``auto_provision`` policy.
  - IdP group mapping (req-tap-auth-idp-groups): a provider that declares
    ``group_roles`` has its mapped roles reconciled on EVERY login — on
    ``save_user`` for a new user, at the end of ``pre_social_login`` for a
    returning one — removing only memberships an ``IdpGroupGrant`` row says the
    mapping itself granted.
  - ``save_user`` upserts the ``ExternalIdentity`` (durable subject link — an OIDC
    ``sub``, a GitHub numeric user id), stamps a deterministic non-display
    username, and applies the declared initial-admin grant. Display fields come
    from the provider's ``profile_snapshot``; the only email ever written is one
    the IdP itself asserted as verified.

Every denial is a structured security event with a redacted subject, and is
surfaced to the user as a specific, safe hint (login_denied.html) rather than an
opaque failure.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any, NoReturn

from allauth.account.adapter import DefaultAccountAdapter
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.socialaccount.models import SocialLogin
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.http import HttpRequest
from django.shortcuts import render
from django.utils import timezone

from tap.proxy_trust import client_ip
from tap_auth.errors import DomainNotAllowed
from tap_auth.idp_grants import KEPT_DECLARED, REVOKED, drop_grant, user_grants_locked
from tap_auth.models import ExternalIdentity, ExternalIdentityStatus, IdpGroupGrant, UserKind
from tap_auth.providers import AccessDecision, get_provider, get_provider_config
from tap_auth.providers.base import VERIFIED_EMAILS_CLAIM, ProfileSnapshot
from tap_auth.providers.github_oauth import PROVIDER_TYPE as _OWNER_PROVIDER_TYPE
from tap_auth.roles import is_login_grantable

logger = logging.getLogger(__name__)

#: The session key naming the ``saml`` provider a session signed in through (req-tap-auth-saml-session-2).
SAML_PROVIDER_SESSION_KEY = "tap_saml_provider"


def user_display(user: Any) -> str:
    """Human-facing label for a user (allauth ``ACCOUNT_USER_DISPLAY``).

    The generated external username (``ext-<provider>-<hash>``) is a non-display
    login key — the UI must show email/display name instead
    (req-tap-auth-external-identity). Prefer the email; fall back to the username
    only for accounts without one (e.g. a local admin)."""
    email = getattr(user, "email", "") or ""
    return email or user.get_username()


def _redact_subject(subject: str) -> str:
    """Provider subjects (OIDC ``sub``) are never logged in full
    (req-tap-auth-external-identity)."""
    if not subject:
        return "sub#<none>"
    return "sub#" + hashlib.sha256(subject.encode("utf-8")).hexdigest()[:12]


def _pick_claims(extra_data: object) -> dict[str, Any]:
    """Normalize an allauth ``extra_data`` payload into a flat claims dict.

    allauth 65 stores ``extra_data`` WRAPPED as ``{"userinfo": {...},
    "id_token": {...}}`` and only un-wraps it for the uid (``_pick_data``), not
    for ``extract_extra_data``. The security-relevant claims (``email_verified``,
    ``hd``, ``email``, ``sub``) live inside those sub-dicts, so we merge them —
    with the **signed id_token taking precedence** on overlap, honoring the spec's
    "enforce the domain via the returned id_token ``hd`` claim". Falls back to the
    dict itself for non-wrapped/older shapes — which is also the shape a plain
    OAuth2 provider produces (github's ``extra_data`` is the raw ``/user`` body,
    with no ``userinfo``/``id_token`` envelope), so that branch carries both cases.
    """
    if not isinstance(extra_data, dict):
        return {}
    userinfo = extra_data.get("userinfo")
    id_token = extra_data.get("id_token")
    if isinstance(userinfo, dict) or isinstance(id_token, dict):
        merged: dict[str, Any] = {}
        if isinstance(userinfo, dict):
            merged.update(userinfo)
        if isinstance(id_token, dict):
            merged.update(id_token)  # signed id_token wins on email_verified / hd / sub
        return merged
    return dict(extra_data)


def _claims_for(sociallogin: SocialLogin) -> dict[str, Any]:
    """The claims a provider's ``evaluate_access`` sees for this login.

    ``extra_data`` plus one injected key: ``VERIFIED_EMAILS_CLAIM``, the addresses
    the IdP ITSELF asserts as verified.

    Why the adapter and not each provider: allauth has already resolved this. An
    OIDC id_token carries ``email_verified`` inline, but a plain-OAuth2 provider's
    verification arrives out of band — allauth fetches GitHub's ``/user/emails``,
    turns it into ``SocialLogin.email_addresses``, and then *strips* it back out of
    ``extra_data`` (``GitHubProvider.extract_extra_data``). A provider re-fetching
    it would be a second derivation of a fact allauth already holds; reading it off
    the SocialLogin here is the one derivation.

    Primary-first, verified-only. Unverified addresses are dropped rather than
    ordered last: the point of the list is that every entry on it is trustworthy
    enough to become ``User.email``, which keys the initial-grants role map.
    """
    claims = _pick_claims(sociallogin.account.extra_data)
    addresses = getattr(sociallogin, "email_addresses", None) or []
    verified = [a for a in addresses if getattr(a, "verified", False) and getattr(a, "email", "")]
    verified.sort(key=lambda a: not getattr(a, "primary", False))
    # UNCONDITIONAL for the same reason as the email write above: a conditional
    # assignment leaves an attacker-supplied value in place when the IdP asserted
    # nothing. `extra_data` is upstream-controlled, and a JSON object key may be any
    # string — so a hostile provider CAN mint `tap:verified_emails` in its own payload,
    # despite what the constant's docstring used to claim. Always writing (empty list
    # when nothing is verified) seals the channel (tap#701).
    claims[VERIFIED_EMAILS_CLAIM] = [str(a.email).strip().lower() for a in verified]
    return claims


class TapSocialAccountAdapter(DefaultSocialAccountAdapter):
    """Social-login security chokepoint (see module docstring)."""

    def pre_social_login(self, request: HttpRequest, sociallogin: SocialLogin) -> None:
        provider_id = sociallogin.account.provider
        subject = sociallogin.account.uid
        claims = _claims_for(sociallogin)

        config = get_provider_config(provider_id)
        if config is None:
            # A provider with no TAP policy must not be able to log anyone in, and the
            # roles its mapping granted earlier go with it (req-tap-auth-idp-groups).
            self._revoke_mapped_roles_on_denial(sociallogin)
            self._deny(
                request,
                provider_id=provider_id,
                subject=subject,
                decision=AccessDecision(
                    allowed=False,
                    reason=DomainNotAllowed.reason,
                    user_message="This login provider is not configured on this deployment.",
                    log_detail=f"no provider config for '{provider_id}'",
                ),
            )

        if config.type == "saml":
            # SAML signs people in only through an explicit link, never by sign-up or email
            # (tap_auth/specs/spec-tap-auth-saml-v0.md, req-tap-auth-saml-identity).
            self._saml_login(request, sociallogin, config, claims)
            return

        decision = get_provider(config.type).evaluate_access(config, claims)
        if not decision.allowed:
            # A verified token that no longer passes the gate (dropped from required_groups,
            # de-listed email or domain) is the deprovisioning signal: the roles this
            # provider's mapping granted are revoked BEFORE the refusal, so leaving the IdP
            # group cannot keep tap_admin alive on an open session or a local password.
            self._revoke_mapped_roles_on_denial(sociallogin)
            self._deny(request, provider_id=provider_id, subject=subject, decision=decision)

        # Linking disabled (req-tap-auth-external-identity): a NEW social account
        # (not an already-linked returning login) whose verified email already
        # belongs to a TAP user is refused — allauth would otherwise auto-connect.
        if not sociallogin.is_existing and decision.verified_email:
            user_model = get_user_model()
            if user_model.objects.filter(email__iexact=decision.verified_email).exists():
                self._deny(
                    request,
                    provider_id=provider_id,
                    subject=subject,
                    decision=AccessDecision(
                        allowed=False,
                        reason="identity_linking_disabled",
                        user_message=(
                            "An account with this email already exists on this deployment. "
                            "Account linking is disabled; an administrator must resolve this."
                        ),
                        log_detail="new social account; verified email matches an existing user",
                        verified_email=decision.verified_email,
                        hd=decision.hd,
                    ),
                )

        # A returning login never reaches save_user, so the IdP group mapping is
        # reconciled here, after every gate has admitted it (req-tap-auth-idp-groups).
        if sociallogin.is_existing and getattr(sociallogin.user, "pk", None):
            self._reconcile_group_roles(sociallogin, sociallogin.user)

    def list_apps(self, request: HttpRequest, provider: Any = None, client_id: Any = None) -> list[Any]:
        """allauth's apps, with a ``saml`` app's IdP block filled from TAP's own metadata fetch.

        Only when allauth asks for one SAML app by its slug (its SAML views do, through ``get_app``), so a
        page that merely lists providers never fetches metadata. The fetch refuses redirects and non-https
        URLs and caches for an hour (``tap_auth.saml_metadata``; S3, S13, S14); a failure raises
        ``SamlMetadataUnavailable``, which ``tap_auth.saml_gate`` answers with the sign-in-unavailable page
        (req-tap-auth-saml-provider-3). allauth's own ``metadata_url`` fetch never runs."""
        apps: list[Any] = super().list_apps(request, provider=provider, client_id=client_id)
        if provider != "saml" or not client_id:
            return apps
        import copy

        from tap_auth.saml_metadata import fetch_idp

        filled = []
        for app in apps:
            config = get_provider_config(app.provider_id or app.client_id)
            if config is None or config.type != "saml":
                filled.append(app)
                continue
            block = fetch_idp(str(config.config["idp_metadata_url"]), str(config.config["idp_entity_id"]))
            app = copy.copy(app)
            app.settings = {**copy.deepcopy(app.settings), "idp": block.as_allauth_idp()}
            filled.append(app)
        return filled

    def _saml_login(self, request: HttpRequest, sociallogin: SocialLogin, config: Any, claims: dict[str, Any]) -> None:
        """A SAML login: the declared subject attribute, the group gate, then the explicit link.

        - The subject is the declared ``subject_attribute``'s value. allauth falls back to the NameID when it is
          absent; TAP refuses that (``subject_missing``, req-tap-auth-saml-identity-5).
        - The link must be active and bound to this provider's current IdP entity ID and subject attribute
          (req-tap-auth-saml-identity-6); otherwise ``identity_not_linked``, and no user is created (-1, -4).
        - Failing a link, and only for a subject with no link row at all, the provider's stated ``email_match``
          may join the one active user with the asserted email; that writes the link (-7, -8; Q216).
        - An inactive TAP user is refused whatever the IdP says (req-tap-auth-saml-session-3).
        - allauth's own ``SocialAccount`` follows the link: TAP's ``ExternalIdentity`` is the authority, so a
          relinked subject signs in as the user it is linked to now.
        """
        provider_id = config.id
        attribute = str(config.config.get("subject_attribute", ""))
        values = claims.get(attribute)
        if isinstance(values, str):
            values = [values]
        subject = str(values[0]).strip() if values else ""
        if not subject or subject != str(sociallogin.account.uid):
            self._deny(
                request,
                provider_id=provider_id,
                subject=subject or "<none>",
                decision=AccessDecision(
                    allowed=False,
                    reason="subject_missing",
                    user_message="Your identity provider did not send the identifier this deployment signs people in by.",
                    log_detail=f"declared subject attribute {attribute!r} absent; NameID is not used",
                ),
            )
        decision = get_provider(config.type).evaluate_access(config, claims)
        if not decision.allowed:
            self._deny(request, provider_id=provider_id, subject=subject, decision=decision)
        link = (
            ExternalIdentity.objects.filter(
                provider_id=provider_id,
                provider_type="saml",
                subject=subject,
                idp_entity_id=str(config.config.get("idp_entity_id", "")),
                subject_attribute=attribute,
                status=ExternalIdentityStatus.ACTIVE,
            )
            .select_related("user")
            .first()
        )
        if link is None:
            link = self._saml_email_join(config, claims, subject)
        if link is None or not link.user.is_active:
            raise self._denial(
                request,
                provider_id=provider_id,
                subject=subject,
                decision=AccessDecision(
                    allowed=False,
                    reason="identity_not_linked" if link is None else "inactive_actor",
                    user_message=(
                        "Your account is not linked to a user on this deployment. An administrator must link it."
                        if link is None
                        else "Your account on this deployment is not active."
                    ),
                    log_detail="no active link for this subject under the current IdP and attribute"
                    if link is None
                    else "the linked TAP user is inactive",
                ),
            )
        user = link.user
        if not sociallogin.is_existing:
            sociallogin.user = user
            sociallogin.save(request, connect=True)
        elif sociallogin.user.pk != user.pk:
            sociallogin.account.user = user
            sociallogin.account.save(update_fields=["user"])
            sociallogin.user = user
        link.last_login = timezone.now()
        link.save(update_fields=["last_login", "last_seen"])
        # The user this sign-in logs in was read no later than the link check above (allauth's own lookup, or the
        # same query as the link), so its session auth hash comes from a salt no newer than the link status it
        # passed. An unlink committing after that check rotated the salt, and this session fails its next request
        # (req-tap-auth-saml-session-4); the save guard on User keeps SocialLogin.save() from writing it back.
        # Which provider this session came from, for the logout redirect (req-tap-auth-saml-session-2).
        request.session[SAML_PROVIDER_SESSION_KEY] = provider_id

    @staticmethod
    def _saml_email_join(config: Any, claims: dict[str, Any], subject: str) -> Any | None:
        """The link an email match writes for ``subject``, or ``None`` (owner rulings Q184, Q216).

        Acts only when the provider states ``email_match`` with ``issuer_vouches_for_email: true``; SAML has
        no verified flag, so the operator's vouch is what lets it act. ``auto_join_by_email`` refuses when any
        row exists for the subject, so a deactivated link is never bypassed.
        """
        from tap_auth.identity_links import auto_join_by_email, resolve_provider, user_for_email

        match = config.config.get("email_match")
        if not isinstance(match, dict) or match.get("issuer_vouches_for_email") is not True:
            return None
        values = claims.get(str(match.get("email_attribute", "")))
        if isinstance(values, (list, tuple)):
            values = values[0] if len(values) == 1 else None
        user = user_for_email(
            values,
            allowed_domains=frozenset(str(d).strip().lower() for d in match.get("allowed_domains") or ()),
            allowed_emails=frozenset(str(e).strip().lower() for e in match.get("allowed_emails") or ()),
        )
        if user is None:
            return None
        return auto_join_by_email(resolve_provider(config.id), subject=subject, user=user)

    def is_open_for_signup(self, request: HttpRequest, sociallogin: SocialLogin) -> bool:
        # Social provisioning must NOT be gated by the LOCAL public-signup toggle.
        # allauth's default delegates this to the account adapter's
        # is_open_for_signup (which we close for local self-signup), so without
        # this override a permitted Google login hits "Sign Up Closed". Social
        # signup is governed instead by pre_social_login (security) +
        # is_auto_signup_allowed (per-provider auto_provision).
        return True

    def is_auto_signup_allowed(self, request: HttpRequest, sociallogin: SocialLogin) -> bool:
        config = get_provider_config(sociallogin.account.provider)
        return bool(config and config.auto_provision)

    def save_user(self, request: HttpRequest, sociallogin: SocialLogin, form: Any = None) -> Any:
        user = super().save_user(request, sociallogin, form)
        self._sync_external_identity(sociallogin, user)
        self._apply_initial_grants(user)
        self._apply_owner_grant(sociallogin, user)
        # Last, so a role initial_admins / initial_grants / the owner grant already gave
        # is seen as held and never recorded as IdP-granted (req-tap-auth-idp-groups).
        self._reconcile_group_roles(sociallogin, user)
        return user

    # -- internals ---------------------------------------------------------

    def _deny(
        self,
        request: HttpRequest,
        *,
        provider_id: str,
        subject: str,
        decision: AccessDecision,
    ) -> NoReturn:
        """Log a structured security event and short-circuit with a specific,
        safe 403 page. Raises ImmediateHttpResponse — never returns."""
        raise self._denial(request, provider_id=provider_id, subject=subject, decision=decision)

    def _denial(
        self,
        request: HttpRequest,
        *,
        provider_id: str,
        subject: str,
        decision: AccessDecision,
    ) -> ImmediateHttpResponse:
        """Log the denial and build the 403 :meth:`_deny` raises. A caller whose flow continues after
        the refusal writes ``raise self._denial(...)`` so the raise is visible where it happens."""
        logger.warning(
            "[4d89] login denied: provider=%s reason=%s rule=%s subject=%s email=%s detail=%s",
            provider_id,
            decision.reason,
            decision.matched_rule or "<none>",
            _redact_subject(subject),
            decision.verified_email or "<none>",
            decision.log_detail,
        )
        response = render(
            request,
            "tap_web/auth/login_denied.html",
            {"reason": decision.reason, "message": decision.user_message},
            status=403,
        )
        return ImmediateHttpResponse(response)

    def _sync_external_identity(self, sociallogin: SocialLogin, user: Any) -> None:
        provider_id = sociallogin.account.provider
        subject = sociallogin.account.uid
        claims = _claims_for(sociallogin)
        config = get_provider_config(provider_id)
        provider = get_provider(config.type) if config else None
        decision = provider.evaluate_access(config, claims) if (provider and config) else None
        profile = provider.profile_snapshot(config, claims) if (provider and config) else ProfileSnapshot()

        # ONLY a provider-asserted verified email. There used to be an
        # `or claims.get("email")` fallback here, which was unreachable under
        # openid_connect (an allowed decision always carries a verified email) and a
        # privilege-escalation path under any provider whose payload carries an
        # UNVERIFIED address: this value becomes `User.email`, and `User.email` is
        # the key of the TAP_AUTH_INITIAL_GRANTS role map. GitHub's `/user` email
        # is typed in by the account holder, so under github_oauth that fallback
        # would have let anyone who could pass the allowlist... and anyone who
        # could not reach it at all is irrelevant — but an allowlisted account
        # could self-assert an initial-admin's address and be granted tap_admin.
        # No fallback: an unverifiable email is simply absent (req-tap-auth-github-oauth).
        email = (decision.verified_email if decision else "") or ""
        display = profile.display_name
        hd = (decision.hd if decision else "") or profile.hosted_domain
        avatar = profile.avatar_url

        ExternalIdentity.objects.update_or_create(
            provider_id=provider_id,
            subject=subject,
            defaults={
                "provider_type": config.type if config else "",
                "user": user,
                "email_snapshot": email,
                "display_name_snapshot": display,
                "hosted_domain_snapshot": hd,
                "last_login": timezone.now(),
                "status": ExternalIdentityStatus.ACTIVE,
            },
        )

        # Deterministic, non-display username + verified email + human kind +
        # display name/avatar (the UI shows these, never the generated username).
        user.username = ExternalIdentity.generate_username(provider_id, subject)
        # UNCONDITIONAL, and that is the whole point. allauth's
        # `DefaultSocialAccountAdapter.populate_user` — which TAP does NOT override —
        # has ALREADY written the provider's self-asserted email onto this user before
        # we get here. A conditional write leaves that value in place exactly when the
        # provider asserted nothing verified, which is the GitHub case this guard exists
        # for: `/user/emails` can return 404 (allauth's own documented branch), the
        # verified set is then empty, and the self-asserted address would survive into
        # `User.email` — the key of the TAP_AUTH_INITIAL_GRANTS role map (tap#701).
        # An absent assertion must CLEAR the field, never preserve what was there.
        user.email = email
        # Name parts come from the provider's own vocabulary, not from hardcoded
        # Google claim names. A provider that has no given/family split (GitHub has
        # one free-text `name`) leaves these empty rather than guessing a split.
        if profile.first_name:
            user.first_name = profile.first_name
        if profile.last_name:
            user.last_name = profile.last_name
        user.avatar_url = avatar
        user.user_kind = UserKind.HUMAN
        user.save(update_fields=["username", "email", "first_name", "last_name", "avatar_url", "user_kind"])
        logger.info(
            "[0128] external identity synced: provider=%s subject=%s email=%s",
            provider_id,
            _redact_subject(subject),
            email or "<none>",
        )

    def _apply_initial_grants(self, user: Any) -> None:
        """Grant the declared roles for an email on login (req-tap-auth-boot,
        req-tap-auth-roles). Reads the effective ``TAP_AUTH_INITIAL_GRANTS`` map
        (email -> roles; ``initial_admins`` already folded in as ``tap_admin``).

        Add/update-only and idempotent — never removes (a typo or de-listing
        cannot silently revoke; de-provisioning is a separate explicit action).
        Defense-in-depth: even though the boot schema + validation constrain the
        map to human-assignable roles, a role that is not human-assignable (a
        leaked/drifted entry) is refused here too, so a person can never be granted
        a program-actor's authority through this path."""
        if not user.email:
            return
        grants = getattr(settings, "TAP_AUTH_INITIAL_GRANTS", {}) or {}
        roles_for_email = grants.get(user.email.lower())
        if not roles_for_email:
            return
        for role in roles_for_email:
            if not is_login_grantable(role):
                logger.warning(
                    "[6351] refusing non-human-grantable role in initial_grants: email=%s role=%s",
                    user.email,
                    role,
                )
                continue
            group = Group.objects.filter(name=role).first()
            if group is None:
                logger.warning(
                    "[7af2] initial grant declared for %s but group '%s' is missing (run auth sync)",
                    user.email,
                    role,
                )
                continue
            user.groups.add(group)
            logger.info("[c331] initial grant applied: email=%s role=%s", user.email, role)

    def _reconcile_group_roles(self, sociallogin: SocialLogin, user: Any) -> None:
        """Reconcile the provider's IdP group mapping for this login (req-tap-auth-idp-groups).

        TAP-IMPLEMENTS: req-tap-auth-idp-groups@75615901ea74/11cf49f5ae4d (enforcement) — mapped roles added
            and removed on every login, removal bounded by recorded provenance.

        Desired = the human-assignable roles ``group_roles`` maps the token's groups to.
        - A desired role the user lacks is added, and an ``IdpGroupGrant`` row records
          that the mapping granted it.
        - A desired role the user already holds from elsewhere is left alone, with no
          row: the mapping did not grant it, so it may never take it away.
        - A role the mapping granted earlier (a row exists) that is no longer desired is
          removed with its row. Memberships without a row are never touched, so
          ``initial_admins`` / ``initial_grants`` / owner / administrator grants survive
          the user leaving the IdP group.
        A provider with no ``group_roles`` has an empty desired set: nothing is added, and
        any role a mapping it declared earlier recorded is removed, so deleting the mapping
        is a revocation, not a freeze.

        Roles also declared for this user by configuration (``initial_admins`` /
        ``initial_grants``, the owner grant) are never removed here: the provenance row is
        dropped and the membership stays, because the declaration now holds it.

        Provenance is per provider. A membership two providers' mappings both hold is removed
        only when the last of them stops indicating it.
        """
        provider_id = sociallogin.account.provider
        config = get_provider_config(provider_id)
        if config is None:
            return
        provider = get_provider(config.type)
        mapper = getattr(provider, "mapped_roles", None)
        mapped = mapper(config, _claims_for(sociallogin)) if mapper is not None else None

        desired: set[str] = set()
        for role in sorted(mapped or ()):
            if not is_login_grantable(role):
                logger.warning(
                    "[6352] refusing non-human-grantable role in group_roles: provider=%s role=%s", provider_id, role
                )
                continue
            desired.add(role)

        with user_grants_locked(user):
            self._grant_desired(user, provider_id, desired)
            self._revoke_unmapped(sociallogin, user, desired)

    def _grant_desired(self, user: Any, provider_id: str, desired: set[str]) -> None:
        for role in sorted(desired):
            group = Group.objects.filter(name=role).first()
            if group is None:
                logger.warning("[7af3] group_roles maps to '%s' but the group is missing (run auth sync)", role)
                continue
            if not user.groups.filter(pk=group.pk).exists():
                user.groups.add(group)
                IdpGroupGrant.objects.get_or_create(user=user, group=group, provider_id=provider_id)
                logger.info("[c332] idp group role granted: provider=%s user=%s role=%s", provider_id, user.pk, role)
            elif IdpGroupGrant.objects.filter(user=user, group=group).exclude(provider_id=provider_id).exists():
                # Already held, but only because another provider's mapping granted it: this
                # provider indicates it too, so it shares the provenance.
                IdpGroupGrant.objects.get_or_create(user=user, group=group, provider_id=provider_id)

    def _revoke_mapped_roles_on_denial(self, sociallogin: SocialLogin) -> None:
        """Revoke every role this provider's mapping granted a RETURNING user who is now refused.

        Only an existing, linked account: a new login that is refused has no user and no
        grants. Runs before ``_deny`` raises (req-tap-auth-idp-groups)."""
        user = getattr(sociallogin, "user", None)
        if sociallogin.is_existing and getattr(user, "pk", None):
            with user_grants_locked(user):
                self._revoke_unmapped(sociallogin, user, desired=set())

    def _revoke_unmapped(self, sociallogin: SocialLogin, user: Any, desired: set[str]) -> None:
        """Remove the roles this provider's mapping granted that are no longer ``desired``."""
        provider_id = sociallogin.account.provider
        declared = self._declared_roles(sociallogin, user)
        for grant in IdpGroupGrant.objects.filter(user=user, provider_id=provider_id).select_related("group"):
            role = grant.group.name
            if role in desired:
                continue
            outcome = drop_grant(grant, declared=declared)
            if outcome == KEPT_DECLARED:
                logger.info(
                    "[c334] idp mapping no longer indicates role=%s for user=%s, but configuration declares it: "
                    "provenance dropped, membership kept",
                    role,
                    user.pk,
                )
            elif outcome == REVOKED:
                logger.warning(
                    "[c333] idp group role revoked: provider=%s user=%s role=%s (no longer indicated by the mapping)",
                    provider_id,
                    user.pk,
                    role,
                )

    def _declared_roles(self, sociallogin: SocialLogin, user: Any) -> set[str]:
        """Roles configuration declares for this user: ``TAP_AUTH_INITIAL_GRANTS`` by verified
        email (``initial_admins`` folded in) and the owner grant. The mapping never removes these."""
        roles: set[str] = set()
        grants = getattr(settings, "TAP_AUTH_INITIAL_GRANTS", {}) or {}
        if getattr(user, "email", ""):
            roles.update(grants.get(user.email.lower()) or ())
        owner_role = self._owner_role_for(sociallogin)
        if owner_role:
            roles.add(owner_role)
        return roles

    def _apply_owner_grant(self, sociallogin: SocialLogin, user: Any) -> None:
        """Grant the instance OWNER a role, keyed on ``(provider, uid)`` — not on email.

        Why this exists at all. ``_apply_initial_grants`` above keys on ``user.email``, and
        for a Codespace that key is unavailable: ``boot/codespace_demo.boot.json`` says so in
        its own description — ``initial_admins`` / ``initial_grants`` are keyed on a VERIFIED
        EMAIL and nothing can know the visitor's address in advance, because the Codespace
        token is repository-scoped. So the profile declares no grants, the map is empty, and
        the owner lands on ``Forbidden (capability_denied)`` immediately after a completely
        successful sign-in. OBSERVED 2026-09-22 on a live Codespace.

        Why keyed on the id. ``instance_owner()`` already says it for admission: "Only the
        ``user_id`` authorizes. The ``login`` is returned for diagnostics" — an owner known
        by handle cannot be identified after a rename. The identity this instance already
        trusts to ADMIT exactly one person is the identity that should GRANT that person a
        role; introducing email as a second, weaker key for the same decision is how the two
        drift apart. Email is not identity.

        OFF UNLESS ASKED. ``TAP_AUTH_OWNER_ROLE`` is empty by default, so an install that
        does not set it sees no change whatsoever — this cannot retroactively hand anyone a
        role. The Codespaces derivation sets it (``scripts/codespace-env``), which is the one
        deployment where "the account that created this instance" is a meaningful principal.

        Same guarantees as the grant path beside it: add-only, idempotent, never revokes, and
        a role that is not human-grantable is refused here too, so this can never be used to
        give a person a program actor's authority.
        """
        role = self._owner_role_for(sociallogin)
        if not role:
            return
        uid = str(getattr(getattr(sociallogin, "account", None), "uid", "") or "").strip()
        group = Group.objects.filter(name=role).first()
        if group is None:
            logger.warning(
                "[9d15] owner grant declared for uid=%s but group '%s' is missing (run auth sync)",
                uid,
                role,
            )
            return

        user.groups.add(group)
        logger.info("[9d16] owner grant applied: provider_uid=%s role=%s", uid, role)

    def _owner_role_for(self, sociallogin: SocialLogin) -> str | None:
        """The role ``TAP_AUTH_OWNER_ROLE`` grants this login, or None when it does not apply
        (no role declared, no owner resolved, a different uid, the wrong provider, or a role
        that is not human-grantable). See ``_apply_owner_grant`` for why each check exists."""
        role = (getattr(settings, "TAP_AUTH_OWNER_ROLE", "") or "").strip()
        if not role:
            return None

        from tap_auth.providers.github_oauth import instance_owner

        _owner_login, owner_id = instance_owner()
        if not owner_id:
            # No owner resolved. `evaluate_access` already denies in this state; granting on
            # an unresolved owner would be the mirror-image fail-open of that refusal.
            return None

        account = getattr(sociallogin, "account", None)
        provider_id = str(getattr(account, "provider", "") or "").strip()
        uid = str(getattr(account, "uid", "") or "").strip()
        if uid != owner_id:
            return None

        # BIND THE PROVIDER, not just the uid — and bind it by TYPE, not merely by "some
        # provider that declares owner_only".
        #
        # A uid is only unique WITHIN a provider. `TAP_AUTH_OWNER_ROLE` is a global setting,
        # so a multi-provider install that enables it would otherwise let a second provider
        # issuing the same textual uid inherit the owner's role. That install does not have to
        # exist today for the contract to be wrong.
        #
        # Two conditions, and the second is the one that is easy to get wrong. REQUIRING ONLY
        # `owner_only` IS NOT ENOUGH: if two providers both declare it, the same uid at the
        # second one still matches. Demonstrated, not assumed — a probe with a second
        # owner_only provider carrying the owner's uid was granted `tap_admin` under the
        # owner_only-only check.
        #
        # So the grant also requires the provider TYPE that `instance_owner()` actually speaks
        # for. That id is a GitHub numeric id; it is meaningless at a Google or OIDC provider,
        # and matching it there is a coincidence rather than an identity. Type + owner_only
        # together mean: the same policy that ADMITTED this person as the owner, at the
        # provider whose id-space the owner id belongs to.
        config = get_provider_config(provider_id)
        if config is None or not bool(config.config.get("owner_only", False)):
            logger.warning(
                "[9d17] owner uid matched on provider=%s, which does not declare owner_only — refusing the grant",
                provider_id or "<none>",
            )
            return None
        if getattr(config, "type", "") != _OWNER_PROVIDER_TYPE:
            logger.warning(
                "[9d18] owner uid matched on provider=%s of type=%s, but the instance owner id "
                "belongs to %s — refusing the grant",
                provider_id or "<none>",
                getattr(config, "type", "") or "<none>",
                _OWNER_PROVIDER_TYPE,
            )
            return None

        if not is_login_grantable(role):
            logger.warning("[9d14] refusing non-human-grantable TAP_AUTH_OWNER_ROLE: role=%s", role)
            return None
        return role


class TapAccountAdapter(DefaultAccountAdapter):
    """Local-account adapter. Disables public self-signup — local users come
    from boot / createsuperuser, and human users otherwise come only from the
    IdP path (req-tap-auth-local, req-tap-auth-program-users human-introduction
    rule). Local password login itself remains available for dev/recovery."""

    def is_open_for_signup(self, request: HttpRequest) -> bool:
        return False

    def get_logout_redirect_url(self, request: HttpRequest) -> str:
        """Where logout lands: a ``saml`` provider's declared ``logout_redirect_url`` when the person signed in
        through it (req-tap-auth-saml-session-2), e.g. ``/teleport-logout`` to end the Teleport application
        session; otherwise allauth's own setting. allauth's logout view asks for this before it ends the
        session, so the session still names the provider."""
        provider_id = request.session.get(SAML_PROVIDER_SESSION_KEY) if hasattr(request, "session") else None
        if provider_id:
            config = get_provider_config(provider_id)
            target = config.config.get("logout_redirect_url") if config is not None else None
            # A path on this site only: "//host" and "/\\host" are protocol-relative elsewhere. The schema refuses
            # them, but TAP_AUTH_PROVIDERS from the environment skips the schema (AI review, PR# 2016 - tap).
            if isinstance(target, str) and target.startswith("/") and target[1:2] not in ("/", "\\"):
                return target
        return str(super().get_logout_redirect_url(request))

    def get_client_ip(self, request: HttpRequest) -> str:
        """The address allauth's rate limits key on: TAP's one client address (req-tap-serving-proxy-5).

        allauth's own reading believes ``X-Forwarded-For`` from any peer once a count is set; TAP's
        believes it only from a declared proxy, and raises ``PermissionDenied`` as allauth's does
        when no address can be known.
        """
        return client_ip(request)
