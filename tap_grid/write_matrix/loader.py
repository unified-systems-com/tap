"""Load, validate and model-check the write matrix's scenario files.

A scenario is refused at load, before any database work, when its file does not fit the schema,
when a name does not resolve, when it mixes the shapes of two areas, or when its hand-authored
expectation disagrees with the reference model. The disagreement message names both sides: either
the author or the model is wrong, and a reader can tell which from the spec.

The files are TOML (``<family>.matrix.toml``) validated against ``matrix.schema.json``: one
operation per line reads well as an inline table, and the JSON filename roles are a closed
vocabulary this corpus does not extend.
"""

from __future__ import annotations

import copy
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from tap.jsonfiles import load_schema, validate_json
from tap_grid.write_matrix import model

CORPUS_DIR = Path(__file__).resolve().parent / "scenarios"
SCHEMA_PATH = Path(__file__).resolve().parent / "matrix.schema.json"
_SCHEMA: dict[str, Any] = load_schema(SCHEMA_PATH)
_SUFFIX = ".matrix.toml"

NODE_VERBS = frozenset({"create_node", "patch_node", "replace_node", "delete_node"})
GRIFT_VERBS = frozenset({"create_node", "replace_node", "create_edge", "delete_node", "delete_edge"})


class MatrixError(ValueError):
    """A scenario file the matrix refuses to run."""


@dataclass(frozen=True)
class Scenario:
    id: str
    family: str
    area: str
    name: str
    likelihood: str
    why: str
    must_hold: str
    covers: tuple[str, ...]
    pending: str | None
    #: the scenario as written, with every ``repeat`` expanded
    raw: dict[str, Any]
    #: the reference model's answer; None for an area B or C scenario, which has no steps to model
    model: model.Outcome | None
    #: every object name, then every batch name, in first-mention order: the kit's id table
    names: tuple[str, ...]
    source: str = field(compare=False)

    @property
    def caller(self) -> str:
        return str(self.raw.get("caller", model.WRITE_BATCH))

    @property
    def steps(self) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], self.raw.get("steps") or [])

    @property
    def writers(self) -> dict[str, Any] | None:
        return cast(dict[str, Any] | None, self.raw.get("writers"))

    @property
    def expect(self) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], self.raw.get("expect") or [])

    @property
    def settings(self) -> dict[str, Any]:
        return cast(dict[str, Any], self.raw.get("settings") or {})

    @property
    def behaviours(self) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], self.raw.get("behaviours") or [])

    @property
    def faults(self) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], self.raw.get("faults") or [])

    @property
    def waits_on_a_feature(self) -> bool:
        """True when ``pending`` names a requirement (an unbuilt feature), not a defect issue."""
        return self.pending is not None and self.pending.startswith("req-")

    def all_steps(self) -> list[dict[str, Any]]:
        """Every call of the scenario: the steps, then the holder's and the contender's."""
        writers = self.writers
        return self.steps + ([writers["holder"], writers["contender"]] if writers else [])


def _fill(value: Any, index: int) -> Any:
    if isinstance(value, str):
        return value.replace("{i}", str(index))
    if isinstance(value, dict):
        return {key: _fill(inner, index) for key, inner in value.items()}
    if isinstance(value, list):
        return [_fill(inner, index) for inner in value]
    return value


def _expand(step: dict[str, Any], where: str) -> dict[str, Any]:
    """The step with each ``repeat`` operation written out, and no braces left in any name."""
    ops: list[dict[str, Any]] = []
    for op in step["ops"]:
        count = op.get("repeat")
        template = {key: value for key, value in op.items() if key != "repeat"}
        if count:
            ops.extend(cast(dict[str, Any], _fill(template, i)) for i in range(count))
        else:
            ops.append(template)
    for op in ops:
        for key in ("id", "from", "to"):
            if "{" in str(op.get(key, "")) or "}" in str(op.get(key, "")):
                raise MatrixError(f"{where}: {key}={op[key]!r} uses braces outside a `repeat` operation")
    return {**step, "ops": ops}


