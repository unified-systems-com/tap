"""Signal handlers that keep ``IdpGroupGrant`` provenance true (req-tap-auth-idp-groups).

A provenance row says "the IdP mapping holds this membership". When the membership itself
is removed by any route (an administrator, a script, the reconcile), the row must go with it:
otherwise a role the administrator later restores by hand would still look IdP-granted, and
the next login that no longer indicates it would remove a manual grant.

It also holds the login handler that gives a signed-in session back its normal length after a
passkey challenge shortened it (req-tap-auth-passkey-webauthn-16).
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model, user_logged_in
from django.contrib.auth.models import Group
from django.db.models.signals import m2m_changed
from django.dispatch import receiver

from tap_auth.models import IdpGroupGrant
from tap_auth.passkey import challenge

_Membership = get_user_model().groups.through


@receiver(m2m_changed, sender=_Membership, dispatch_uid="tap_auth.idp_group_grant.membership_removed")
def drop_provenance_with_membership(
    sender: Any, instance: Any, action: str, reverse: bool, model: Any, pk_set: set[int] | None, **_: Any
) -> None:
    """Delete the provenance rows of memberships that were just removed."""
    if action == "post_remove" and pk_set:
        if reverse:  # group.user_set.remove(users)
            IdpGroupGrant.objects.filter(group=instance, user_id__in=pk_set).delete()
        else:  # user.groups.remove(groups)
            IdpGroupGrant.objects.filter(user=instance, group_id__in=pk_set).delete()
    elif action == "pre_clear":
        if reverse and isinstance(instance, Group):
            IdpGroupGrant.objects.filter(group=instance).delete()
        elif not reverse:
            IdpGroupGrant.objects.filter(user=instance).delete()


@receiver(user_logged_in, dispatch_uid="tap_auth.passkey.restore_session_length")
def restore_session_length_on_login(sender: Any, request: Any, user: Any, **_: Any) -> None:
    """Give a signed-in session back its normal length (req-tap-auth-passkey-webauthn-16).

    Passkey login options shorten an anonymous challenge-only session to the challenge's lifetime,
    and ``auth.login`` carries that expiry into the new session key. Any login path counts, not only
    the passkey one: a visitor who asked for passkey options and then signed in another way would
    otherwise be signed out when the challenge expired.
    """
    challenge.restore_session_length(getattr(request, "session", None))
