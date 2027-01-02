"""A run's dimension stamp, applied by the importer (req-grid-import-grift-run-stamp).

A CARES run may carry a stamp: dimension id to value, set by its run configuration and held by the
run's write scope (`tap_grid.write_identity.run_stamp`). Inside that scope the importer:

1. merges the stamp into the envelope of every node and edge record a document writes, after the
   upgrade and before the preflight (:func:`merge`, rules 4 to 6);
2. reads, for each batch, what the grid holds for the entities about to be written, and works out
   which stamped values replace another source's and which dropped keys stay
   (:meth:`RunStamp.before_write`, rule 8);
3. once the batch's writes succeeded, records the value each override replaced on an event of the
   record, and returns one issue per distinct case with a count (:meth:`RunStamp.report`,
   rules 6 and 9).

None of it refuses anything. No document member reaches this module: the stamp comes from the
write scope alone, and outside a run write scope :func:`merge` returns ``None`` and nothing here runs.
"""

from __future__ import annotations

import json
import uuid
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Final

STAMP_OVERRODE_COMPONENT = "stamp_overrode_component"
STAMP_OVERWROTE_OTHER_SOURCE = "stamp_overwrote_other_source"
STAMP_KEY_KEPT_BY_OWNER = "stamp_key_kept_by_owner"
CODES = frozenset({STAMP_OVERRODE_COMPONENT, STAMP_OVERWROTE_OTHER_SOURCE, STAMP_KEY_KEPT_BY_OWNER})

LEVEL_WARN: Final = "warn"
LEVEL_INFO: Final = "info"

#: The sections of a batch container whose records carry an entity envelope and are written
#: (req-grift-write-sections). `deletes`, `purges` and `remove` lists name targets and write none.
_WRITE_SECTIONS = ("inserts", "updates", "replaces")
_KINDS = ("nodes", "edges")

#: `metadata.grift_operation` of the event that records a replaced value (rule 6).
OVERRIDE_OPERATION = "run_stamp_override"

# One finding: (code, dimension id, replaced value, new value, other owner as canonical JSON or "").
_Finding = tuple[str, str, str | None, str | None, str]


def _value(raw: Any) -> Any:
    """An envelope dimension's value: the string, or the ``v`` of a ``{"v", "src"}`` object."""
    return raw.get("v") if isinstance(raw, dict) else raw


def _resolved_keys(dimensions: dict[str, Any]) -> dict[str, str]:
    """Each envelope key that names a live dimension, by that dimension's id.

    A key that resolves to nothing is left out: the preflight refuses it, as it would with no stamp.
    """
    from tap_grid.dimension_names import declared

    out: dict[str, str] = {}
    for key in dimensions:
        if not isinstance(key, str):
            continue
        try:
            out.setdefault(declared(key).id, key)
        except LookupError:
            continue
    return out


def _records(batch_container: Any) -> list[dict[str, Any]]:
    """Every record of a batch container that writes an entity envelope, in any write section."""
    if not isinstance(batch_container, dict):
        return []
    holders = [batch_container] + [batch_container.get(section) for section in _WRITE_SECTIONS]
    found: list[dict[str, Any]] = []
    for holder in holders:
        if not isinstance(holder, dict):
            continue
        for kind in _KINDS:
            records = holder.get(kind)
            for record in records if isinstance(records, list) else []:
                # Every record of these lists is written, one named by a batch-local `ref` included.
                # A reference that only resolves an entity is an edge's endpoint, never a record here
                # (rule 5).
                if isinstance(record, dict) and isinstance(record.get("entity"), dict):
                    found.append(record)
    return found


def _owner_text(identity: Any) -> str:
    return json.dumps(identity, sort_keys=True) if isinstance(identity, dict) else ""


