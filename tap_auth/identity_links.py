"""Linking an upstream identity to a TAP user, and unlinking it (owner ruling Q181c).

One service for both kinds of upstream identity that sign people in only through an explicit link:
an ``auth.idp_jwt`` issuer (``spec-tap-auth-agent-oauth-v0.md``, ``req-tap-auth-idp-jwt-4``) and a ``saml``
provider (``spec-tap-auth-saml-v0.md``, ``req-tap-auth-saml-identity-3``). The caller acts as a named
administrator holding ``auth.manage_users``; every link and unlink writes one audit record naming that
administrator and the reason. ``manage.py link_external_identity`` and ``unlink_external_identity`` wrap it.

A ``saml`` link is bound to the provider's current IdP entity ID and subject attribute; an ``idp_jwt`` link
lives under the issuer's ``link_provider_id`` (id plus a digest of its URL and user claim). Unlinking a
``saml`` subject also ends that user's sessions that signed in through the provider; an ``idp_jwt`` caller
has no session, since every call carries its own token.

Each provider type declares its link contract (``CONTRACTS``, owner rulings Q182 and Q184): where the subject
comes from, what a link is bound to, and whether an email may join it. A type with no contract is never linked
or joined. Email auto-join (``auto_join_by_email``, Q216) writes the same audited link a person would, once;
after that the link alone signs the subject in, and a link row in any state blocks another join.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from django.db import transaction

logger = logging.getLogger(__name__)

CAP_MANAGE_USERS = "auth.manage_users"


class LinkError(Exception):
    """A link or unlink that cannot be done as asked. The message names no subject value."""


@dataclass(frozen=True)
class LinkContract:
    """What one provider type's links are (owner ruling Q182; spec-tap-auth-saml-v0, req-tap-auth-saml-identity-9)."""

    #: Where the subject is read from.
    subject_source: str
    #: What a link row is bound to besides the provider id and subject.
    bound_to: tuple[str, ...]
    #: Whether an email may join a subject with no link: only through the type's stated ``email_match``.
    email_auto_join: bool
    #: How a person with no link gets in otherwise.
    sign_up: str


#: Every provider type's contract. ``openid_connect`` and ``github_oauth`` declare their behaviour today
#: (Q184a): allauth's own account rows, no email auto-join, sign-up only through ``auto_provision``. They have
#: no ``ExternalIdentity`` link command. ``saml`` and ``idp_jwt`` link only through this service (Q216).
CONTRACTS: dict[str, LinkContract] = {
    "saml": LinkContract(
        "subject_attribute", ("idp_entity_id", "subject_attribute"), True, "none: a link or email_match"
    ),
    "idp_jwt": LinkContract("user_claim", ("issuer", "user_claim"), True, "none: a link or email_match"),
    "openid_connect": LinkContract("sub", (), False, "auto_provision"),
    "github_oauth": LinkContract("numeric user id", (), False, "auto_provision"),
}

#: The types this service links, unlinks and joins.
LINKED_TYPES: frozenset[str] = frozenset({"saml", "idp_jwt"})


def contract_for(kind: str) -> LinkContract:
    """The contract of provider type ``kind``; refused when it declares none."""
    contract = CONTRACTS.get(kind)
    if contract is None:
        raise LinkError(f"provider type {kind!r} declares no link contract, so it cannot be linked")
    return contract


@dataclass(frozen=True)
class LinkTarget:
    """Where a provider id's links live."""

    kind: str  # "idp_jwt" or "saml"
    provider_id: str  # the configured id, as the operator typed it
    link_provider_id: str  # ExternalIdentity.provider_id
    idp_entity_id: str
    subject_attribute: str


def resolve_provider(provider_id: str) -> LinkTarget:
    """The link target for ``provider_id``: an ``auth.idp_jwt`` issuer or a ``saml`` provider, exactly one."""
    from tap_auth.idp_jwt import issuers, link_provider_id
    from tap_auth.providers import get_provider_config

    issuer = next((entry for entry in issuers() if entry.id == provider_id), None)
    config = get_provider_config(provider_id)
    saml = config if config is not None and config.type == "saml" else None
    if issuer is not None and saml is not None:
        raise LinkError(f"{provider_id!r} names both an auth.idp_jwt issuer and a saml provider; rename one")
    if issuer is not None:
        contract_for("idp_jwt")
        return LinkTarget("idp_jwt", provider_id, link_provider_id(issuer), "", "")
    if saml is not None:
        contract_for("saml")
        return LinkTarget(
            "saml",
            provider_id,
            provider_id,
            str(saml.config["idp_entity_id"]),
            str(saml.config["subject_attribute"]),
        )
    raise LinkError(f"{provider_id!r} is neither an auth.idp_jwt issuer nor a saml provider on this install")


