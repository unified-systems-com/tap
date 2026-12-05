"""The write matrix's reference model: what each call of a scenario must report, worked out from
the scenario alone.

The matrix's core assertion is differential (the buffered engine against ``per_row``), and two
engines can be wrong the same way. So every area A scenario also carries a hand-authored
expectation, and this model must agree with it at load, before any database work. The model is
written from the service specs and shares no code with the pipeline: it knows the fixture types'
fields and defaults, that a create needs a name, that a patch or replace which moves no value is an
observation, that a version rises by one per change, that a delete ends the node's edges and (with
containment declared) retires what it contains, and what each injected fault does to the
unbuffered pipeline. Where it has no opinion it says so with ``None`` and the hand answer stands
alone; a shape it cannot model is refused with :class:`ModelError`, never guessed.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

LINKS = "PG_LINKS__grid_fixtures"
NESTS = "PG_NESTS__grid_fixtures"

#: The fixture types' fields and their model defaults (PgNode and PgHub declare the same set).
DEFAULTS: dict[str, Any] = {
    "name": "",
    "description": "",
    "kind": "",
    "severity_score": 0,
    "is_open": False,
    "observed_at": None,
    "tags": {},
}

WRITE_BATCH = "write_batch"
GRIFT_IMPORT = "grift_import"


class ModelError(ValueError):
    """A scenario the reference model cannot work out."""


@dataclass
class Row:
    kind: str  # "node" or "edge"
    live: bool = True
    version: int = 1
    props: dict[str, Any] = field(default_factory=dict)
    ends: tuple[str, str] | None = None
    edge_type: str | None = None


@dataclass
class StepOutcome:
    """One call. ``None`` means the model has no opinion on that part."""

    success: bool | None
    tokens: list[str] | None = None  # TAP-SECRET-FLOW: result words (codes, states), never a credential
    batch: str | None = None


@dataclass
class Outcome:
    steps: list[StepOutcome]
    rows: dict[str, Row]
    #: False when a call's effect on the rows is outside the model (a fault inside a GRIFT import).
    rows_known: bool = True

    def state(self, name: str) -> str:
        row = self.rows.get(name)
        if row is None:
            return "absent"
        return "live" if row.live else "tombstoned"


def tokens_agree(hand: list[str], model: list[str]) -> bool:
    """Token lists agree when they are equal, a bare ``fail`` standing for any failure code."""
    if len(hand) != len(model):
        return False
    for mine, theirs in zip(hand, model, strict=True):
        if mine == theirs:
            continue
        if "fail" in (mine, theirs) and mine.startswith("fail") and theirs.startswith("fail"):
            continue
        return False
    return True


def run(scenario: dict[str, Any]) -> Outcome:
    """Work the scenario's calls in the order they commit."""
    caller = scenario.get("caller", WRITE_BATCH)
    faults = list(scenario.get("faults") or ())
    containment = bool((scenario.get("settings") or {}).get("containment", False))
    world = _World(faults=faults, containment=containment)
    outcomes: list[StepOutcome] = []
    for step in scenario.get("steps") or ():
        outcomes.append(world.call(step, caller))
    writers = scenario.get("writers")
    if writers is not None:
        # The holder commits before a blocked contender proceeds; a contender that never blocks
        # commits while the holder still waits. The reported order is always holder, contender.
        if writers["must_block"]:
            holder = world.call(writers["holder"], caller)
            contender = world.call(writers["contender"], caller)
        else:
            contender = world.call(writers["contender"], caller)
            holder = world.call(writers["holder"], caller)
        outcomes.extend((holder, contender))
    return Outcome(steps=outcomes, rows=world.rows, rows_known=world.rows_known)


