"""Instance identity across secret envelopes (owner ruling IR5, 2026-12-07; req-tap-cares-secrets-instance).

An operator names each vendor instance once, as ``instance_name`` in the secret envelope (IR1). Several
envelopes may name the same instance (one per account, told apart by their descriptions), so core makes
sure they describe the same instance:

- **Declaration.** A component's secret-kind data schema marks fields with ``"x-tap-instance"``:
  ``"name"`` (the instance's name), ``"address"`` (where it is reached: host, base_url, gateway; never
  identity, IR2) or ``"invariant"`` (a per-instance setting that must not vary, IR3). A kind marking any
  field marks exactly one ``"name"``; only top-level properties may be marked, and only properties the
  schema marks ``"x-tap-secret": false``, because these values are compared across envelopes and a
  comparison of secrets would tell which envelopes share one. Components declaring the same kind must
  mark it identically. A kind that marks nothing is not checked.
- **Agreement.** At run start, the run's envelope and every other loaded envelope of its kind with the
  same name must hold equal ``"address"`` and ``"invariant"`` values, compared exactly as JSON (no
  normalisation: a plugin that wants ``https://h`` and ``https://h/`` to match stores one form). A
  disagreement ends the run misconfigured before any batch, naming both envelopes and the fields.
- **Instance id.** ``confirm_instance(vendor_id)`` (on the collector and emitter contexts) compares the
  id the vendor reports for the instance with the last one recorded by any run of the instance, across
  every configuration naming it; a different id ends the run misconfigured, and another name reporting
  the same id is a warning on the run's report.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Final

ANNOTATION: Final[str] = "x-tap-instance"
NAME: Final[str] = "name"
ADDRESS: Final[str] = "address"
INVARIANT: Final[str] = "invariant"
ROLES: Final[frozenset[str]] = frozenset({NAME, ADDRESS, INVARIANT})

#: The reason a refusal names, leading its summary, so a run's report says which IR5 rule it broke.
CONFLICT_REASON: Final[str] = "instance_conflict"
ID_MISMATCH_REASON: Final[str] = "instance_id_mismatch"
DUPLICATE_ID_CODE: Final[str] = "INSTANCE_ID_SHARED"


class InstanceDeclarationError(ValueError):
    """A kind's ``x-tap-instance`` marks break a rule, or contradict another component's for the same kind."""


@dataclass(frozen=True)
class InstanceFields:
    """Which envelope fields of one kind name, address and pin its instance."""

    name: str
    address: tuple[str, ...]
    invariant: tuple[str, ...]

    @property
    def compared(self) -> tuple[str, ...]:
        """The fields envelopes of one instance must agree on."""
        return self.address + self.invariant


@dataclass(frozen=True)
class Conflict:
    """Two loaded envelopes that name one instance but disagree on fields that must agree."""

    kind: str
    instance_name: str
    first: str
    second: str
    fields: tuple[str, ...]


_lock = threading.Lock()
_declared: dict[str, InstanceFields | None] = {}


def _marks_below(node: Any, path: str) -> Iterator[str]:
    """Paths of ``x-tap-instance`` marks anywhere inside ``node``, whatever keyword holds them."""
    if isinstance(node, Mapping):
        for key, value in node.items():
            here = f"{path}.{key}"
            if isinstance(value, Mapping) and ANNOTATION in value:
                yield here
            yield from _marks_below(value, here)
    elif isinstance(node, list):
        for i, value in enumerate(node):
            if isinstance(value, Mapping) and ANNOTATION in value:
                yield f"{path}[{i}]"
            yield from _marks_below(value, f"{path}[{i}]")


def _nested_marks(schema: Mapping[str, Any]) -> Iterator[str]:
    """Paths of ``x-tap-instance`` marks below the top-level properties (under properties, items, allOf, …)."""
    for name, sub in (schema.get("properties") or {}).items():
        if isinstance(sub, Mapping):
            yield from _marks_below({k: v for k, v in sub.items() if k != ANNOTATION}, name)
    for key, value in schema.items():
        if key != "properties":
            if isinstance(value, Mapping) and ANNOTATION in value:
                yield key
            yield from _marks_below(value, key)


def instance_fields_of(schema: Mapping[str, Any] | None) -> InstanceFields | None:
    """The fields ``schema`` marks, or None when it marks none.

    Raises:
        InstanceDeclarationError: an unknown role, not exactly one name, a mark on a field the schema does
            not mark ``"x-tap-secret": false``, or a mark below the top level.
    """
    if not schema:
        return None
    properties = schema.get("properties") or {}
    marks: dict[str, str] = {}
    problems: list[str] = []
    for field, sub in properties.items():
        if not isinstance(sub, Mapping) or ANNOTATION not in sub:
            continue
        role = sub[ANNOTATION]
        if role not in ROLES:
            problems.append(f"{field}: {ANNOTATION} is {role!r}, not one of {sorted(ROLES)}")
            continue
        if sub.get("x-tap-secret") is not False:
            problems.append(
                f'{field}: {ANNOTATION} marks only a field the schema marks "x-tap-secret": false; these values '
                "are compared across envelopes"
            )
            continue
        marks[field] = role
    problems.extend(f"{path}: {ANNOTATION} is allowed on top-level properties only" for path in _nested_marks(schema))
    if not marks and not problems:
        return None
    names = sorted(f for f, r in marks.items() if r == NAME)
    if len(names) != 1:
        problems.append(f"exactly one field is marked {ANNOTATION}: {NAME!r}; found {names or 'none'}")
    if problems:
        raise InstanceDeclarationError("; ".join(problems))
    return InstanceFields(
        name=names[0],
        address=tuple(sorted(f for f, r in marks.items() if r == ADDRESS)),
        invariant=tuple(sorted(f for f, r in marks.items() if r == INVARIANT)),
    )


def declare_kind_instance(kind: str, schema: Mapping[str, Any] | None) -> None:
    """Record ``kind``'s instance fields from a component's data schema for it.

    ``None`` (no schema) says nothing and changes nothing. A kind declared again must be marked exactly as
    before, whichever component declares it.

    Raises:
        InstanceDeclarationError: the marks break a rule, or differ from the kind's earlier declaration.
    """
    if schema is None:
        return
    fields = instance_fields_of(schema)
    with _lock:
        if kind in _declared and _declared[kind] != fields:
            raise InstanceDeclarationError(
                f"secret kind {kind!r} is declared with different {ANNOTATION} marks by another component "
                f"({_declared[kind]} vs {fields}); every component declaring a kind marks it identically"
            )
        _declared[kind] = fields


def fields_for(kind: str) -> InstanceFields | None:
    """``kind``'s instance fields, or None when no declaration marks any."""
    with _lock:
        return _declared.get(kind)


