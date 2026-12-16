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
        return LinkTarget("idp_jwt", provider_id, link_provider_id(issuer), "", "")
    if saml is not None:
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