@dataclass
class RunStamp:
    """One import's stamp and what applying it found."""

    stamp: dict[str, str]
    dropped: dict[str, str]
    # batch entity id -> (the record, {dimension id: the value the stamp replaced}). The record itself
    # is held, not its id: a provisional id is replaced by the resolved one before the batch writes.
    overrides: dict[str, list[tuple[dict[str, Any], dict[str, str]]]] = field(default_factory=dict)

    def _merge_record(self, record: dict[str, Any], batch_id: str) -> None:
        envelope = record["entity"]
        dimensions = envelope.get("dimensions")
        if dimensions is None and "dimensions" not in envelope:
            dimensions = envelope["dimensions"] = {}
        if not isinstance(dimensions, dict):
            return  # not a map: the preflight refuses it, as it would with no stamp
        sent = _resolved_keys(dimensions)
        replaced: dict[str, str] = {}
        for dimension_id, value in self.stamp.items():
            key = sent.get(dimension_id, dimension_id)
            if dimension_id in sent:
                carried = _value(dimensions[key])
                if carried != value and isinstance(carried, str):
                    replaced[dimension_id] = carried
            dimensions[key] = value
        if replaced:
            self.overrides.setdefault(batch_id, []).append((record, replaced))

    def merge_document(self, document: Any) -> None:
        """Set every stamp member on every written record's envelope, in place (rules 5 and 6)."""
        if not self.stamp or not isinstance(document, dict):
            return
        batches = document.get("batches")
        for batch_container in batches if isinstance(batches, list) else []:
            if not isinstance(batch_container, dict):
                continue
            batch_entity = batch_container.get("batch_entity")
            batch_id = str(batch_entity.get("entity_id") or "") if isinstance(batch_entity, dict) else ""
            for record in _records(batch_container):
                self._merge_record(record, batch_id)

    def before_write(
        self,
        batch_container: dict[str, Any],
        batch_id: str,
        actor: Any,
        *,
        may_read: bool = True,
        skipped: frozenset[str] = frozenset(),
    ) -> Counter[_Finding]:
        """What the batch's stamped writes replace of another source's, and which dropped keys stay.

        Read before the writes, from the rows they are about to change: one query for the spine
        rows and one per entity type for the per-key entries. A finding is only a report, so the
        read takes no lock.

        ``may_read`` is whether the import's caller holds ``grid.read``. A stored value and its
        owner are a read of the grid, so without it nothing stored is read and no finding that
        names one is raised: only a dropped key the record itself still sends is reported, from the
        document alone (rule 8).

        ``skipped`` is the envelope ids of the records the batch will not write (an edge the
        permissive dangling-edge mode skips): a record that is not written is not reported.
        """
        findings: Counter[_Finding] = Counter()
        records = [r for r in _records(batch_container) if str(r["entity"].get("entity_id")) not in skipped]
        if not records or not (self.stamp or self.dropped):
            return findings
        if not may_read:
            for record in records:
                dimensions = record["entity"].get("dimensions")
                sent = _resolved_keys(dimensions) if isinstance(dimensions, dict) else {}
                for key, was in self.dropped.items():
                    if key in sent:
                        kept = _value(dimensions[sent[key]])
                        findings[(STAMP_KEY_KEPT_BY_OWNER, key, was, kept if isinstance(kept, str) else None, "")] += 1
            return findings
        from tap_grid.dimension_map import SRC_DEFAULT
        from tap_grid.flip_keys import SPINE_DIMENSIONS, entry_batch, identities, key_entries
        from tap_grid.grift.importer import _SECTION_KEY
        from tap_grid.models import Edge, Entity
        from tap_grid.registry import get_model_class
        from tap_grid.write_identity import resolve_write_identity, same_source

        by_id: dict[uuid.UUID, dict[str, Any]] = {}
        by_type: dict[str, list[uuid.UUID]] = {}
        for record in records:
            envelope = record["entity"]
            try:
                entity_id = uuid.UUID(str(envelope.get("entity_id")))
            except ValueError:
                continue
            by_id[entity_id] = record
            by_type.setdefault(str(envelope.get("entity_type") or ""), []).append(entity_id)
        stored = {
            pk: dims or {} for pk, dims in Entity.objects.filter(pk__in=list(by_id)).values_list("pk", "dimensions")
        }
        entries: dict[uuid.UUID, dict[str, Any]] = {}
        for type_slug, ids in by_type.items():
            wanted = [pk for pk in ids if pk in stored]
            if not wanted:
                continue
            try:
                model: Any = get_model_class(type_slug)
            except KeyError:
                model = Edge
            for pk, flip_map in model.all_objects.filter(entity_id__in=wanted).values_list("entity_id", "flip_map"):
                entries[pk] = key_entries(flip_map, SPINE_DIMENSIONS, None)
        watched = set(self.stamp) | set(self.dropped)
        batches = {
            batch
            for pk, per_key in entries.items()
            for key in watched
            if key in per_key and (batch := entry_batch(per_key[key]))
        }
        known = identities(batches, writing_batch=batch_id)
        writer = resolve_write_identity(actor)

        def owner_of(pk: uuid.UUID, key: str) -> Any:
            batch = entry_batch(entries.get(pk, {}).get(key))
            return known.get(batch) if batch else None

        for pk, record in by_id.items():
            held = stored.get(pk)
            dimensions = record["entity"].get("dimensions")
            sent = _resolved_keys(dimensions) if isinstance(dimensions, dict) else {}
            # A record that yields to another source leaves that source's value in place, so the
            # stamp replaces nothing there and the yield's own report covers it (rule 7).
            section = record.get(_SECTION_KEY)
            yields = isinstance(section, dict) and section.get("on_other_source") == "yield"
            for key, value in {} if yields else self.stamp.items():
                entry = (held or {}).get(key)
                if not isinstance(entry, dict) or entry.get("src") == SRC_DEFAULT:
                    continue  # nothing stored, or the type's own default, which no source owns
                old = entry.get("v")
                owner = owner_of(pk, key)
                if old != value and not same_source(owner, writer):
                    findings[(STAMP_OVERWROTE_OTHER_SOURCE, key, old, value, _owner_text(owner))] += 1
            for key, was in self.dropped.items():
                entry = (held or {}).get(key)
                owned = isinstance(entry, dict) and entry.get("src") != SRC_DEFAULT
                owner = owner_of(pk, key) if owned else None
                theirs = owner is not None and not same_source(owner, writer)
                if key in sent and not (yields and theirs):
                    # The component still sends the key itself, so it stays, under this run's source.
                    kept = _value(dimensions[sent[key]])
                    findings[(STAMP_KEY_KEPT_BY_OWNER, key, was, kept if isinstance(kept, str) else None, "")] += 1
                    continue
                # Not sent, or sent by a record that yields to the source that owns it: what stays
                # is the stored value, and it is the other source's.
                if theirs and isinstance(entry, dict):
                    findings[(STAMP_KEY_KEPT_BY_OWNER, key, was, entry.get("v"), _owner_text(owner))] += 1
        return findings

    def report(
        self,
        batch: Any,
        batch_id: str,
        batch_path: str,
        findings: Counter[_Finding],
        landed: dict[str, str],
        actor: Any,
    ) -> list[Any]:
        """The batch's stamp issues, and an event per record whose value the stamp replaced.

        ``landed`` is entity id to entity type for the records the batch wrote. Called inside the
        batch's transaction once its writes succeeded, so an event commits with the record it is
        about and a batch that rolls back reports nothing.
        """
        from tap_grid.grift.importer import _issue
        from tap_grid.models import BatchEvent, BatchEventType

        findings = Counter(findings)
        replaced: dict[str, dict[str, str]] = {}
        for record, values in self.overrides.get(batch_id, []):
            entity_id = str(record["entity"].get("entity_id") or "")
            if entity_id in landed:
                replaced.setdefault(entity_id, {}).update(values)
        if replaced:
            own_types = dict(
                BatchEvent.objects.filter(batch=batch, entity_id__in=[uuid.UUID(e) for e in replaced])
                .order_by("timestamp")
                .values_list("entity_id", "event_type")
            )
            events = []
            for entity_id, values in replaced.items():
                for key, old in values.items():
                    findings[(STAMP_OVERRODE_COMPONENT, key, old, self.stamp[key], "")] += 1
                events.append(
                    BatchEvent(
                        batch=batch,
                        # The same type as the record's own event, which says what happened to the
                        # record; this one says what the stamp replaced on it.
                        event_type=own_types.get(uuid.UUID(entity_id), BatchEventType.UPDATE),
                        entity_id=uuid.UUID(entity_id),
                        entity_type=landed[entity_id],
                        actor=actor,
                        metadata={
                            "grift_operation": OVERRIDE_OPERATION,
                            "replaced_dimensions": {_name(key): old for key, old in values.items()},
                            "stamped_dimensions": {_name(key): self.stamp[key] for key in values},
                        },
                    )
                )
            BatchEvent.objects.bulk_create(events)
        issues = []
        for (code, key, was, now, owner), count in sorted(findings.items(), key=lambda item: tuple(map(str, item[0]))):
            other_owner = json.loads(owner) if owner else None
            name = _name(key)
            issues.append(
                _issue(
                    code,
                    _message(code, name, was, now, other_owner, count),
                    "execution",
                    batch_path,
                    batch_entity_id=batch_id,
                    level=LEVEL_INFO if code == STAMP_KEY_KEPT_BY_OWNER else LEVEL_WARN,
                    data={"key": name, "old": was, "new": now, "other_owner": other_owner, "count": count},
                )
            )
        return issues