def reset_for_tests(snapshot: dict[str, InstanceFields | None] | None = None) -> dict[str, InstanceFields | None]:
    """Replace the declarations (tests only); returns what was there."""
    with _lock:
        saved = dict(_declared)
        _declared.clear()
        _declared.update(snapshot or {})
        return saved


def instance_of(secret: Any) -> tuple[str, str] | None:
    """``(kind, instance_name)`` of a loaded envelope, or None when its kind marks no name or it states none."""
    fields = fields_for(secret.kind)
    if fields is None:
        return None
    name = dict(secret.data or {}).get(fields.name)
    return (secret.kind, str(name)) if isinstance(name, str) and name else None


def _loaded_envelopes() -> Iterator[Any]:
    from tap_cares.secrets.registry import secret_registry

    for by_key in secret_registry.all().values():
        yield from by_key.values()


_MISSING: Final[str] = "\x00missing"


def _as_json(data: Mapping[str, Any], field: str) -> str:
    """``data[field]`` as canonical JSON text, so ``true`` and ``1`` differ and a missing field is not ``null``."""
    import json

    if field not in data:
        return _MISSING
    return json.dumps(data[field], sort_keys=True, separators=(",", ":"))


def conflicts_with(secret: Any) -> list[Conflict]:
    """Loaded envelopes naming ``secret``'s instance that disagree with it on an address or invariant field."""
    instance = instance_of(secret)
    if instance is None:
        return []
    kind, name = instance
    fields = fields_for(kind)
    if fields is None:  # instance_of found a name, so the kind is marked; never a silent pass under -O
        return []
    mine = dict(secret.data or {})
    found: list[Conflict] = []
    for other in _loaded_envelopes():
        if other.ref == secret.ref or instance_of(other) != instance:
            continue
        theirs = dict(other.data or {})
        differing = tuple(f for f in fields.compared if _as_json(mine, f) != _as_json(theirs, f))
        if differing:
            found.append(Conflict(kind, name, secret.ref.qualified, other.ref.qualified, differing))
    return found