def _check_step(step: dict[str, Any], caller: str, known: dict[str, str], where: str) -> None:
    """Shape rules the schema cannot state, and the names the step adds to ``known`` (name → kind)."""
    if caller == model.GRIFT_IMPORT and step.get("dry_run"):
        raise MatrixError(f"{where}: grift_import has no dry run")
    for op in step["ops"]:
        verb, name = op["verb"], op["id"]
        if caller == model.GRIFT_IMPORT and verb not in GRIFT_VERBS:
            raise MatrixError(f"{where}: {verb} is not expressible in a GRIFT document")
        if verb == "create_node" and ("type" not in op or "props" not in op):
            raise MatrixError(f"{where}: create_node {name!r} needs type and props")
        if caller == model.GRIFT_IMPORT and verb in NODE_VERBS and "type" not in op:
            raise MatrixError(f"{where}: a GRIFT node operation on {name!r} needs its type")
        if verb in ("patch_node", "replace_node") and "props" not in op:
            raise MatrixError(f"{where}: {verb} {name!r} needs props")
        if verb == "create_edge":
            if "from" not in op or "to" not in op:
                raise MatrixError(f"{where}: create_edge {name!r} needs from and to")
            known.setdefault(name, "edge")
        elif verb in NODE_VERBS:
            known.setdefault(name, "node")
        else:
            known.setdefault(name, "edge")
        for key in ("from", "to"):
            if key in op and known.get(op[key]) != "node":
                raise MatrixError(f"{where}: {key}={op[key]!r} names no node the scenario wrote earlier")


def _check_area_a(raw: dict[str, Any], where: str) -> tuple[model.Outcome, tuple[str, ...]]:
    caller = raw.get("caller", model.WRITE_BATCH)
    if "call" in raw or "outcome" in raw:
        raise MatrixError(f"{where}: an area A scenario has steps and an expectation, not a call and an outcome")
    if not raw.get("steps") and "writers" not in raw:
        raise MatrixError(f"{where}: an area A scenario needs steps or writers")
    if "expect" not in raw:
        raise MatrixError(f"{where}: an area A scenario needs its hand-authored expectation")
    if str(raw.get("pending") or "").startswith("req-"):
        # Area A runs today. Only a filed defect may excuse a mismatch there; a requirement tag
        # is for a feature not built, and would turn a regression into an expected failure.
        raise MatrixError(f"{where}: an area A scenario may be pending on a defect issue, not on a requirement")
    known: dict[str, str] = {}
    batches: list[str] = []
    calls = list(raw.get("steps") or ())
    writers = raw.get("writers")
    if writers is not None:
        if caller != model.WRITE_BATCH:
            raise MatrixError(f"{where}: two-writer scenarios go through write_batch")
        if raw.get("faults") or raw.get("behaviours"):
            raise MatrixError(
                f"{where}: a two-writer scenario carries no faults or behaviours; its schedule is the subject"
            )
        calls += [writers["holder"], writers["contender"]]
    for i, step in enumerate(calls):
        _check_step(step, caller, known, f"{where} call {i}")
        if step["batch"] not in batches:
            batches.append(step["batch"])
    if writers is not None and known.get(writers["lock_on"]) != "node":
        raise MatrixError(f"{where}: writers.lock_on={writers['lock_on']!r} names no node")
    if set(batches) & set(known):
        raise MatrixError(f"{where}: a batch name reuses an object name")
    for fault in raw.get("faults") or ():
        if "entity" in fault and fault["entity"] not in known:
            raise MatrixError(f"{where}: fault entity {fault['entity']!r} names nothing the scenario writes")
        if "entity" not in fault and not (fault.get("bulk_only") and fault["at"] != "consistency"):
            raise MatrixError(f"{where}: a fault with no entity must be a bulk_only insert fault")
    for behaviour in raw.get("behaviours") or ():
        if behaviour["kind"] == "hook" and not behaviour["on"].startswith("grid_fixtures__"):
            raise MatrixError(f"{where}: a hook is overridden on a fixture type, not on {behaviour['on']!r}")
    if len(raw["expect"]) != len(calls):
        raise MatrixError(f"{where}: expect has {len(raw['expect'])} entries for {len(calls)} calls")
    try:
        outcome = model.run(raw)
    except model.ModelError as exc:
        raise MatrixError(f"{where}: {exc}") from exc
    disagreements: list[str] = []
    for i, (hand, got) in enumerate(zip(raw["expect"], outcome.steps, strict=True)):
        if got.success is not None and hand["success"] != got.success:
            disagreements.append(f"expect[{i}].success: author says {hand['success']}, model says {got.success}")
        if caller == model.WRITE_BATCH:
            if "ops" not in hand:
                raise MatrixError(f"{where}: expect[{i}] needs the per-operation tokens")
            if got.tokens is not None and not model.tokens_agree(hand["ops"], got.tokens):
                disagreements.append(f"expect[{i}].ops: author says {hand['ops']}, model says {got.tokens}")
        else:
            if "batch" not in hand:
                raise MatrixError(f"{where}: expect[{i}] needs the batch's fate")
            if got.batch is not None and hand["batch"] != got.batch:
                disagreements.append(f"expect[{i}].batch: author says {hand['batch']}, model says {got.batch}")
    if disagreements:
        raise MatrixError(
            f"{where}: the hand-authored expectation and the reference model disagree: " + "; ".join(disagreements)
        )
    return outcome, tuple(known) + tuple(batches)


