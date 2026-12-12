"""Acknowledging a vendor install's new id under an existing instance name (owner rulings IR5, ID6).

ID6 (a): a vendor install-id change under one ``instance_name`` is always refused. A legitimate change (a
reinstall that keeps the name) is acknowledged here, by a user holding ``cares.configure``: it records the
new id on the instance's ``instance_id_acknowledgement`` node, whose history keeps every acknowledgement,
and runs of the instance compare against it from then on. The write is a grid batch, labelled, under the
acknowledging user, which is its audit record.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast

from tap_auth.enforcement import requires_capability
from tap_grid.caller_context import CallerContext
from tap_grid.service_types import WriteOperation

CONFIGURE = "cares.configure"


class AcknowledgementRefused(ValueError):
    """The acknowledgement could not be written; the message says why."""


@requires_capability(CONFIGURE)
def acknowledge_instance_id(
    *,
    secret_kind: str,
    instance_name: str,
    vendor_id: str,
    reason: str,
    caller_context: CallerContext | None = None,
) -> Any:
    """Record ``vendor_id`` as the acknowledged id of ``(secret_kind, instance_name)``; return the node.

    The operator holds ``cares.configure`` (checked here), and ``grid.read`` and ``grid.write``: the
    instance's record is read, then written.

    Every argument is required and none may be blank: an acknowledgement says which instance, which id, and
    why. The kind must mark an instance name (``x-tap-instance``), so only an instance core checks can be
    acknowledged.
    """
    from tap_cares.instance_identity import fields_for
    from tap_cares.models import InstanceIdAcknowledgement
    from tap_grid.caller_context import get_caller_context
    from tap_grid.services import write_batch

    values = {"secret_kind": secret_kind, "instance_name": instance_name, "vendor_id": vendor_id, "reason": reason}
    blank = sorted(k for k, v in values.items() if not str(v or "").strip())
    if blank:
        raise AcknowledgementRefused(f"acknowledge_instance_id needs {', '.join(blank)}")
    if fields_for(secret_kind) is None:
        raise AcknowledgementRefused(
            f"secret kind {secret_kind!r} marks no x-tap-instance name, so core does not check its instances"
        )
    ctx = caller_context or get_caller_context() or CallerContext()
    user_id = getattr(ctx.user, "pk", None)
    if not isinstance(user_id, int) or isinstance(user_id, bool):
        raise AcknowledgementRefused("acknowledge_instance_id needs a named user")
    now = datetime.now(UTC)
    payload = {
        "acknowledged_id": vendor_id,
        "reason": reason,
        "acknowledged_by": user_id,
        "acknowledged_at": now.isoformat(),
    }
    from tap_auth.capabilities import READ_CAPABILITY, WRITE_CAPABILITY
    from tap_auth.enforcement import authorized

    with authorized(ctx, READ_CAPABILITY, operation="tap_cares.instance.acknowledge"):
        existing = cast(
            "InstanceIdAcknowledgement | None",
            InstanceIdAcknowledgement.objects.filter(secret_kind=secret_kind, instance_name=instance_name).first(),
        )
    if existing is None:
        op = WriteOperation(
            verb="create_node",
            type_slug="instance_id_acknowledgement",
            payload={
                "name": f"{secret_kind} instance {instance_name}",
                "description": "The install id runs of this instance compare against (owner ruling ID6).",
                "secret_kind": secret_kind,
                "instance_name": instance_name,
                **payload,
            },
        )
    else:
        op = WriteOperation(verb="patch_node", target=existing.entity_id, payload=payload)
    ctx = replace(
        ctx,
        batch_name=f"acknowledge instance id: {secret_kind} {instance_name}",
        batch_description=f"Acknowledged install id {vendor_id!r} for {secret_kind} instance {instance_name!r}: {reason}",
    )
    with authorized(ctx, WRITE_CAPABILITY, operation="tap_cares.instance.acknowledge"):
        result = write_batch([op], caller_context=ctx)  # TAP-AUTHZ-COV: cares.configure-gated above
    if not result.success:
        errors = [e.message for r in result.results for e in r.errors] + [
            e.message for e in getattr(result, "errors", None) or []
        ]
        raise AcknowledgementRefused("; ".join(errors) or "the acknowledgement was not written")
    with authorized(ctx, READ_CAPABILITY, operation="tap_cares.instance.acknowledge"):
        return InstanceIdAcknowledgement.objects.get(secret_kind=secret_kind, instance_name=instance_name)