def all_conflicts() -> list[Conflict]:
    """Every disagreeing pair among loaded envelopes, each pair once (the readiness probe's view)."""
    seen: set[tuple[str, str]] = set()
    found: list[Conflict] = []
    for secret in _loaded_envelopes():
        for conflict in conflicts_with(secret):
            pair = tuple(sorted((conflict.first, conflict.second)))
            if pair in seen:
                continue
            seen.add(pair)  # type: ignore[arg-type]
            found.append(conflict)
    return found


def describe(conflict: Conflict) -> str:
    """One conflict, naming the envelopes and fields and never a value."""
    return (
        f"{CONFLICT_REASON}: envelopes {conflict.first} and {conflict.second} both name {conflict.kind} instance "
        f"{conflict.instance_name!r} but differ as written in {', '.join(conflict.fields)}; envelopes of one "
        "instance must agree on its address and per-instance settings (owner ruling IR5, "
        "req-tap-cares-secrets-instance)"
    )


# ---------------------------------------------------------------------------
# The vendor's id for an instance (confirm_instance)
# ---------------------------------------------------------------------------

MISCONFIGURED: Final[str] = "misconfigured"
AGREES: Final[str] = "agrees"
ACKNOWLEDGE_COMMAND: Final[str] = (
    "manage.py acknowledge_instance_id <secret_kind> <instance_name> --id <new id> --as <username> --reason <why>"
)
#: The pseudo-configuration an acknowledgement's id is reported under in a mismatch.
ACKNOWLEDGED: Final[str] = "acknowledgement"


class InstanceIdMismatchError(RuntimeError):
    """The vendor reports another id for this instance than its records hold (owner ruling ID6)."""

    failure_kind = MISCONFIGURED


@dataclass(frozen=True)
class InstanceIdCheck:
    """What the records say about a vendor id reported for ``(kind, name)`` by a run of one configuration."""

    #: The id this configuration's own latest complete run recorded, when it differs.
    own_previous: str | None
    #: ``(configuration id, id)`` for each other configuration whose latest record holds another id, and
    #: ``("acknowledgement", id)`` when an acknowledged id differs.
    reused_by: tuple[tuple[str, str], ...]
    #: Other instance names of the kind whose latest records hold this same id.
    shared_with: tuple[str, ...]


def run_envelope_instance(secret_ref: str) -> tuple[str, str]:
    """``(kind, instance_name)`` of a run's envelope.

    Raises:
        ValueError: the run names no envelope, or its kind marks no instance name, or it states none.
    """
    from tap_cares.secrets.models import SecretRef
    from tap_cares.secrets.registry import resolve_secret

    if not secret_ref:
        raise ValueError("confirm_instance needs a run whose configuration names an envelope")
    scope, key = secret_ref.split(":", 1)
    instance = instance_of(resolve_secret(SecretRef(scope=scope, key=key)))
    if instance is None:
        raise ValueError(
            f"confirm_instance: envelope {secret_ref}'s kind marks no {ANNOTATION}: {NAME!r} field, or the envelope "
            "states no instance name (owner ruling IR5)"
        )
    return instance


def _latest_per_configuration(kind: str) -> dict[str, tuple[str, str, Any]]:
    """Configuration id → (instance name, id, started_at) of its latest complete run of ``kind``.

    Across run types. The latest run is chosen before anything is compared, so a configuration whose
    instance or id has since changed counts only as it is now.
    """
    from tap_cares.models import CollectionJob, EmissionJob
    from tap_cares.runs import RunStatus

    rows: list[tuple[Any, Any, Any, Any, Any]] = []
    for model in (CollectionJob, EmissionJob):
        rows.extend(
            model.objects.filter(  # type: ignore[misc]  # django-stubs sees the BaseModel manager
                # A run that did its work: complete, and concluded complete or partial, never failed.
                status=RunStatus.COMPLETE.value,
                conclusion__in=("complete", "partial"),
                instance_kind=kind,
                instance_id__isnull=False,
            ).values_list("run_configuration_id", "instance_name", "instance_id", "finished_at", "started_at")
        )
    latest: dict[str, tuple[str, str, Any]] = {}
    for config_id, name, vendor_id, finished, started in sorted(rows, key=lambda r: r[3], reverse=True):
        # The third element is when the run started: its id was confirmed after that, so a run that
        # started before an acknowledgement predates it however late it finishes.
        latest.setdefault(str(config_id), (str(name), str(vendor_id), started or finished))
    return latest


