"""Shared rules for dropping ``IdpGroupGrant`` provenance (req-tap-auth-idp-groups).

The login adapter (a mapping that stopped indicating a role, or a refused returning user)
and the boot sweep (a provider removed, or a role no longer anywhere in its mapping) apply
the same rule, so it lives in one place.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from django.contrib.auth import get_user_model
from django.db import transaction

from tap_auth.models import IdpGroupGrant

KEPT_DECLARED = "kept_declared"
KEPT_OTHER_PROVIDER = "kept_other_provider"
REVOKED = "revoked"


@contextmanager
def user_grants_locked(user: Any) -> Iterator[None]:
    """One transaction holding the user's row lock, so two providers' callbacks (or a
    callback and the boot sweep) cannot interleave the provenance and membership writes."""
    with transaction.atomic():
        list(get_user_model().objects.select_for_update().filter(pk=user.pk).values_list("pk", flat=True))
        yield


def drop_grant(grant: IdpGroupGrant, *, declared: set[str]) -> str:
    """Delete one provenance row and decide the membership it recorded.

    - The role is declared for the user by configuration: the membership stays.
    - Another provider's row still records it: the membership stays.
    - Otherwise the membership is removed.
    Call inside ``user_grants_locked``."""
    user, group = grant.user, grant.group
    grant.delete()
    if group.name in declared:
        return KEPT_DECLARED
    if IdpGroupGrant.objects.filter(user=user, group=group).exists():
        return KEPT_OTHER_PROVIDER
    user.groups.remove(group)
    return REVOKED