@dataclass
class _World:
    faults: list[dict[str, Any]]
    containment: bool
    rows: dict[str, Row] = field(default_factory=dict)
    committed_batches: set[str] = field(default_factory=set)
    rows_known: bool = True
    calls_made: int = 0

    def call(self, step: dict[str, Any], caller: str) -> StepOutcome:
        try:
            if caller == GRIFT_IMPORT:
                return self._grift(step)
            return self._write_batch(step)
        finally:
            self.calls_made += 1

    def _live_faults(self) -> list[dict[str, Any]]:
        return [fault for fault in self.faults if fault.get("from_call", 0) <= self.calls_made]

    # --- write_batch -------------------------------------------------------------------------

    def _write_batch(self, step: dict[str, Any]) -> StepOutcome:
        work = copy.deepcopy(self.rows)
        tokens: list[str] = []
        ops = step["ops"]
        for op in ops:
            token = self._fault_at_operation(op, work) or _apply(work, op, containment=self.containment)
            tokens.append(token)
            if token.startswith("fail"):
                return StepOutcome(success=False, tokens=tokens)
        broken = self._consistency_failure(ops)
        if broken is not None:
            tokens[broken] = "fail:constraint_violation"
            return StepOutcome(success=False, tokens=tokens)
        if not step.get("dry_run", False):
            self.rows = work
            self.committed_batches.add(step["batch"])
        return StepOutcome(success=True, tokens=tokens)

    def _fault_at_operation(self, op: dict[str, Any], work: dict[str, Row]) -> str | None:
        """The failure an insert fault gives the unbuffered pipeline at this operation, if any."""
        for fault in self._live_faults():
            if fault.get("bulk_only", False) or fault.get("entity") != op["id"]:
                continue
            would = _apply(copy.deepcopy(work), op, containment=self.containment)
            if would.startswith("fail") or would == "noop":
                continue  # the operation never reaches the insert
            if fault["at"] == "event_insert":
                return "fail:evidence_not_recorded"
            if fault["at"] == "history_insert" and would != "observe":
                return "fail"  # an observation writes no history row; the code is not the model's to state
        return None

    def _consistency_failure(self, ops: list[dict[str, Any]]) -> int | None:
        """The index of the operation a consistency fault is attributed to
        (req-grid-service-batch-precommit-consistency): the last operation whose own object is the
        entity, else the first that names it as an edge endpoint. A batch that never touched the
        entity is not failed: the injected check speaks only of what the batch touched."""
        for fault in self._live_faults():
            if fault["at"] != "consistency":
                continue
            own = [i for i, op in enumerate(ops) if op["id"] == fault["entity"]]
            if own:
                return own[-1]
            named = [i for i, op in enumerate(ops) if fault["entity"] in (op.get("from"), op.get("to"))]
            if named:
                return named[0]
        return None

    # --- grift_import ------------------------------------------------------------------------

    def _grift(self, step: dict[str, Any]) -> StepOutcome:
        if step["batch"] in self.committed_batches:
            return StepOutcome(success=True, batch="skipped")
        if self._live_faults():
            # What a fault inside an import reports is the importer's to say, not this model's.
            self.rows_known = False
            return StepOutcome(success=None)
        work = copy.deepcopy(self.rows)
        # The importer writes upserts first, nodes then edges, and the removals after them.
        upserts = [op for op in step["ops"] if op["verb"] in ("create_node", "replace_node")]
        edges = [op for op in step["ops"] if op["verb"] == "create_edge"]
        removals = [op for op in step["ops"] if op["verb"] in ("delete_edge", "delete_node")]
        for op in upserts:
            verb = "replace_node" if op["id"] in work else "create_node"
            token = _apply(work, {**op, "verb": verb}, containment=self.containment)
            if token.startswith("fail"):
                raise ModelError(f"a GRIFT step whose node {op['id']!r} fails is not modelled")
        for op in edges:
            if op["id"] not in work:
                _apply(work, op, containment=self.containment)
        for op in sorted(removals, key=lambda o: o["verb"] != "delete_edge"):
            token = _apply(work, op, containment=self.containment)
            if token.startswith("fail"):
                raise ModelError(f"a GRIFT step whose removal of {op['id']!r} fails is not modelled")
        self.rows = work
        self.committed_batches.add(step["batch"])
        return StepOutcome(success=True, batch="committed")


def _apply(rows: dict[str, Row], op: dict[str, Any], *, containment: bool) -> str:
    """Apply one operation to ``rows`` and return its token."""
    verb, name = op["verb"], op["id"]
    row = rows.get(name)
    props = dict(op.get("props") or {})
    if verb == "create_node":
        if "expected_version" in op:
            return "fail:entity_expected_version_not_allowed_on_create"
        if row is not None:
            raise ModelError(f"create_node on {name!r}, which already exists, is not modelled")
        if not props.get("name"):
            return "fail:validation_error"
        rows[name] = Row(kind="node", props={**DEFAULTS, **props})
        return "create"
    if verb == "create_edge":
        if row is not None:
            raise ModelError(f"create_edge on {name!r}, which already exists, is not modelled")
        for end in (op["from"], op["to"]):
            if end not in rows or not rows[end].live or rows[end].kind != "node":
                raise ModelError(f"create_edge {name!r} onto {end!r}, which is not a live node, is not modelled")
        rows[name] = Row(kind="edge", ends=(op["from"], op["to"]), edge_type=op.get("edge", LINKS))
        return "link"
    if row is None:
        return "fail:not_found"
    if verb in ("patch_node", "replace_node"):
        if not row.live:
            return "fail"  # a retired object is never rewritten; the code is not the model's to state
        if "expected_version" in op and op["expected_version"] != row.version:
            return "fail:entity_version_conflict"
        if verb == "patch_node":
            wanted = {**row.props, **props}
        elif op.get("absent", "reset") == "keep":
            wanted = {**row.props, **props}
        else:
            wanted = {**DEFAULTS, **props}
        if not wanted.get("name"):
            return "fail:validation_error"
        if wanted == row.props:
            return "observe"
        row.props = wanted
        row.version += 1
        return "update"
    if verb in ("delete_node", "delete_edge"):
        if "expected_version" in op and op["expected_version"] != row.version:
            return "fail:entity_version_conflict"
        if not row.live:
            return "noop"
        if verb == "delete_edge":
            _retire(rows, name)
            return "unlink"
        doomed = [name]
        if op.get("cascade", "none") == "contained":
            if not containment:
                raise ModelError("cascade=contained needs settings.containment")
            doomed = _closure(rows, name)
        for node in doomed:
            _retire(rows, node)
            for edge_name, edge in rows.items():
                if edge.kind == "edge" and edge.live and edge.ends is not None and node in edge.ends:
                    _retire(rows, edge_name)
        return "delete"
    raise ModelError(f"verb {verb!r} is not modelled")


def _retire(rows: dict[str, Row], name: str) -> None:
    row = rows[name]
    if row.live:
        row.live = False
        row.version += 1


def _closure(rows: dict[str, Row], root: str) -> list[str]:
    """The root and every live node reachable from it along live containment edges, parent to child."""
    seen = [root]
    queue = [root]
    while queue:
        parent = queue.pop(0)
        for edge in rows.values():
            if edge.kind != "edge" or not edge.live or edge.edge_type != NESTS or edge.ends is None:
                continue
            if edge.ends[0] == parent and edge.ends[1] not in seen and rows[edge.ends[1]].live:
                seen.append(edge.ends[1])
                queue.append(edge.ends[1])
    return seen