def acknowledged(kind: str, name: str) -> tuple[str, Any] | None:
    """``(id, acknowledged_at)`` of the instance's acknowledgement, or None when it has none."""
    from tap_cares.models import InstanceIdAcknowledgement

    row = (
        InstanceIdAcknowledgement.objects.filter(secret_kind=kind, instance_name=name)  # type: ignore[misc]
        .values_list("acknowledged_id", "acknowledged_at")
        .first()
    )
    return (str(row[0]), row[1]) if row is not None else None


def check_instance_id(kind: str, name: str, vendor_id: str, configuration_id: Any) -> InstanceIdCheck:
    """Compare ``vendor_id`` with the instance's acknowledgement and every configuration's latest record.

    An acknowledgement (``manage.py acknowledge_instance_id``) is the baseline: records of runs that started
    before it no longer count, however late they finished, and its id must match.
    """
    mine = str(configuration_id)
    latest = _latest_per_configuration(kind)  # every configuration of the kind, its latest record each
    ack = acknowledged(kind, name)
    recorded = {cid: rec for cid, rec in latest.items() if rec[0] == name and (ack is None or rec[2] > ack[1])}
    own = recorded.get(mine)
    reused = [(cid, vid) for cid, (_n, vid, _f) in recorded.items() if cid != mine and vid != vendor_id]
    if ack is not None and ack[0] != vendor_id:
        reused.append((ACKNOWLEDGED, ack[0]))
    sharing = {cid: rec for cid, rec in latest.items() if rec[1] == vendor_id}
    return InstanceIdCheck(
        own_previous=own[1] if own is not None and own[1] != vendor_id else None,
        reused_by=tuple(sorted(reused)),
        shared_with=tuple(sorted({n for _cid, (n, _v, _f) in sharing.items() if n != name})),
    )


def outcome(check: InstanceIdCheck) -> str:
    """The one place a recorded-id difference becomes a run outcome (owner ruling ID6, option a).

    A vendor install-id change under one instance name is always refused, within a configuration and
    across them: ``misconfigured``. A legitimate change is acknowledged with ``ACKNOWLEDGE_COMMAND``.
    """
    if check.reused_by or check.own_previous is not None:
        return MISCONFIGURED
    return AGREES


def mismatch_message(kind: str, name: str, vendor_id: str, check: InstanceIdCheck) -> str:
    """The refusal's summary: the reason, what differs, and how to acknowledge a legitimate change."""
    held = [f"this configuration's last run recorded {check.own_previous!r}"] if check.own_previous else []
    held += [
        f"the acknowledged id is {vid!r}" if cid == ACKNOWLEDGED else f"configuration {cid} recorded {vid!r}"
        for cid, vid in check.reused_by
    ]
    return (
        f"misconfigured: {ID_MISMATCH_REASON}: {kind} instance {name!r} reports id {vendor_id!r}, but "
        f"{'; '.join(held)}. One instance_name names one install (owner rulings IR5, ID6). If the install "
        f"changed legitimately, acknowledge the new id: {ACKNOWLEDGE_COMMAND}"
    )


ACK_WRITE_CODE: Final[str] = "instance_acknowledgement_needs_configure"
ACK_WRITE_CAPABILITY: Final[str] = "cares.configure"


def check_acknowledgement_writes(touched: Any) -> list[Any]:
    """Batch check: any write of an ``instance_id_acknowledgement`` needs ``cares.configure``, by any path.

    The acknowledged id decides which install's data a name accepts, so a generic grid write (the service
    layer, GRIFT, the editor) must not move it without the capability the command requires
    (req-tap-cares-secrets-instance-8). Registered at app ready as ``tap_cares.instance_acknowledgement``.
    """
    from tap_auth import policy
    from tap_cares.models import InstanceIdAcknowledgement
    from tap_grid.batch_consistency import ConsistencyFailure
    from tap_grid.caller_context import get_caller_context

    written = set(touched.written_ids)
    if not written:
        return []
    ids = sorted(
        InstanceIdAcknowledgement.all_objects.filter(entity_id__in=written).values_list(
            "entity_id", flat=True
        )
    )
    if not ids or policy.can(get_caller_context(), ACK_WRITE_CAPABILITY):
        return []
    return [
        ConsistencyFailure(
            entity_id,
            ACK_WRITE_CODE,
            f"instance id acknowledgement {entity_id} can be written only by an actor holding {ACK_WRITE_CAPABILITY} "
            "(manage.py acknowledge_instance_id; req-tap-cares-secrets-instance-8)",
        )
        for entity_id in ids
    ]