def _authorize(actor: Any, operation: str) -> None:
    from tap_auth.policy import authorize
    from tap_grid.caller_context import CallerContext

    authorize(CallerContext(user=actor, scope_ceiling=None), CAP_MANAGE_USERS, operation=operation)


def link_identity(actor: Any, *, provider_id: str, subject: str, user_id: int, reason: str) -> Any:
    """Link ``subject`` under ``provider_id`` to the active TAP user ``user_id``; return the link row."""
    from django.contrib.auth import get_user_model

    from tap_auth.models import ExternalIdentity, ExternalIdentityStatus

    _authorize(actor, "identity.link")
    if not subject or subject != subject.strip():
        raise LinkError("the subject must be the claim or attribute value exactly, with no surrounding spaces")
    if not reason.strip():
        raise LinkError("a reason is required")
    target = resolve_provider(provider_id)
    user = get_user_model().objects.filter(pk=user_id, is_active=True).first()
    if user is None:
        raise LinkError(f"no active TAP user with id {user_id}; linking never creates one")
    with transaction.atomic():
        link = (
            ExternalIdentity.objects.select_for_update()
            .filter(provider_id=target.link_provider_id, subject=subject)
            .first()
        )
        if link is not None and link.provider_type != target.kind:
            raise LinkError(f"this subject belongs to a {link.provider_type!r} provider, not {target.kind!r}")
        if link is not None and link.user_id != user.pk and link.status == ExternalIdentityStatus.ACTIVE:
            raise LinkError("this subject is linked to another user; unlink it first")
        if (
            link is not None
            and link.status == ExternalIdentityStatus.ACTIVE
            and (link.idp_entity_id, link.subject_attribute) != (target.idp_entity_id, target.subject_attribute)
        ):
            # A link under another IdP or attribute is not replaced in place (req-tap-auth-saml-identity-6): the
            # unlink is the revocation event, then this command relinks (AI review, PR# 2017 - tap).
            raise LinkError("this subject is linked under another IdP entity ID or subject attribute; unlink it first")
        if link is None:
            link = ExternalIdentity.objects.create(
                provider_id=target.link_provider_id,
                provider_type=target.kind,
                subject=subject,
                user=user,
                idp_entity_id=target.idp_entity_id,
                subject_attribute=target.subject_attribute,
            )
        else:
            if link.status != ExternalIdentityStatus.ACTIVE:
                end_sessions_bound_to(link.pk)
            link.user = user
            link.status = ExternalIdentityStatus.ACTIVE
            link.idp_entity_id, link.subject_attribute = target.idp_entity_id, target.subject_attribute
            link.save(update_fields=["user", "status", "idp_entity_id", "subject_attribute", "last_seen"])
    logger.warning(
        "[e3a1] identity linked: kind=%s provider=%s user=%s actor=%s reason=%r",
        target.kind,
        provider_id,
        user.pk,
        actor.get_username(),
        reason,
    )
    return link


def end_sessions_bound_to(link_pk: int) -> int:
    """Delete every session that signed in through link ``link_pk`` (req-tap-auth-saml-session-4).

    Called before a deactivated link is made active again. A sign-in in flight during the unlink can save its
    session after the unlink's own scan; the middleware ends it on its next request while the link is off, but
    a relink first would make it valid again (AI review, PR# 2016 - tap). By the time of any relink that session
    is saved, so this scan ends it. Returns how many it ended.
    """
    from django.contrib.sessions.models import Session
    from django.utils import timezone

    from tap_auth.adapter import SAML_LINK_SESSION_KEY

    ended = 0
    for session in Session.objects.filter(expire_date__gte=timezone.now()):
        if session.get_decoded().get(SAML_LINK_SESSION_KEY) == link_pk:
            session.delete()
            ended += 1
    return ended