def _name(dimension_id: str) -> str:
    """A dimension's name for a message and an issue's data; its id when it no longer resolves."""
    from tap_grid.dimension_names import declared

    try:
        return str(declared(dimension_id).name)
    except LookupError:
        return dimension_id


def _message(code: str, name: str, old: Any, new: Any, other_owner: Any, count: int) -> str:
    records = f"{count} record(s)"
    if code == STAMP_OVERRODE_COMPONENT:
        return (
            f"The run configuration's stamp set dimension {name!r} to {new!r} on {records} whose envelope carried "
            f"{old!r}; the configuration's value was written (req-grid-import-grift-run-stamp rule 6)."
        )
    if code == STAMP_OVERWROTE_OTHER_SOURCE:
        whose = f"source {other_owner}" if other_owner else "a source with no recorded identity"
        return (
            f"The run configuration's stamp set dimension {name!r} to {new!r} on {records} that held {old!r} from "
            f"{whose}; the stamp's value was written (req-grid-import-grift-run-stamp rule 8)."
        )
    why = f"source {other_owner} owns it" if other_owner else "the component still sends it"
    return (
        f"Dimension {name!r} was dropped from the run configuration's stamp (it was {old!r}) and stays on {records} "
        f"as {new!r}, because {why} (req-grid-import-grift-run-stamp rule 8)."
    )


def merge(document: Any) -> RunStamp | None:
    """Apply the held run's stamp to a parsed, upgraded document; ``None`` when there is nothing to do.

    The document's envelopes are changed in place: the importer owns the document from here, and a
    second import of the same object finds the stamp's values already there and changes nothing.

    TAP-IMPLEMENTS: req-grid-import-grift-run-stamp@5372392135bf/e75adc855e95 (derivation) — the one place
        a run's stamp reaches a document's envelopes, read from the write scope and from nowhere else.
    """
    from tap_grid.write_identity import run_stamp, run_stamp_dropped

    stamp, dropped = run_stamp(), run_stamp_dropped()
    if not stamp and not dropped:
        return None
    state = RunStamp(stamp=stamp, dropped=dropped)
    state.merge_document(document)
    return state