def _check_unbuilt(raw: dict[str, Any], where: str) -> None:
    if "steps" in raw or "writers" in raw or "expect" in raw:
        raise MatrixError(f"{where}: an area B or C scenario is a call and an outcome, not steps")
    for key in ("call", "outcome"):
        if key not in raw:
            raise MatrixError(f"{where}: an area B or C scenario needs `{key}`")
    # With no `pending` the scenario is built: its family's runner runs it for real.
    if "pending" in raw and not str(raw["pending"]).startswith("req-"):
        raise MatrixError(f"{where}: an area B or C scenario waits on a requirement, written req-...")
    if "needs" in raw and "pending" not in raw:
        raise MatrixError(f"{where}: `needs` names what a pending scenario waits on; a built scenario has none")
    taken = [d for d in raw["call"]["documents"] if d["fate"] != "never_taken"]
    outcomes = raw["outcome"].get("outcomes")
    if outcomes is not None and len(outcomes) != len(taken):
        raise MatrixError(
            f"{where}: {len(outcomes)} outcomes for {len(taken)} documents core took; a document never taken gets none"
        )


def load_file(path: Path) -> list[Scenario]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise MatrixError(f"{path.name}: not valid TOML: {exc}") from exc
    validate_json(data, _SCHEMA, source=path)
    if path.name != f"{data['family']}{_SUFFIX}":
        raise MatrixError(f"{path.name}: the file of family {data['family']!r} is named {data['family']}{_SUFFIX}")
    out: list[Scenario] = []
    for i, written in enumerate(data["scenarios"]):
        where = f"{path.name} scenarios[{i}] ({written['id']})"
        if not written["id"].startswith(f"{data['area']}-"):
            raise MatrixError(f"{where}: an area {data['area']} scenario's id starts with {data['area']}-")
        raw = copy.deepcopy(written)
        if "steps" in raw:
            raw["steps"] = [_expand(step, where) for step in raw["steps"]]
        if "writers" in raw:
            for role in ("holder", "contender"):
                raw["writers"][role] = _expand(raw["writers"][role], where)
        outcome: model.Outcome | None = None
        names: tuple[str, ...] = ()
        if data["area"] == "A":
            outcome, names = _check_area_a(raw, where)
        else:
            _check_unbuilt(raw, where)
        out.append(
            Scenario(
                id=raw["id"],
                family=data["family"],
                area=data["area"],
                name=raw["name"],
                likelihood=raw["likelihood"],
                why=raw["why"],
                must_hold=raw["must_hold"],
                covers=tuple(raw["covers"]),
                pending=raw.get("pending"),
                raw=raw,
                model=outcome,
                names=names,
                source=str(path),
            )
        )
    return out


def load_corpus(directory: Path = CORPUS_DIR) -> list[Scenario]:
    scenarios: list[Scenario] = []
    for path in sorted(directory.glob(f"*{_SUFFIX}")):
        scenarios.extend(load_file(path))
    ids = [s.id for s in scenarios]
    if len(set(ids)) != len(ids):
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        raise MatrixError(f"duplicate scenario ids: {dupes}")
    return scenarios
