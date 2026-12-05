"""Central authorization policy (req-tap-auth-policy).

`authorize()` is the single gate: one capability per call, returns None on allow,
raises a typed `tap_auth.errors` exception on denial. `can()` is its
non-raising twin for non-enforcement checks (hiding a UI control), and never
records a decision so it cannot stand in for the enforcing gate at a boundary.

Two deliberate design points:

1. **`is_superuser` is NOT a TAP-service bypass** (req-tap-auth-policy-5). The
   capability check evaluates explicit group→permission membership and never
   calls Django's `user.has_perm()` (which returns True for any superuser).
   Django admin keeps its superuser floor; the TAP service boundary does not.

2. **Stateless backstop — no decision ledger.** The on-by-default enforcement
   backstops (write-commit / read-dispatch) re-check the actor's capability
   directly via `can(actor, needed_cap)`. In capability-only v1, "did we
   authorize this operation?" and "does the actor hold the capability?" are the
   same question, so there is no contextvar ledger to leak across requests or
   threads (req-tap-auth-policy-8).

3. **Restrictions come from their own scope** (req-tap-cares-receiver-actor). Inside a
   request through a receiver, the gate binds the request-restriction scope
   (`tap_auth.restriction`), and every check applies the receiver ceiling from it; under
   core's bookkeeping marker, a receiver's actor may use `cares.record_receptions` alone.
   Neither is read from the passed `CallerContext`, which helpers rebuild. With neither
   bound, evaluation is exactly the named actor's capability check.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType

from tap_auth import capabilities as caps
from tap_auth import restriction
from tap_auth.errors import (
    AuthzError,
    CapabilityDenied,
    InactiveActor,
    MissingActor,
    UnknownCapability,
)
from tap_auth.models import Capability

if TYPE_CHECKING:
    from tap_grid.caller_context import CallerContext

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


def _has_capability(user: Any, capability: str) -> bool:
    """True iff `user` holds `capability` via group membership — ignoring superuser.

    Evaluated as an explicit Permission ⋈ Group ⋈ User query, so `is_superuser`
    grants nothing here (req-tap-auth-policy-5). v1 is group-only; direct
    per-user grants are intentionally not part of the TAP path.
    """
    content_type = ContentType.objects.get_for_model(Capability)
    return Permission.objects.filter(
        content_type=content_type,
        codename=caps.codename_for(capability),
        group__user=user,
    ).exists()


def is_actor_active(user: Any) -> bool:
    """Single definition of an *active* actor: enabled AND not deactivated.

    `is_active=True AND deactivated_at IS NULL`. Centralized so the three places
    that ask "is this actor usable?" — `_evaluate` here, `get_builtin_actor`
    (runtime resolution), and `_ensure_program_actor` (sync repair, which clears
    `deactivated_at`) — cannot drift into a state where a lookup hands back an
    actor that policy then denies (the zombie built-in; doc-auth-per-app-standards
    "one definition of active").
    """
    return bool(getattr(user, "is_active", False)) and getattr(user, "deactivated_at", None) is None


def _evaluate(caller_context: CallerContext | None, capability: str) -> None:
    """Raise a typed AuthzError if the capability is not granted; else return None.

    Does not log — shared by the raising `authorize()` and the silent `can()`.

    With neither the request-restriction scope nor the bookkeeping marker bound
    (`tap_auth.restriction`), this is the named actor's present capability and nothing else.
    With the marker naming the actor, it is `cares.record_receptions` alone; with the scope
    bound, it is the whole receiver ceiling (`_evaluate_restricted`). Both are read from their
    own context variables, never from ``caller_context``, so a rebuilt or explicit context
    cannot drop them (req-tap-cares-receiver-actor).
    """
    if caps.get_capability(capability) is None:
        raise UnknownCapability(f"unknown capability: {capability!r}")

    user = caller_context.user if caller_context is not None else None
    if user is None:
        raise MissingActor(f"no named actor for capability {capability!r}")

    if not is_actor_active(user):
        raise InactiveActor(f"actor {getattr(user, 'username', '?')!r} is inactive")

    marker = restriction.bookkeeping_for(user)
    if marker is not None:
        _evaluate_bookkeeping(marker, user, capability)
        return

    bound = restriction.current_restriction()
    if bound is not None:
        _evaluate_restricted(bound, user, capability)
        return

    if not _has_capability(user, capability):
        raise CapabilityDenied(f"actor lacks capability {capability!r}")


def _evaluate_bookkeeping(marker: restriction.BookkeepingMarker, user: Any, capability: str) -> None:
    """The bookkeeping path: the receiver's actor may use `cares.record_receptions` and nothing else.

    The bookkeeping path's policy rule (req-tap-cares-receiver-actor): under the marker for
    receiver A, A's actor is refused every capability but `cares.record_receptions`, and even
    that inside a request through another receiver. The own-rows half is the write
    backstop's (`tap_grid.write_guard`).

    The ceiling does not apply here: this is core's own bookkeeping, the one narrow exception
    the spec names, and it reaches only that receiver's own rows (the write backstop).
    """
    if capability != caps.RECORD_RECEPTIONS_CAPABILITY:
        raise CapabilityDenied(
            f"on the bookkeeping path for receiver {marker.receiver!r} the receiver actor may use only "
            f"{caps.RECORD_RECEPTIONS_CAPABILITY!r}, not {capability!r}",
            reason="bookkeeping_only",
        )
    bound = restriction.current_restriction()
    if bound is not None and bound.receiver != marker.receiver:
        raise CapabilityDenied(
            f"bookkeeping marker names receiver {marker.receiver!r} inside a request through {bound.receiver!r}",
            reason="bookkeeping_other_receiver",
        )
    if not _has_capability(user, capability):
        raise CapabilityDenied(f"actor lacks capability {capability!r}")


def _evaluate_restricted(bound: restriction.RequestRestriction, user: Any, capability: str) -> None:
    """The receiver ceiling: every leg of the intersection must allow ``capability``.

    TAP-IMPLEMENTS: req-tap-cares-receiver-actor@26cfe7ce32c1/b93126cfad51 (enforcement) — the
        ceiling, applied in policy so `authorize`, `can` and both backstops inherit it: every
        leg is read from the request-restriction scope, never from the passed context, so an
        explicit, rebuilt or `acting_as` context narrows and never widens; the caller's, the
        delegator's and the role's present capabilities are read live on every check.

    The two set legs (scopes, bound role) cost nothing and are checked first. The four live
    legs (the named actor, the original caller, the delegator, the role's present grant) are
    one query; a leg that names the same user as another is asked once.
    """
    if bound.scopes is not None and capability not in bound.scopes:
        raise CapabilityDenied(
            f"insufficient_scope: the token's scopes omit {capability!r}",
            reason="insufficient_scope",
        )
    if capability not in bound.role_bound:
        raise CapabilityDenied(
            f"receiver {bound.receiver!r}: role {bound.role!r} as activated does not grant {capability!r}",
            reason="receiver_ceiling",
        )

    legs: list[tuple[str, Any]] = [("actor", user), ("caller", bound.caller)]
    if bound.delegator is not None:
        legs.append(("delegator", bound.delegator))
    held = _present_holders(capability, legs, bound.role)

    if not held["actor"]:
        raise CapabilityDenied(f"actor lacks capability {capability!r}")
    if not held["caller"]:
        raise CapabilityDenied(
            f"the authenticated caller {getattr(bound.caller, 'username', '?')!r} lacks capability {capability!r}",
            reason="caller_lacks_capability",
        )
    if bound.delegator is not None and not held["delegator"]:
        raise CapabilityDenied(
            f"the delegator {getattr(bound.delegator, 'username', '?')!r} lacks capability {capability!r}",
            reason="delegator_lacks_capability",
        )
    if not held["role"]:
        raise CapabilityDenied(
            f"receiver {bound.receiver!r}: role {bound.role!r} no longer grants {capability!r}",
            reason="receiver_ceiling",
        )


def _present_holders(capability: str, legs: list[tuple[str, Any]], role: str) -> dict[str, bool]:
    """Whether each user in ``legs``, and the group ``role``, holds ``capability`` now.

    One query: the capability's permission row, annotated with one EXISTS per distinct user
    (active, not deactivated, and a member of a group holding it; superuser grants nothing,
    req-tap-auth-policy-5) and one for the role's group. A missing permission row (a
    capability `sync_capabilities` has not written) holds for no one.
    """
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group
    from django.db.models import Exists, OuterRef

    user_model = get_user_model()
    annotations: dict[str, Exists] = {}
    leg_alias: dict[str, str] = {}
    by_pk: dict[Any, str] = {}
    for leg, leg_user in legs:
        # An unsaved user (no pk) matches no row, so it holds nothing.
        pk: Any = getattr(leg_user, "pk", None)
        if pk in by_pk:
            leg_alias[leg] = by_pk[pk]
            continue
        alias = f"held_{leg}"
        by_pk[pk] = alias
        leg_alias[leg] = alias
        annotations[alias] = Exists(
            user_model.objects.filter(
                pk=pk,
                is_active=True,
                deactivated_at__isnull=True,
                groups__permissions=OuterRef("pk"),
            )
        )
    annotations["held_role"] = Exists(Group.objects.filter(name=role, permissions=OuterRef("pk")))
    leg_alias["role"] = "held_role"

    content_type = ContentType.objects.get_for_model(Capability)
    # order_by() clears Permission's default ordering, which would join content types to sort
    # the one row this can return.
    rows = list(
        Permission.objects.filter(content_type=content_type, codename=caps.codename_for(capability))
        .order_by()
        .annotate(**annotations)
        .values(*annotations)[:1]
    )
    row = rows[0] if rows else None
    if row is None:
        return dict.fromkeys(leg_alias, False)
    return {leg: bool(row[alias]) for leg, alias in leg_alias.items()}


def authorize(
    caller_context: CallerContext | None,
    capability: str,
    *,
    operation: str = "",
    resource_type: str = "",
    resource: Any = None,
) -> None:
    """Authorize one capability for the caller. Returns None on allow; raises a
    typed `tap_auth.errors` exception on denial/error.

    The backstop is stateless (req-tap-auth-policy-8): a successful authorize
    records nothing. On denial, emits a structured security log.
    """
    try:
        _evaluate(caller_context, capability)
    except AuthzError as exc:
        _log_denial(caller_context, capability, operation, resource_type, resource, exc.reason)
        raise


def can(
    caller_context: CallerContext | None,
    capability: str,
) -> bool:
    """Non-raising predicate twin of `authorize()` — same evaluation, returns a
    bool instead of raising.

    For non-enforcement uses (hiding a UI control, branching) and for the
    structural backstops, which re-check the actor's capability directly
    (req-tap-auth-policy-8). Not a substitute for `authorize()` at a primary
    mutation/read gate: `authorize()` raises a typed denial and emits the security
    log; `can()` is silent.
    """
    try:
        _evaluate(caller_context, capability)
    except AuthzError:
        return False
    return True


def _log_denial(
    caller_context: CallerContext | None,
    capability: str,
    operation: str,
    resource_type: str,
    resource: Any,
    reason: str,
) -> None:
    """Emit a structured security log for an authorization denial (req-tap-auth-policy-4)."""
    user = caller_context.user if caller_context is not None else None
    message_data = {
        "actor": getattr(user, "username", None),
        "actor_kind": getattr(user, "user_kind", None),
        "capability": capability,
        "operation": operation,
        "resource_type": resource_type,
        "resource": str(resource) if resource is not None else None,
        "reason": reason,
    }
    # Inside a request through a receiver, the denial names who the request was for, from the
    # request-restriction scope (req-tap-auth-logging). Absent otherwise, so an unbound denial
    # logs exactly what it always has.
    bound = restriction.current_restriction()
    if bound is not None:
        message_data["receiver"] = bound.receiver
        message_data["caller"] = getattr(bound.caller, "username", None)
        message_data["delegator"] = getattr(bound.delegator, "username", None)
        message_data["client"] = bound.client
    logger.warning(
        "[e5d9] authz denied: reason=%s capability=%s actor=%s operation=%s",
        reason,
        capability,
        message_data["actor"],
        operation,
        extra={"message_data": message_data},
    )