def unlink_identity(actor: Any, *, provider_id: str, subject: str, reason: str) -> int:
    """Deactivate ``subject``'s link under ``provider_id``; for ``saml``, end the user's sessions from it.

    Returns the number of sessions ended."""
    from django.contrib.auth import SESSION_KEY
    from django.contrib.sessions.models import Session
    from django.utils import timezone

    from tap_auth.adapter import SAML_PROVIDER_SESSION_KEY
    from tap_auth.models import ExternalIdentity, ExternalIdentityStatus

    _authorize(actor, "identity.unlink")
    if not reason.strip():
        raise LinkError("a reason is required")
    target = resolve_provider(provider_id)
    with transaction.atomic():
        link = (
            ExternalIdentity.objects.select_for_update()
            .filter(provider_id=target.link_provider_id, subject=subject, provider_type=target.kind)
            .select_related("user")
            .first()
        )
        if link is None or link.status != ExternalIdentityStatus.ACTIVE:
            raise LinkError("this subject is not linked")
        link.status = ExternalIdentityStatus.DEACTIVATED
        link.save(update_fields=["status", "last_seen"])
    ended = 0
    if target.kind == "saml":
        user_key = str(link.user.pk)
        for session in Session.objects.filter(expire_date__gte=timezone.now()):
            data = session.get_decoded()
            if data.get(SESSION_KEY) == user_key and data.get(SAML_PROVIDER_SESSION_KEY) == provider_id:
                session.delete()
                ended += 1
    logger.warning(
        "[e3a2] identity unlinked: kind=%s provider=%s user=%s actor=%s sessions_ended=%d reason=%r",
        target.kind,
        provider_id,
        link.user.pk,
        actor.get_username(),
        ended,
        reason,
    )
    return ended


def auto_join_by_email(target: LinkTarget, *, subject: str, user: Any) -> Any | None:
    """Write the link an email match earned, once (owner ruling Q216b); ``None`` when one may not be written.

    The caller has already matched ``user`` under the provider's stated ``email_match``. This writes an active
    ``ExternalIdentity`` row for ``subject`` under ``target`` and audits it like a manual link (``[e3a3]``,
    reason ``email_match``). Any existing row for the subject, in any state or binding, blocks it: an unlinked
    subject is never re-joined, and an older binding is the operator's to clear. A concurrent join of the
    same subject loses to the first one and gets ``None``.
    """
    from django.db import IntegrityError

    from tap_auth.models import ExternalIdentity

    contract = contract_for(target.kind)
    if not contract.email_auto_join or target.kind not in LINKED_TYPES:
        raise LinkError(f"provider type {target.kind!r} does not join by email")
    if not user.is_active:
        return None
    try:
        with transaction.atomic():
            if (
                ExternalIdentity.objects.select_for_update()
                .filter(provider_id=target.link_provider_id, subject=subject)
                .exists()
            ):
                return None
            link = ExternalIdentity.objects.create(
                provider_id=target.link_provider_id,
                provider_type=target.kind,
                subject=subject,
                user=user,
                idp_entity_id=target.idp_entity_id,
                subject_attribute=target.subject_attribute,
            )
    except IntegrityError:
        return None
    logger.warning(
        "[e3a3] identity linked by email match: kind=%s provider=%s user=%s actor=%s reason=%r",
        target.kind,
        target.provider_id,
        user.pk,
        f"{target.provider_id}.email_match",
        "email_match",
    )
    return link


def user_for_email(raw: Any, *, allowed_domains: frozenset[str], allowed_emails: frozenset[str]) -> Any | None:
    """The one existing active user with email ``raw``, inside the allow-lists; ``None`` otherwise.

    The shared email rule of every type that may join by email (Q166b, Q216a): the domain must be in
    ``allowed_domains`` and, when ``allowed_emails`` is non-empty, the address on it. Email is not unique in
    TAP, so two active users with it are refused rather than one picked. Nothing is created.
    """
    from django.contrib.auth import get_user_model

    if not isinstance(raw, str):
        return None
    email = raw.strip().lower()
    local, sep, domain = email.rpartition("@")
    if not sep or not local or domain not in allowed_domains:
        return None
    if allowed_emails and email not in allowed_emails:
        return None
    users = list(get_user_model().objects.filter(email__iexact=email, is_active=True)[:2])
    return users[0] if len(users) == 1 else None
