"""A run configuration's dimension stamp (req-tap-cares-runconfig-stamp-dimensions).

`RunConfiguration.stamp_dimensions` is a map of dimension to value that core sets on every node and
edge the configuration's runs write. This module is the one place the stored field is judged and
turned into what a run carries:

- :func:`stamp_problems` says why a stored value is not a stamp, one message per member, for the
  batch-close check every write path passes (`tap_cares.run_configuration_consistency`);
- :func:`resolved_stamp` is the stamp a run's write scope carries, keyed by dimension id, which the
  GRIFT importer applies (req-grid-import-grift-run-stamp).

An absent field, `None` or `{}` stamps nothing on every path. Values are fixed text: nothing in one
is expanded.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

FIELD = "stamp_dimensions"

#: Names only the grid writes: every `tap.*` dimension, `tap.time` included.
RESERVED_PREFIX = "tap."

#: The component kinds whose runs write grid data through a GRIFT document. A configuration of any
#: other kind (an emitter, a workflow) is refused a non-empty stamp: it would never be applied
#: (req-tap-cares-runconfig-stamp-dimensions-9).
STAMPING_KINDS = frozenset({"collector", "action", "receiver"})


def is_empty(raw: Any) -> bool:
    """True for a field that stamps nothing: absent, `None` or `{}`."""
    return raw is None or (isinstance(raw, Mapping) and not raw)


def _resolve(raw: Mapping[str, Any]) -> tuple[dict[str, tuple[str, str]], list[str]]:
    """Each sound member as dimension id -> (the member as written, its value), and every problem."""
    from tap_grid.dimension_names import AmbiguousDimension, UnknownDimension, declared

    resolved: dict[str, tuple[str, str]] = {}
    problems: list[str] = []
    for member, value in raw.items():
        if not isinstance(member, str) or not member:
            problems.append(f"member {member!r} is not a dimension name or id")
            continue
        if not isinstance(value, str) or not value:
            problems.append(f"member {member!r} needs a non-empty string value, got {value!r}")
            continue
        try:
            found = declared(member)
        except (UnknownDimension, AmbiguousDimension) as exc:
            problems.append(f"member {member!r} does not resolve to one dimension: {exc}")
            continue
        if found.name.startswith(RESERVED_PREFIX):
            problems.append(f"member {member!r} names {found.name!r}, a key only the grid writes")
            continue
        if not found.accepts(value):
            problems.append(
                f"member {member!r}: {value!r} is not an allowed value of the bounded dimension {found.name!r} "
                f"({list(found.values or ())})"
            )
            continue
        earlier = resolved.get(found.id)
        if earlier is not None and earlier[1] != value:
            problems.append(
                f"members {earlier[0]!r} and {member!r} both name the dimension {found.name!r}, with the values "
                f"{earlier[1]!r} and {value!r}"
            )
            continue
        # Two members that name one dimension with one value are one stamp entry.
        resolved.setdefault(found.id, (member, value))
    return resolved, problems


def stamp_problems(raw: Any) -> list[str]:
    """Why a stored `stamp_dimensions` is not a stamp; empty when it is one, or stamps nothing.

    TAP-IMPLEMENTS: req-tap-cares-runconfig-stamp-dimensions@69950befd0c5/1c8afe4a1c38 (enforcement) — each member resolves
        to one dimension that is not the grid's own, carries a non-empty string the dimension
        accepts, and collides with no other member.
    """
    if is_empty(raw):
        return []
    if not isinstance(raw, Mapping):
        return [f"{FIELD} is an object of dimension to value, got {type(raw).__name__}"]
    return _resolve(raw)[1]


def resolved_stamp(raw: Any) -> dict[str, str]:
    """The stamp a run carries: dimension id -> value. Empty when the field stamps nothing.

    Raises:
        ValueError: The stored value is not a stamp. A configuration is validated when it is
            saved, so this is a dimension retired or renamed since; the run is refused before it
            writes anything, naming every member at fault.
    """
    if is_empty(raw):
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError(f"{FIELD} is an object of dimension to value, got {type(raw).__name__}")
    resolved, problems = _resolve(raw)
    if problems:
        raise ValueError(f"{FIELD} is not a valid stamp: " + "; ".join(problems))
    return {dimension_id: value for dimension_id, (_member, value) in resolved.items()}


def scope_stamp(config: Any) -> dict[str, dict[str, str]]:
    """The two stamp arguments of a run's write scope, from the config the run was given.

    `stamp` is the pinned revision's stamp and `stamp_dropped` the keys its previous revision
    stamped and this one does not. Spread into the entry to the run's write scope by every CARES caller that
    states the stamp, so each states the same two values.
    """
    stamp = dict(getattr(config, "stamp_dimensions", None) or {})
    dropped = dropped_since_previous_revision(
        config.run_configuration_entity_id, getattr(config, "run_configuration_history_id", None), stamp
    )
    return {"stamp": stamp, "stamp_dropped": dropped}


def dropped_since_previous_revision(
    configuration_id: Any, history_id: int | None, current: Mapping[str, str]
) -> dict[str, str]:
    """The keys the configuration stamped at its previous revision and does not stamp now, with their values.

    The previous stamp is read from the batch record and nowhere else: the `stamp_dimensions` in the
    `run_configuration` metadata of the configuration's most recent batch written under an earlier
    revision (req-tap-cares-runconfig-stamp-dimensions-6, -12). A stamp changes only with a
    revision, so a batch of this revision holds this stamp and says nothing about an earlier one,
    and a batch of a later revision (a newer run that finished while this one was queued) is not
    what this revision dropped anything from. With no such batch, or one that recorded `none`,
    nothing was dropped.
    """
    from tap_cares.run_record import RUN_CONFIGURATION_KEY, STAMP_DIMENSIONS_KEY
    from tap_grid.models import Batch

    earlier = Batch.all_objects.filter(**{f"metadata__{RUN_CONFIGURATION_KEY}__entity_id": str(configuration_id)})
    if history_id is not None:
        earlier = earlier.filter(**{f"metadata__{RUN_CONFIGURATION_KEY}__history_id__lt": history_id})
    recorded = (
        earlier.order_by("-entity__created_at")
        .values_list(f"metadata__{RUN_CONFIGURATION_KEY}__{STAMP_DIMENSIONS_KEY}", flat=True)
        .first()
    )
    if not isinstance(recorded, Mapping):
        return {}
    return {
        str(key): value
        for key, value in recorded.items()
        if isinstance(value, str) and value and str(key) not in current
    }


#: Where the run report's stamp diagnostics are raised (a report site, as every core diagnostic has).
_SITE_STAMP = "5d1e"


def stamp_diagnostics(result: Any) -> list[tuple[str, str, str, str, dict[str, Any]]]:
    """An import's run-stamp issues as run-report diagnostics: (level, site, code, message, data).

    Each issue keeps its level and its data; the report's message code is the issue's code in
    capitals, as report codes are written (req-tap-cares-runconfig-stamp-dimensions-11, -12). An
    issue is one per batch per distinct case already, so nothing is sampled or capped here.
    """
    from tap_grid.grift.run_stamp import CODES, LEVEL_WARN

    return [
        (
            getattr(issue, "level", None) or LEVEL_WARN,
            _SITE_STAMP,
            issue.code.upper(),
            issue.message,
            {**(getattr(issue, "data", None) or {}), "batch_entity_id": issue.batch_entity_id},
        )
        for issue in getattr(result, "warnings", None) or ()
        if getattr(issue, "code", None) in CODES
    ]


def report_stamp_issues(report: Any, result: Any) -> None:
    """Copy an import's run-stamp issues into a run's open report, as diagnostics core produced."""
    for level, site, code, message, data in stamp_diagnostics(result):
        report.core(level, site, code, message, message_data=data)


def sibling_stamp_conflicts(config: Any) -> list[str]:
    """Why a saved configuration's stamp disagrees with another configuration of the same component.

    One sentence per key that another live configuration of the component stamps with a different
    value, naming the key, both values and the other configuration. A warning for the editor and
    nothing else: the save already happened and is not undone
    (req-tap-cares-runconfig-stamp-dimensions-13). Only the same component is compared (owner
    ruling Q494); another component's different value is reported at run time, by the importer.
    Keys are compared as resolved dimensions, and a stamp that does not resolve is left to the
    check that refuses it.
    """
    from tap_cares.run_configuration_consistency import component_of
    from tap_cares.run_record import configurations_of
    from tap_grid.dimension_names import declared

    if is_empty(getattr(config, FIELD, None)) or not isinstance(config.stamp_dimensions, Mapping):
        return []
    mine, _ = _resolve(config.stamp_dimensions)
    component = component_of(config)
    if not mine or component is None:
        return []
    conflicts: list[str] = []
    for other in configurations_of(component):
        if other.entity_id == config.entity_id or not isinstance(other.stamp_dimensions, Mapping):
            continue
        theirs, _ = _resolve(other.stamp_dimensions)
        for dimension_id, (_member, value) in sorted(mine.items()):
            if dimension_id in theirs and theirs[dimension_id][1] != value:
                conflicts.append(
                    f"This configuration stamps {declared(dimension_id).name!r} as {value!r}, and the configuration "
                    f"{other.name!r} ({other.entity_id}) of the same component stamps it as "
                    f"{theirs[dimension_id][1]!r}. An entity both write will carry whichever ran last."
                )
    return conflicts
