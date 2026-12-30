"""The `RunMinted` mixin and the `tap_run_id` stamp (req-tap-cares-run-id).

A node type is a run's result because it inherits `tap_cares.runs.RunMinted`, never because a
field is named `run_id`. These run the real importer and the real inspector on test-local types
whose tables are created committed, the pattern `run_inspect_kit.minted_types` uses.

Spec: tap_cares/specs/spec-tap-cares-run.md, "The Run Stamp".
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, models

from tap_auth.actors import COLLECTOR, acting_as, get_builtin_actor
from tap_cares import run_lifecycle
from tap_cares.collectors import CollectorBase
from tap_cares.exceptions import GriftRejectedError
from tap_cares.models import CollectionJob
from tap_cares.run_context import CollectionContext
from tap_cares.runs import (
    RUN_FIELD_CRUD_SCHEMA,
    RUN_STAMP_REFUSED,
    SELF,
    TAP_RUN_ID_CRUD_SCHEMA,
    ForeignRunIdRefused,
    RunMinted,
    RunMixin,
    attach_run,
    is_run_minted,
    open_run,
    run_minted_problems,
)
from tap_cares.services.run_inspect import _run_minted_types, inspect_runs
from tap_cares.tests.fakes import NotConfigurable, fake_config
from tap_cares.tests.run_inspect_kit import forget_models
from tap_grid import reserved_prefix
from tap_grid.grift import grift_import
from tap_grid.models import BaseModel, Batch, Edge
from tap_grid.natural_key import KEYLESS, Keyless
from tap_grid.registry import _entity_model_registry
from tap_grid.services import create_node, patch_node, replace_node
from tap_grid.tests.test_grift import _batch_container, _batch_entity_id, _minimal_doc
from tap_grid.write_once import WRITE_ONCE_REFUSED

RESULT = "tap_grid__run_minted_result"
BESIDE = "tap_grid__run_minted_beside"
PROBE = "tap_grid__run_minted_probe"
# Two run-minted types whose model hooks can swap another UUID into the stamp (-run-id-18), and one
# carrying a plugin-owned UUID beside it (-run-id-16).
HOOKED_KEY = "tap_grid__run_minted_hooked_key"
HOOKED_PREP = "tap_grid__run_minted_hooked_prep"
PAIR = "tap_grid__run_minted_pair"
HOOKED = (HOOKED_KEY, HOOKED_PREP)
#: Plugin types that carry their own `run_id`, in each surveyed shape, and inherit no mixin.
VENDOR_SHAPES: dict[str, Any] = {
    "bigint": lambda: models.BigIntegerField(),
    "text": lambda: models.TextField(),
    "blank": lambda: models.TextField(blank=True, default=""),
    "uuid": lambda: models.UUIDField(),
}
VENDOR_SCHEMA: dict[str, dict[str, Any]] = {
    "bigint": {"type": "integer"},
    "text": {"type": "string"},
    "blank": {"type": "string"},
    "uuid": {"type": "string", "format": "uuid"},
}
VENDOR_VALUE: dict[str, Any] = {"bigint": 4242, "text": "nightly-7", "blank": "", "uuid": str(uuid.uuid4())}
ARTIFACT = "tap_grid__run_minted_vendor_artifact"

TRANSACTIONAL = pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])


def _vendor(shape: str) -> str:
    return f"tap_grid__run_minted_vendor_{shape}"


def _swapping_key(cls: Any, values: dict[str, object]) -> dict[str, object]:
    """A `normalize_natural_key` that lowercases `name`, and returns `cls.SWAP` for the stamp when one is set."""
    ordinary = {**values, "name": str(values["name"]).lower()}  # a plugin-owned key field, normalised
    return {**ordinary, "tap_run_id": cls.SWAP} if cls.SWAP is not None else ordinary


def _swapping_prepare(self: Any) -> None:
    """A `prepare_for_write` that writes `SWAP` over the stamp when one is set."""
    BaseModel.prepare_for_write(self)
    if type(self).SWAP is not None:
        self.tap_run_id = type(self).SWAP


def _node_type(
    class_name: str, slug: str, key: Any, fields: dict[str, Any], schema: dict[str, Any], *bases: Any
) -> Any:
    body: dict[str, Any] = {
        "__module__": __name__,
        "ENTITY_TYPE": slug,
        "ENTITY_NAME": class_name,
        "NATURAL_KEY": key,
        "TRACK_HISTORY": False,
        "FIELD_CRUD_SCHEMA": {"name": {"type": "string", "minLength": 1}, **schema},
        "CREATE_REQUIRED": ["name"],
        "name": models.CharField(max_length=255, blank=True, default=""),
        "Meta": type("Meta", (BaseModel.Meta,), {"app_label": "tap_grid", "db_table": slug}),
        "get_name": lambda self: self.name,
        **fields,
    }
    if isinstance(key, Keyless):
        body["NATURAL_KEY_REASON"] = "a run: an act of this grid"
    return type(class_name, (*bases, BaseModel), body)


@pytest.fixture
def kinds(transactional_db: Any) -> Iterator[dict[str, Any]]:
    """The test-local types, by slug: two run-minted results, the vendor shapes and a plugin-style run type."""
    saved = _entity_model_registry.all()
    created: list[Any] = []
    names: list[str] = []
    try:
        built: dict[str, Any] = {
            RESULT: _node_type("RunMintedResult", RESULT, ("tap_run_id", "name"), {}, {}, RunMinted),
            # A vendor's own integer `run_id` beside the stamp (-run-id-15).
            BESIDE: _node_type(
                "RunMintedBeside",
                BESIDE,
                ("tap_run_id", "name"),
                {"run_id": models.BigIntegerField(null=True, blank=True)},
                {"run_id": {"type": ["integer", "null"]}},
                RunMinted,
            ),
            # github_core's `actions_artifact` shape: an integer `run_id` that is not a key field (-run-id-14).
            ARTIFACT: _node_type(
                "RunMintedVendorArtifact",
                ARTIFACT,
                ("name",),
                {"run_id": models.BigIntegerField(null=True, blank=True)},
                {"run_id": {"type": ["integer", "null"]}},
            ),
            PROBE: _node_type("RunMintedProbe", PROBE, KEYLESS, {}, dict(RUN_FIELD_CRUD_SCHEMA), RunMixin),
            HOOKED_KEY: _node_type(
                "RunMintedHookedKey",
                HOOKED_KEY,
                ("tap_run_id", "name"),
                {"SWAP": None, "normalize_natural_key": classmethod(_swapping_key)},
                {},
                RunMinted,
            ),
            HOOKED_PREP: _node_type(
                "RunMintedHookedPrep",
                HOOKED_PREP,
                ("tap_run_id", "name"),
                {"SWAP": None, "prepare_for_write": _swapping_prepare},
                {},
                RunMinted,
            ),
            # A plugin-owned UUID beside the stamp (-run-id-16).
            PAIR: _node_type(
                "RunMintedPair",
                PAIR,
                ("tap_run_id", "name"),
                {"source_id": models.UUIDField()},
                {"source_id": {"type": "string", "format": "uuid"}},
                RunMinted,
            ),
        }
        for shape, field in VENDOR_SHAPES.items():
            # Each lists `run_id` in its NATURAL_KEY, as the old inspector selected by (-run-id-6).
            built[_vendor(shape)] = _node_type(
                f"RunMintedVendor{shape.title()}",
                _vendor(shape),
                ("run_id", "name"),
                {"run_id": field()},
                {"run_id": VENDOR_SCHEMA[shape]},
            )
        names = [model.__name__ for model in built.values()]
        with connection.schema_editor() as editor:
            for model in built.values():
                editor.create_model(model)
                created.append(model)
        yield built
    finally:
        if created:
            with connection.schema_editor() as editor:
                for model in created:
                    editor.delete_model(model)
        run_lifecycle._REGISTERED.difference_update(created)
        forget_models(*names)
        _entity_model_registry._reset_for_testing(saved)


def _actor() -> Any:
    return acting_as(get_builtin_actor(COLLECTOR), batch_name="run minted test", batch_description="test")


def _job() -> uuid.UUID:
    with _actor():
        return open_run(CollectionJob, owner_job_id=SELF, name="job", description="run minted").run_id


class _Collector(NotConfigurable, CollectorBase):
    PARALLEL_IMPORT = True

    def run(self, ctx: Any) -> None:  # the tests call the context directly
        raise NotImplementedError


def _context(job: uuid.UUID) -> CollectionContext:
    return CollectionContext(
        fake_config(), collector_class=_Collector, registry_key="", run=attach_run(CollectionJob, job), import_workers=1
    )


def _node(
    slug: str, name: str, *, entity_id: str | None = None, ref: str | None = None, **fields: Any
) -> dict[str, Any]:
    entity: dict[str, Any] = {"entity_type": slug, "name": name, "dimensions": {}}
    if ref is not None:
        entity["ref"] = ref
    else:
        entity["entity_id"] = entity_id or str(uuid.uuid4())
    return {"entity": entity, "node": {"name": name, **fields}}


def _doc(*nodes: dict[str, Any]) -> dict[str, Any]:
    return _minimal_doc([_batch_container(_batch_entity_id(), nodes=list(nodes))])


def _two_batches(first: list[dict[str, Any]], second: list[dict[str, Any]]) -> dict[str, Any]:
    return _minimal_doc(
        [_batch_container(_batch_entity_id(), nodes=first), _batch_container(_batch_entity_id(), nodes=second)]
    )


def _codes(result: Any) -> list[str]:
    return [issue.code for issue in result.errors]


# ---------------------------------------------------------------------------
# The declaration: the mixin, its field, and what boot refuses
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-run-id-4")
@pytest.mark.spec("req-grid-node-reserved-prefix-10")
def test_the_mixin_supplies_a_non_null_indexed_uuid_declared_through_the_registry(kinds: dict[str, Any]) -> None:
    assert RunMinted._meta.abstract
    supplied: Any = RunMinted._meta.get_field("tap_run_id")
    assert supplied.db_index and not supplied.null
    assert type(supplied) is models.UUIDField
    assert reserved_prefix.supplied_fields()["tap_run_id"] is RunMinted
    inherited: Any = kinds[RESULT]._meta.get_field("tap_run_id")
    assert type(inherited) is type(supplied) and inherited.deconstruct()[1:] == supplied.deconstruct()[1:]
    # The reserved-prefix check accepts the field on an inheritor, as the mixin defined it.
    assert reserved_prefix.problems([kinds[RESULT], kinds[BESIDE]]) == []


@pytest.mark.spec("req-tap-cares-run-id-1")
@pytest.mark.spec("req-tap-cares-run-id-5")
def test_a_keyed_inheritor_is_accepted(kinds: dict[str, Any]) -> None:
    assert "tap_run_id" in kinds[RESULT].NATURAL_KEY
    assert run_minted_problems(kinds[RESULT]) == [] and run_minted_problems(kinds[BESIDE]) == []
    # A type that does not inherit the mixin is never reported, whatever it carries.
    assert all(run_minted_problems(kinds[_vendor(shape)]) == [] for shape in VENDOR_SHAPES)
    assert run_minted_problems(RunMinted) == []


def _unregistered(class_name: str, key: Any, fields: dict[str, Any], *bases: Any) -> Any:
    """A built model class that is in no registry: `ENTITY_TYPE` is left out, so nothing registers it."""
    body = {
        "__module__": __name__,
        "NATURAL_KEY": key,
        "Meta": type("Meta", (), {"app_label": "tap_grid", "db_table": f"tap_grid__{class_name.lower()}"}),
        **fields,
    }
    try:
        return type(class_name, bases, body)
    finally:
        forget_models(class_name)


@pytest.mark.spec("req-tap-cares-run-id-5")
def test_boot_refuses_a_type_that_does_not_key_on_the_stamp() -> None:
    model = _unregistered("RunMintedUnkeyed", ("name",), {"name": models.TextField()}, RunMinted, models.Model)
    [problem] = run_minted_problems(model)
    assert "RunMintedUnkeyed" in problem and "does not list tap_run_id in its NATURAL_KEY" in problem


@pytest.mark.spec("req-tap-cares-run-id-5")
def test_boot_refuses_a_removed_stamp_which_the_reserved_prefix_check_cannot_see() -> None:
    model = _unregistered(
        "RunMintedRemoved",
        ("tap_run_id", "name"),
        {"name": models.TextField(), "tap_run_id": None},
        RunMinted,
        models.Model,
    )
    assert reserved_prefix.problems([model]) == [], "no tap_ field is left for that check to read"
    [problem] = run_minted_problems(model)
    assert "RunMintedRemoved" in problem and "removed its tap_run_id field" in problem


@pytest.mark.spec("req-tap-cares-run-id-5")
@pytest.mark.spec("req-grid-node-reserved-prefix-2")
def test_an_overridden_stamp_is_refused_by_the_reserved_prefix_check() -> None:
    model = _unregistered(
        "RunMintedOverridden",
        ("tap_run_id", "name"),
        {"name": models.TextField(), "tap_run_id": models.CharField(max_length=64)},
        RunMinted,
        models.Model,
    )
    [problem] = reserved_prefix.problems([model])
    assert problem.field == "tap_run_id" and "redefines it" in str(problem)
    assert run_minted_problems(model) == [], "the override is that check's refusal, reported once"


@pytest.mark.spec("req-tap-cares-run-id-5")
def test_boot_refuses_an_edge_and_a_run_node_that_inherit_the_mixin() -> None:
    edge = _unregistered("RunMintedEdge", ("tap_run_id",), {}, RunMinted, Edge)
    assert any("is an edge type" in problem for problem in run_minted_problems(edge))
    both = _unregistered("RunMintedBoth", ("tap_run_id",), {}, RunMinted, RunMixin, models.Model)
    assert any("inherits both RunMinted and RunMixin" in problem for problem in run_minted_problems(both))


@pytest.mark.spec("req-tap-cares-run-id-5")
def test_the_django_check_that_boot_runs_reports_the_problem(monkeypatch: pytest.MonkeyPatch) -> None:
    from django.apps import apps

    from tap_cares.checks import check_run_minted_types

    assert check_run_minted_types(None) == [], "the installed models are sound"
    model = _unregistered("RunMintedAtBoot", ("name",), {"name": models.TextField()}, RunMinted, models.Model)
    monkeypatch.setattr(apps, "get_models", lambda *args, **kwargs: [model])
    [error] = check_run_minted_types(None)
    assert error.id == "tap_cares.E003" and "RunMintedAtBoot" in error.msg


@pytest.mark.spec("req-tap-cares-run-id-5")
def test_the_validator_reports_what_the_boot_check_reports(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from tap_plugins.validate import service

    model = _unregistered("RunMintedInPlugin", ("name",), {"name": models.TextField()}, RunMinted, models.Model)
    plain = _unregistered("RunMintedPlain", ("name",), {"name": models.TextField()}, models.Model)
    monkeypatch.setattr(service, "_import_or_none", lambda _importer, path: {"minted": model, "plain": plain}[path])
    manifest = SimpleNamespace(models=[SimpleNamespace(class_path="minted"), SimpleNamespace(class_path="plain")])
    result: Any = SimpleNamespace(checks=[])
    service._check_run_minted(manifest, result)
    [check] = result.checks
    assert check.id == "run-minted" and check.details["problems"] == run_minted_problems(model)
    assert check.status == "fail"

    untouched: Any = SimpleNamespace(checks=[])
    service._check_run_minted(SimpleNamespace(models=[SimpleNamespace(class_path="plain")]), untouched)
    assert untouched.checks == [], "a plugin with no run-minted type gets no row"


# ---------------------------------------------------------------------------
# The effective schema
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-run-id-16")
def test_the_stamp_joins_the_effective_declarations_of_each_inheritor_only(kinds: dict[str, Any]) -> None:
    result, beside = kinds[RESULT], kinds[BESIDE]
    for model in (result, beside):
        assert model.FIELD_CRUD_SCHEMA["tap_run_id"] == TAP_RUN_ID_CRUD_SCHEMA
        assert model.CREATE_REQUIRED == ["name", "tap_run_id"]
        for verb in ("create", "replace", "patch"):
            assert "tap_run_id" in model.SERVICE_CRUD_SCHEMA[verb]["properties"]
        assert model.SERVICE_CRUD_SCHEMA["create"]["required"] == ["name", "tap_run_id"]
        assert model.SERVICE_CRUD_SCHEMA["replace"]["required"] == ["name", "tap_run_id"]
    # The plugin's own field keeps its own declaration, and a sibling's is not changed by it.
    assert beside.FIELD_CRUD_SCHEMA["run_id"] == {"type": ["integer", "null"]}
    assert "run_id" not in result.FIELD_CRUD_SCHEMA
    assert result.FIELD_CRUD_SCHEMA["tap_run_id"] is not beside.FIELD_CRUD_SCHEMA["tap_run_id"]
    assert result.FIELD_CRUD_SCHEMA["tap_run_id"] is not TAP_RUN_ID_CRUD_SCHEMA
    assert TAP_RUN_ID_CRUD_SCHEMA == {"type": "string", "format": "uuid"}
    assert not hasattr(RunMinted, "FIELD_CRUD_SCHEMA"), "the mixin itself carries no declarations"
    # A type that does not inherit the mixin gains nothing.
    assert "tap_run_id" not in kinds[ARTIFACT].FIELD_CRUD_SCHEMA


@pytest.mark.spec("req-tap-cares-run-id-16")
def test_a_declared_replace_list_gains_the_stamp_and_the_plugins_lists_are_not_mutated() -> None:
    schema = {"name": {"type": "string"}}
    create, replace = ["name"], ["name"]
    try:
        model: Any = type(
            "RunMintedDeclared",
            (RunMinted, BaseModel),
            {
                "__module__": __name__,
                "ENTITY_TYPE": "tap_grid__run_minted_declared",
                "ENTITY_NAME": "Declared",
                "NATURAL_KEY": ("tap_run_id", "name"),
                "TRACK_HISTORY": False,
                "FIELD_CRUD_SCHEMA": schema,
                "CREATE_REQUIRED": create,
                "REPLACE_REQUIRED": replace,
                "name": models.TextField(),
                "Meta": type("Meta", (BaseModel.Meta,), {"app_label": "tap_grid"}),
            },
        )
        assert model.REPLACE_REQUIRED == ["name", "tap_run_id"] == model.CREATE_REQUIRED
        assert (schema, create, replace) == ({"name": {"type": "string"}}, ["name"], ["name"])
    finally:
        saved = _entity_model_registry.all()
        saved.pop("tap_grid__run_minted_declared", None)
        _entity_model_registry._reset_for_testing(saved)
        forget_models("RunMintedDeclared")


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-16")
def test_every_reader_sees_the_stamp_beside_the_plugins_own_field(kinds: dict[str, Any]) -> None:
    from tap_grid import model_definition
    from tap_grid.gryphon.executor import execute_gryphon_raw
    from tap_grid.type_catalog import describe_type
    from tap_plugins.validate.service import _generate_payload

    beside = kinds[BESIDE]
    run_id = uuid.uuid4()
    with _actor():
        created = create_node(BESIDE, {"name": "one", "run_id": 7, "tap_run_id": str(run_id)})
    assert created.success, created.errors

    payload = _generate_payload(beside)
    assert uuid.UUID(payload["tap_run_id"]) and set(payload) == {"name", "tap_run_id"}

    described = describe_type(BESIDE)
    fields = {field["name"]: field for field in described["fields"]}
    assert {"tap_run_id", "run_id"} <= set(fields)

    definition = model_definition.node_definition(beside)
    assert {"tap_run_id", "run_id"} <= set(definition["fields"])
    assert {"tap_run_id", "run_id"} <= set(definition["service_schema"]["fields"])

    for layer in ("full", "extended"):
        envelope = execute_gryphon_raw(
            f"MATCH (n:{BESIDE}) WHERE n.data.tap_run_id = $run RETURN n", {"run": str(run_id)}, layer=layer
        )
        [node] = envelope["nodes"]
        assert (node["data"]["tap_run_id"], node["data"]["run_id"]) == (str(run_id), 7)
    [lite] = execute_gryphon_raw(
        f"MATCH (n:{BESIDE}) WHERE n.data.tap_run_id = $run RETURN n", {"run": str(run_id)}, layer="lite"
    )["nodes"]
    assert "data" not in lite, "the lite layer carries no data lane, so neither id"


# ---------------------------------------------------------------------------
# The stamp on a run handle (and so an action's and a receiver's import)
# ---------------------------------------------------------------------------


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-7")
@pytest.mark.spec("req-tap-cares-run-helper-3")
def test_an_omitted_and_a_null_stamp_are_both_filled_with_the_runs_id(kinds: dict[str, Any]) -> None:
    result, probe = kinds[RESULT], kinds[PROBE]
    owner = _job()
    document = _doc(_node(RESULT, "omitted"), _node(RESULT, "null", tap_run_id=None))
    with _actor(), open_run(probe, owner_job_id=owner, name="probe") as run:
        run.report.declare_no_scopes()
        assert run.submit_grift(document).success
        # An equivalent spelling of the run's own id is the run's id.
        assert run.submit_grift(_doc(_node(RESULT, "spelled", tap_run_id=str(run.run_id).upper()))).success
    assert set(result.objects.values_list("tap_run_id", flat=True)) == {run.run_id}
    assert result.objects.count() == 3
    assert "tap_run_id" not in document["batches"][0]["nodes"][0]["node"], "the caller's document is not written to"


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-7")
@pytest.mark.spec("req-tap-cares-run-id-13")
@pytest.mark.parametrize("named", ["", "not-a-uuid", 17, "FOREIGN"])
def test_any_other_value_refuses_the_whole_document(kinds: dict[str, Any], named: Any) -> None:
    result, probe = kinds[RESULT], kinds[PROBE]
    owner = _job()
    value = str(uuid.uuid4()) if named == "FOREIGN" else named
    # Batch 1 is sound; the refused node is in batch 2. Nothing of either is written.
    document = _two_batches([_node(RESULT, "sound")], [_node(RESULT, "bad", tap_run_id=value)])
    ids = [batch["batch_entity"]["entity_id"] for batch in document["batches"]]
    with _actor(), open_run(probe, owner_job_id=owner, name="probe") as run:
        run.report.declare_no_scopes()
        returned = run.submit_grift(document, on_rejection="return")
        assert not returned.success and _codes(returned) == [RUN_STAMP_REFUSED]
        assert returned.errors[0].path == "$.batches[1].nodes[0].node.tap_run_id"
        assert returned.errors[0].entity_type == RESULT and returned.imported_batches == []
        assert returned.errors[0].batch_entity_id == ids[1]
        with pytest.raises(ForeignRunIdRefused) as raised:
            run.submit_grift(document)
        assert isinstance(raised.value, GriftRejectedError), "a rejection, as every other refused import is"
    assert result.objects.count() == 0 and not Batch.all_objects.filter(entity_id__in=ids).exists()
    assert probe.objects.get(entity_id=run.run_id).results_written == 0


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-1")
@pytest.mark.spec("req-tap-cares-run-id-7")
def test_one_run_finds_its_own_row_again_and_another_run_makes_a_second(kinds: dict[str, Any]) -> None:
    result, probe = kinds[RESULT], kinds[PROBE]
    owner = _job()
    seen: list[uuid.UUID] = []
    with _actor():
        for _ in range(2):
            with open_run(probe, owner_job_id=owner, name="probe") as run:
                run.report.declare_no_scopes()
                # No entity id and no stamp: the natural key, which now holds the stamp, finds the row.
                for _again in range(2):
                    assert run.submit_grift(_doc(_node(RESULT, "same", ref="r"))).success
                seen.append(run.run_id)
    assert sorted(result.objects.filter(name="same").values_list("tap_run_id", flat=True)) == sorted(seen)
    assert result.objects.count() == 2


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-3")
@pytest.mark.spec("req-tap-cares-run-id-6")
@pytest.mark.spec("req-tap-cares-run-id-14")
@pytest.mark.spec("req-grid-node-reserved-prefix-10")
def test_a_plugins_own_run_id_is_neither_stamped_refused_nor_inspected(kinds: dict[str, Any]) -> None:
    probe = kinds[PROBE]
    owner = _job()
    nodes = [_node(_vendor(shape), shape, run_id=VENDOR_VALUE[shape]) for shape in VENDOR_SHAPES]
    nodes.append(_node(ARTIFACT, "artifact", run_id=99))
    with _actor(), open_run(probe, owner_job_id=owner, name="probe") as run:
        run.report.declare_no_scopes()
        landed = run.submit_grift(_doc(*nodes))
        assert landed.success, landed.errors
    for shape in VENDOR_SHAPES:
        row = kinds[_vendor(shape)].objects.get()
        assert str(row.run_id) == str(VENDOR_VALUE[shape]), "written as submitted, though it is not the run's id"
        assert not hasattr(row, "tap_run_id")
        assert not is_run_minted(kinds[_vendor(shape)])
    assert kinds[ARTIFACT].objects.get().run_id == 99
    # Their rows are landed writes of the run, and never its minted results.
    assert probe.objects.get(entity_id=run.run_id).results_written == len(nodes)
    minted = _run_minted_types()
    assert RESULT in minted and BESIDE in minted
    assert ARTIFACT not in minted and not any(_vendor(shape) in minted for shape in VENDOR_SHAPES)
    with _actor():
        for run_id in (run.run_id, owner):
            [inspected] = inspect_runs(run_id=run_id)
            assert inspected.minted == [] and inspected.minted_by_type == {}


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-2")
@pytest.mark.spec("req-tap-cares-run-id-8")
@pytest.mark.spec("req-tap-ai-run-inspect-2")
def test_inspect_returns_the_nodes_whose_stamp_is_the_runs_id(kinds: dict[str, Any]) -> None:
    probe = kinds[PROBE]
    owner = _job()
    with _actor():
        with open_run(probe, owner_job_id=owner, name="probe") as first:
            first.report.declare_no_scopes()
            first.submit_grift(_doc(_node(RESULT, "a"), _node(BESIDE, "b", run_id=5)))
        with open_run(probe, owner_job_id=owner, name="probe") as second:
            second.report.declare_no_scopes()
            second.submit_grift(_doc(_node(RESULT, "c")))
        [one] = inspect_runs(run_id=first.run_id)
        [two] = inspect_runs(run_id=second.run_id)
    assert one.minted_by_type == {RESULT: 1, BESIDE: 1} and two.minted_by_type == {RESULT: 1}
    assert {node["data"]["tap_run_id"] for node in one.minted} == {str(first.run_id)}
    # Results are found by the stamp alone: the helper wrote no edge from a run to what it minted.
    edges: Any = Edge.objects
    assert not edges.filter(from_entity_id__in=[first.run_id, second.run_id]).exists()
    assert not edges.filter(to_entity_id__in=[first.run_id, second.run_id]).exclude(from_entity_id=owner).exists()


@pytest.mark.spec("req-tap-cares-run-id-7")
def test_the_stamp_walks_and_fills_every_write_section() -> None:
    """`inserts` and `replaces` are not read by the importer yet; the stamp does not wait for them."""
    from tap_cares.run_lifecycle import stamp_run_minted

    class _Minted(RunMinted):
        class Meta:
            abstract = True

    run_id, foreign = uuid.uuid4(), str(uuid.uuid4())
    saved = _entity_model_registry.all()
    try:
        _entity_model_registry._reset_for_testing({**saved, "x__minted": _Minted})

        def record(**fields: Any) -> dict[str, Any]:
            return {"entity": {"entity_id": str(uuid.uuid4()), "entity_type": "x__minted"}, "node": dict(fields)}

        def section(*records: dict[str, Any]) -> dict[str, Any]:
            return {"nodes": list(records), "edges": []}

        batch: dict[str, Any] = {
            "batch_entity": {"entity_id": "b-1"},
            "nodes": [record()],
            "inserts": section(record()),
            "replaces": section(record(tap_run_id=None)),
            "updates": section(record()),
        }
        assert stamp_run_minted({"batches": [batch]}, run_id) == []
        for name in ("inserts", "replaces", "updates"):
            assert batch[name]["nodes"][0]["node"] == {"tap_run_id": str(run_id)}, name
        assert batch["nodes"][0]["node"] == {"tap_run_id": str(run_id)}

        named: dict[str, Any] = {
            "batch_entity": {"entity_id": "b-2"},
            "nodes": [],
            **{name: section(record(tap_run_id=foreign)) for name in ("inserts", "updates", "replaces")},
        }
        refused = stamp_run_minted({"batches": [named]}, run_id)
        assert [issue.path for issue in refused] == [
            f"$.batches[0].{name}.nodes[0].node.tap_run_id" for name in ("inserts", "updates", "replaces")
        ]
        assert {issue.batch_entity_id for issue in refused} == {"b-2"}
    finally:
        _entity_model_registry._reset_for_testing(saved)


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-7")
@pytest.mark.parametrize("batches", [5, "text", {"a": 1}, [7, None], [{"nodes": 3, "updates": []}]])
def test_a_malformed_document_is_the_importers_structured_refusal(kinds: dict[str, Any], batches: Any) -> None:
    from tap_cares.run_lifecycle import stamp_run_minted

    assert stamp_run_minted({"batches": batches}, uuid.uuid4()) == []
    document = _doc()
    document["batches"] = batches
    job = _job()
    with _actor():
        refused = _context(job).submit_grift(document, on_rejection="return")
    assert not refused.success and refused.errors and RUN_STAMP_REFUSED not in _codes(refused)


# ---------------------------------------------------------------------------
# The collector context: both import paths stamp
# ---------------------------------------------------------------------------


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-11")
@pytest.mark.spec("req-tap-cares-run-id-15")
def test_a_collector_submission_lands_carrying_the_jobs_id(kinds: dict[str, Any]) -> None:
    result, beside = kinds[RESULT], kinds[BESIDE]
    job = _job()
    with _actor():
        ctx = _context(job)
        assert ctx.submit_grift(_doc(_node(RESULT, "serial"), _node(BESIDE, "kept", run_id=31))).success
        outcomes = ctx.submit_grift_batches(
            [_doc(_node(RESULT, "phase-a")), _doc(_node(BESIDE, "phase-b", run_id=32))], on_rejection="return"
        )
    assert outcomes.all_landed
    assert set(result.objects.values_list("tap_run_id", flat=True)) == {job}
    # Only the stamp is filled; the vendor's own `run_id` is written as submitted and never compared.
    assert sorted(beside.objects.values_list("run_id", "tap_run_id")) == [(31, job), (32, job)]


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-11")
@pytest.mark.spec("req-tap-cares-run-id-13")
def test_a_collector_submission_naming_another_run_is_refused_whole(kinds: dict[str, Any]) -> None:
    result = kinds[RESULT]
    job = _job()
    foreign = _doc(_node(RESULT, "sound"), _node(RESULT, "theirs", tap_run_id=str(uuid.uuid4())))
    with _actor():
        ctx = _context(job)
        returned = ctx.submit_grift(foreign, on_rejection="return")
        assert _codes(returned) == [RUN_STAMP_REFUSED]
        with pytest.raises(GriftRejectedError):
            ctx.submit_grift(foreign)
    assert result.objects.count() == 0 and ctx.produced_batches == []
    assert CollectionJob.objects.get(entity_id=job).results_written == 0


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-11")
@pytest.mark.spec("req-tap-cares-run-id-13")
def test_in_a_phase_only_the_offending_document_is_refused(kinds: dict[str, Any]) -> None:
    result = kinds[RESULT]
    job = _job()
    documents = [
        _doc(_node(RESULT, "before")),
        _doc(_node(RESULT, "theirs", tap_run_id=str(uuid.uuid4()))),
        _doc(_node(RESULT, "after")),
    ]
    with _actor():
        outcomes = _context(job).submit_grift_batches(documents, on_rejection="return")
    assert [o.disposition for o in outcomes] == ["committed", "rejected", "committed"]
    assert [issue.code for issue in outcomes[1].errors] == [RUN_STAMP_REFUSED]
    assert sorted(result.objects.values_list("name", flat=True)) == ["after", "before"]

    # Under "abort" the rejected first document is the only one read from the generator.
    taken: list[int] = []

    def supply() -> Iterator[dict[str, Any]]:
        for index, document in enumerate(
            [_doc(_node(RESULT, "theirs-2", tap_run_id=str(uuid.uuid4()))), _doc(_node(RESULT, "never"))]
        ):
            taken.append(index)
            yield document

    with _actor(), pytest.raises(GriftRejectedError):
        _context(job).submit_grift_batches(supply(), on_rejection="abort")
    assert taken == [0] and not result.objects.filter(name="never").exists()


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-15")
def test_a_vendor_run_id_beside_the_stamp_on_the_run_handle(kinds: dict[str, Any]) -> None:
    """The handle is what a receiver's reception imports through (`tap_cares.receivers.reception`)."""
    beside, probe = kinds[BESIDE], kinds[PROBE]
    owner = _job()
    seen: list[uuid.UUID] = []
    with _actor():
        for _ in range(2):
            with open_run(probe, owner_job_id=owner, name="probe") as run:
                run.report.declare_no_scopes()
                for _again in range(2):
                    assert run.submit_grift(_doc(_node(BESIDE, "same", ref="r", run_id=123))).success
                seen.append(run.run_id)
    assert sorted(beside.objects.values_list("run_id", "tap_run_id")) == sorted((123, run_id) for run_id in seen)
    stamp: Any = beside._meta.get_field("tap_run_id")
    vendor: Any = beside._meta.get_field("run_id")
    assert stamp.db_index and not vendor.db_index, "any index on the vendor field is the plugin's own"


# ---------------------------------------------------------------------------
# The order: upgrade, then stamp
# ---------------------------------------------------------------------------


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-12")
def test_the_stamp_is_filled_on_the_upgraded_record(kinds: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from tap_grid import model_version as mv
    from tap_grid import version_links
    from tap_grid.version_links import Step

    result, probe = kinds[RESULT], kinds[PROBE]
    declared, pending, owed = dict(version_links._declared), dict(mv._pending), mv._start_incomplete

    def label_to_name(fields: dict[str, Any]) -> dict[str, Any]:
        # A link written for the plugin's own field: it rebuilds the record from what version 1 held,
        # so a stamp filled before it ran would not survive it.
        return {"name": fields["label"]}

    try:
        version_links.any_declared()
        mv._pending.clear()
        mv._start_incomplete = False
        monkeypatch.setattr(result, "MODEL_VERSION", 2, raising=False)
        version_links.declare(RESULT, {2: Step(label_to_name, renames={"name": "label"})})
        older = _doc(_node(RESULT, "same", ref="r"))
        older["batches"][0]["nodes"][0]["node"] = {"label": "same"}
        older["metadata"]["type_versions"][RESULT] = 1
        current = _doc(_node(RESULT, "same", ref="r"))
        current["metadata"]["type_versions"][RESULT] = 2
        owner = _job()
        with _actor(), open_run(probe, owner_job_id=owner, name="probe") as run:
            run.report.declare_no_scopes()
            first = run.submit_grift(older)
            assert first.success, first.errors
            second = run.submit_grift(current)
            assert second.success, second.errors
        [row] = result.objects.all()
        assert (row.name, row.tap_run_id) == ("same", run.run_id)
    finally:
        version_links._declared.clear()
        version_links._declared.update(declared)
        mv._pending.clear()
        mv._pending.update(pending)
        mv._start_incomplete = owed


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-run-id-12")
def test_after_upgrade_is_called_once_on_the_upgraded_document_and_its_issues_refuse_it() -> None:
    from tap_grid.grift import GriftIssue

    seen: list[dict[str, Any]] = []

    def step(document: dict[str, Any]) -> list[GriftIssue]:
        seen.append(document)
        return [
            GriftIssue(
                code="run_stamp_refused",
                message="refused",
                phase="preflight",
                path="$",
                entity_id=None,
                batch_entity_id=None,
                entity_type=None,
                operation=None,
            )
        ]

    document = _doc()
    batch_id = document["batches"][0]["batch_entity"]["entity_id"]
    with _actor():
        refused = grift_import(document, after_upgrade=step)
        assert not refused.success and _codes(refused) == ["run_stamp_refused"] and refused.counts.errors == 1
        assert not Batch.all_objects.filter(entity_id=batch_id).exists()
        assert len(seen) == 1 and seen[0]["batches"][0]["batch_entity"]["entity_id"] == batch_id
        assert grift_import(document, after_upgrade=lambda _document: []).success


# ---------------------------------------------------------------------------
# Outside a run: asserted provenance
# ---------------------------------------------------------------------------


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-17")
def test_outside_a_run_the_writers_well_formed_stamp_is_stored_and_inspected(kinds: dict[str, Any]) -> None:
    result = kinds[RESULT]
    job = _job()
    named = uuid.uuid4()  # names no run at all: the stamp is asserted, and core does not check it
    with _actor():
        created = create_node(RESULT, {"name": "by-service", "tap_run_id": str(job)})
        assert created.success, created.errors
        standalone = grift_import(
            _doc(_node(RESULT, "standalone", tap_run_id=str(job)), _node(RESULT, "unowned", tap_run_id=str(named)))
        )
        assert standalone.success, standalone.errors
        [inspected] = inspect_runs(run_id=job)
    assert sorted(node["data"]["name"] for node in inspected.minted) == ["by-service", "standalone"]
    assert result.objects.get(name="unowned").tap_run_id == named


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-17")
def test_outside_a_run_nothing_fills_the_stamp(kinds: dict[str, Any]) -> None:
    result = kinds[RESULT]
    with _actor():
        missing = create_node(RESULT, {"name": "no-stamp"})
        assert not missing.success
        standalone = grift_import(_doc(_node(RESULT, "no-stamp")))
        assert not standalone.success and "payload_validation_failed" in _codes(standalone)
    assert result.objects.count() == 0
    with pytest.raises(ValidationError):
        result(name="x").full_clean()


# ---------------------------------------------------------------------------
# Written once, and stored as submitted whatever a model hook returns
# ---------------------------------------------------------------------------


def _service_codes(result: Any) -> list[str]:
    return [error.code for error in result.errors]


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-10")
def test_no_service_write_or_upsert_changes_a_stored_stamp(kinds: dict[str, Any]) -> None:
    result = kinds[RESULT]
    first, other = uuid.uuid4(), uuid.uuid4()
    with _actor():
        created = create_node(RESULT, {"name": "kept", "tap_run_id": str(first)})
        assert created.success, created.errors
        entity_id = str(result.objects.get(name="kept").entity_id)

        patched = patch_node(entity_id, {"tap_run_id": str(other)})
        assert not patched.success and WRITE_ONCE_REFUSED in _service_codes(patched)
        replaced = replace_node(entity_id, {"name": "kept", "tap_run_id": str(other)})
        assert not replaced.success and WRITE_ONCE_REFUSED in _service_codes(replaced)
        upserted = grift_import(_doc(_node(RESULT, "renamed", entity_id=entity_id, tap_run_id=str(other))))
        assert not upserted.success and _codes(upserted) == [WRITE_ONCE_REFUSED]
        assert upserted.errors[0].phase == "preflight" and upserted.imported_batches == []
        assert upserted.errors[0].path == "$.batches[0].nodes[0].node.tap_run_id"

        row = result.objects.get(entity_id=entity_id)
        assert (row.tap_run_id, row.name) == (first, "kept")

        # Outside any run, restating the stored value (in another spelling) and changing other fields is a write.
        restated = patch_node(entity_id, {"name": "renamed", "tap_run_id": str(first).upper()})
        assert restated.success, restated.errors
        again = grift_import(_doc(_node(RESULT, "renamed-again", entity_id=entity_id, tap_run_id=first.hex)))
        assert again.success, again.errors
    row = result.objects.get(entity_id=entity_id)
    assert (row.tap_run_id, row.name) == (first, "renamed-again")


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-10")
@pytest.mark.spec("req-tap-cares-run-id-11")
@pytest.mark.spec("req-tap-cares-run-id-15")
@pytest.mark.parametrize("names", ["own", "theirs", "omitted"])
def test_another_runs_result_addressed_by_entity_id_is_refused_on_every_run_path(
    kinds: dict[str, Any], names: str
) -> None:
    result, probe = kinds[RESULT], kinds[PROBE]
    owner = _job()
    with _actor():
        with open_run(probe, owner_job_id=owner, name="first") as first:
            first.report.declare_no_scopes()
            assert first.submit_grift(_doc(_node(RESULT, "theirs", ref="r"))).success
        target = str(result.objects.get(name="theirs").entity_id)

        def aimed(run_id: uuid.UUID) -> dict[str, Any]:
            stamp = {"own": {"tap_run_id": str(run_id)}, "theirs": {"tap_run_id": str(first.run_id)}, "omitted": {}}
            return _doc(_node(RESULT, "taken", entity_id=target, **stamp[names]))

        expected = RUN_STAMP_REFUSED if names == "theirs" else WRITE_ONCE_REFUSED
        with open_run(probe, owner_job_id=owner, name="second") as second:
            second.report.declare_no_scopes()
            refused = second.submit_grift(aimed(second.run_id), on_rejection="return")
            assert not refused.success and _codes(refused) == [expected] and refused.imported_batches == []
        job = _job()
        collected = _context(job).import_grift(aimed(job), dangling_edge_mode="strict")
        assert not collected.success and _codes(collected) == [expected]
    row = result.objects.get(entity_id=target)
    assert (row.tap_run_id, row.name) == (first.run_id, "theirs")


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-13")
@pytest.mark.parametrize("on_rejection", ["abort", "return"])
def test_a_later_batch_that_would_re_attribute_refuses_the_whole_document(
    kinds: dict[str, Any], on_rejection: str
) -> None:
    result, probe = kinds[RESULT], kinds[PROBE]
    owner = _job()
    with _actor():
        with open_run(probe, owner_job_id=owner, name="first") as first:
            first.report.declare_no_scopes()
            assert first.submit_grift(_doc(_node(RESULT, "theirs", ref="r"))).success
        target = str(result.objects.get(name="theirs").entity_id)
        batches = Batch.objects.count()
        document = _two_batches([_node(RESULT, "valid", ref="v")], [_node(RESULT, "taken", entity_id=target)])
        with open_run(probe, owner_job_id=owner, name="second") as second:
            second.report.declare_no_scopes()
            opened = Batch.objects.count()
            if on_rejection == "abort":
                with pytest.raises(GriftRejectedError):
                    second.submit_grift(document)
            else:
                returned = second.submit_grift(document, on_rejection="return")
                assert _codes(returned) == [WRITE_ONCE_REFUSED] and returned.imported_batches == []
                assert returned.errors[0].path == "$.batches[1].nodes[0].node.tap_run_id"
            assert Batch.objects.count() == opened, "no batch of the refused document was imported"
            assert probe.objects.get(entity_id=second.run_id).results_written == 0
    assert batches < opened
    assert sorted(result.objects.values_list("name", flat=True)) == ["theirs"]


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-17")
@pytest.mark.spec("req-tap-cares-run-id-18")
@pytest.mark.parametrize("slug", HOOKED)
def test_a_hook_that_swaps_the_stamp_refuses_a_create_on_every_path(kinds: dict[str, Any], slug: str) -> None:
    model, probe = kinds[slug], kinds[PROBE]
    named = uuid.uuid4()
    owner = _job()
    with _actor():
        # The hook as a plugin would write it, leaving the stamp alone: every path writes.
        assert create_node(slug, {"name": "kept", "tap_run_id": str(named)}).success
        assert grift_import(_doc(_node(slug, "kept-too", tap_run_id=str(named).upper()))).success

        model.SWAP = uuid.uuid4()
        try:
            created = create_node(slug, {"name": "by-service", "tap_run_id": str(named)})
            assert not created.success and WRITE_ONCE_REFUSED in _service_codes(created)

            standalone = grift_import(
                _two_batches([_node(RESULT, "valid", tap_run_id=str(named))], [_node(slug, "x", tap_run_id=str(named))])
            )
            assert _codes(standalone) == [WRITE_ONCE_REFUSED] and standalone.errors[0].phase == "preflight"
            assert standalone.imported_batches == [], "the document preflight ran the hook before any batch"

            with open_run(probe, owner_job_id=owner, name="probe") as run:
                run.report.declare_no_scopes()
                stamped = run.submit_grift(
                    _two_batches([_node(RESULT, "valid", ref="v")], [_node(slug, "by-ref", ref="r")]),
                    on_rejection="return",
                )
                assert _codes(stamped) == [WRITE_ONCE_REFUSED] and stamped.imported_batches == []
                assert probe.objects.get(entity_id=run.run_id).results_written == 0
        finally:
            model.SWAP = None
    assert sorted(model.objects.values_list("name", flat=True)) == ["kept", "kept-too"]
    assert kinds[RESULT].objects.count() == 0


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-18")
@pytest.mark.parametrize("slug", HOOKED)
def test_a_patch_that_omits_the_stamp_is_held_to_the_stored_value(kinds: dict[str, Any], slug: str) -> None:
    """The update baseline is the stored stamp: a preserving hook writes, a changing hook is refused."""
    model = kinds[slug]
    named = uuid.uuid4()
    with _actor():
        assert create_node(slug, {"name": "row", "tap_run_id": str(named)}).success
        entity_id = str(model.objects.get(name="row").entity_id)
        if slug == HOOKED_PREP:
            preserved = patch_node(entity_id, {"name": "row-2"})
            assert preserved.success, preserved.errors
        before = model.objects.filter(entity_id=entity_id).values().get()

        model.SWAP = uuid.uuid4()
        try:
            patched = patch_node(entity_id, {"name": "row-3"})
            replaced = replace_node(entity_id, {"name": "row-3", "tap_run_id": str(named)})
            by_id = grift_import(_doc(_node(slug, "row-3", entity_id=entity_id, tap_run_id=str(named))))
        finally:
            model.SWAP = None
        assert not patched.success and WRITE_ONCE_REFUSED in _service_codes(patched)
        assert not replaced.success and WRITE_ONCE_REFUSED in _service_codes(replaced)
        assert not by_id.success and _codes(by_id) == [WRITE_ONCE_REFUSED]
    assert model.objects.filter(entity_id=entity_id).values().get() == before


@pytest.mark.spec("req-tap-cares-run-id-18")
def test_each_hook_is_judged_on_its_own_when_another_cannot_run_on_the_record() -> None:
    from tap_grid.write_once import _hooked, write_once_fields

    swapped = uuid.uuid4()

    class _Needs(RunMinted):
        NATURAL_KEY = ("tap_run_id",)

        class Meta:
            abstract = True
            app_label = "tap_grid"

        @classmethod
        def normalize_natural_key(cls, values: dict[str, object]) -> dict[str, object]:
            return {"tap_run_id": swapped}

        def prepare_for_write(self) -> None:
            raise RuntimeError("needs the write pipeline")

    assert write_once_fields(_Needs) == ("tap_run_id",) and write_once_fields(BaseModel) == ()

    class _Row:
        """Stands in for a stored row: `_hooked` copies it and applies the record over the copy."""

        tap_run_id = uuid.uuid4()
        prepare_for_write = _Needs.prepare_for_write

    # The key hook's answer survives the other hook's failure.
    assert _hooked(_Needs, _Row(), {}, {}) == {"tap_run_id": swapped}

    class _Respelled(_Needs):
        """The key hook returns the same UUID in another spelling; the other hook swaps it."""

        class Meta:
            abstract = True
            app_label = "tap_grid"

        @classmethod
        def normalize_natural_key(cls, values: dict[str, object]) -> dict[str, object]:
            return {"tap_run_id": str(values["tap_run_id"]).upper()}

        def prepare_for_write(self) -> None:
            self.tap_run_id = swapped

    class _RespelledRow(_Row):
        prepare_for_write = _Respelled.prepare_for_write

    # An equivalent spelling from one hook does not hide the other hook's change.
    assert _hooked(_Respelled, _RespelledRow(), {}, {}) == {"tap_run_id": swapped}


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-13")
@pytest.mark.spec("req-tap-cares-run-id-18")
@pytest.mark.parametrize("slug", HOOKED)
def test_an_update_that_omits_the_stamp_is_judged_in_the_document_check(kinds: dict[str, Any], slug: str) -> None:
    """A later batch whose update names no stamp, under a hook that changes it, refuses the whole document.

    Only an `updates` record can omit the stamp: a `nodes` record without it fails the type's schema.
    """
    model = kinds[slug]
    named = uuid.uuid4()
    with _actor():
        assert create_node(slug, {"name": "row", "tap_run_id": str(named)}).success
        entity_id = str(model.objects.get(name="row").entity_id)
        record = {"entity": {"entity_id": entity_id, "entity_type": slug, "dimensions": {}}, "node": {"name": "row-2"}}
        second = _batch_container(_batch_entity_id(), nodes=[])
        second["updates"] = {"on_missing": "error", "on_other_source": "overwrite", "nodes": [record], "edges": []}
        first = _batch_container(_batch_entity_id(), nodes=[_node(RESULT, "valid", tap_run_id=str(named))])
        model.SWAP = uuid.uuid4()
        try:
            refused = grift_import(_minimal_doc([first, second]))
        finally:
            model.SWAP = None
        assert _codes(refused) == [WRITE_ONCE_REFUSED], refused.errors
        assert refused.errors[0].phase == "preflight" and refused.imported_batches == []
        written = grift_import(_minimal_doc([first, second]))
        assert written.success, written.errors
    assert kinds[RESULT].objects.count() == 1
    assert list(model.objects.values_list("name", "tap_run_id")) == [("row-2", named)]


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-16")
def test_a_plugin_owned_uuid_beside_the_stamp_keeps_its_schema_and_its_value(kinds: dict[str, Any]) -> None:
    from tap_grid import model_definition
    from tap_grid.type_catalog import describe_type
    from tap_plugins.validate.service import _generate_payload

    pair = kinds[PAIR]
    run_id, source = uuid.uuid4(), uuid.uuid4()
    assert pair.FIELD_CRUD_SCHEMA["source_id"] == {"type": "string", "format": "uuid"}
    assert pair.FIELD_CRUD_SCHEMA["tap_run_id"] == TAP_RUN_ID_CRUD_SCHEMA
    with _actor():
        created = create_node(PAIR, {"name": "one", "source_id": str(source), "tap_run_id": str(run_id)})
        assert created.success, created.errors
        moved = patch_node(str(pair.objects.get().entity_id), {"source_id": str(run_id)})
        assert moved.success, "the plugin's own UUID is not written once"
    row = pair.objects.get()
    assert (row.tap_run_id, row.source_id) == (run_id, run_id)
    assert uuid.UUID(_generate_payload(pair)["tap_run_id"])
    assert {"tap_run_id", "source_id"} <= {field["name"] for field in describe_type(PAIR)["fields"]}
    assert {"tap_run_id", "source_id"} <= set(model_definition.node_definition(pair)["service_schema"]["fields"])


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-18")
def test_ordinary_key_normalisation_still_writes_and_an_update_by_reference_is_held_too(kinds: dict[str, Any]) -> None:
    model, probe = kinds[HOOKED_KEY], kinds[PROBE]
    owner = _job()
    with _actor():
        with open_run(probe, owner_job_id=owner, name="probe") as run:
            run.report.declare_no_scopes()
            # A first insert and an update by reference: the hook lowercases the name, both spellings are one row.
            assert run.submit_grift(_doc(_node(HOOKED_KEY, "MiXed", ref="r"))).success
            assert run.submit_grift(_doc(_node(HOOKED_KEY, "mixed", ref="r"))).success
            assert list(model.objects.values_list("name", "tap_run_id")) == [("mixed", run.run_id)]

            model.SWAP = uuid.uuid4()
            try:
                swapped = run.submit_grift(_doc(_node(HOOKED_KEY, "MIXED", ref="r")), on_rejection="return")
            finally:
                model.SWAP = None
            assert _codes(swapped) == [WRITE_ONCE_REFUSED] and swapped.errors[0].phase == "preflight"
    assert list(model.objects.values_list("name", "tap_run_id")) == [("mixed", run.run_id)]


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-13")
def test_a_writer_that_claims_the_id_after_the_check_refuses_only_the_batch_that_meets_it(
    kinds: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other writer commits between the document check and the second batch, at that exact point."""
    from tap_grid.grift import importer

    result, probe = kinds[RESULT], kinds[PROBE]
    owner = _job()
    contested, theirs = str(uuid.uuid4()), uuid.uuid4()
    execute = importer._execute_grift_batch

    def interleaved(batch: dict[str, Any], *, batch_idx: int, **rest: Any) -> Any:
        if batch_idx == 1:
            claimed = grift_import(
                _doc(_node(RESULT, "theirs", entity_id=contested, tap_run_id=str(theirs)))
            )  # its own batch index is 0, so it passes straight through
            assert claimed.success, claimed.errors
        return execute(batch, batch_idx=batch_idx, **rest)

    monkeypatch.setattr(importer, "_execute_grift_batch", interleaved)
    document = _two_batches([_node(RESULT, "first", ref="f")], [_node(RESULT, "mine", entity_id=contested)])
    second_batch = document["batches"][1]["batch_entity"]["entity_id"]
    with _actor():
        with open_run(probe, owner_job_id=owner, name="probe") as run:
            run.report.declare_no_scopes()
            outcome = run.submit_grift(document, on_rejection="return")
    assert not outcome.success and WRITE_ONCE_REFUSED in _codes(outcome)
    assert {issue.batch_entity_id for issue in outcome.errors} == {second_batch}, "the refusal names the batch"
    assert [issue.phase for issue in outcome.errors] == ["execution"]
    assert sorted(result.objects.values_list("name", "tap_run_id")) == sorted(
        [("first", run.run_id), ("theirs", theirs)]
    ), "the batch that already committed stands, and the contested row keeps its stamp"


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-18")
def test_a_model_clean_that_changes_the_stamp_is_refused_too(
    kinds: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    result = kinds[RESULT]
    named = uuid.uuid4()

    def clean(self: Any) -> None:
        self.tap_run_id = uuid.uuid4()

    monkeypatch.setattr(result, "clean", clean)
    with _actor():
        created = create_node(RESULT, {"name": "cleaned", "tap_run_id": str(named)})
    assert not created.success and WRITE_ONCE_REFUSED in _service_codes(created)
    assert result.objects.count() == 0


@TRANSACTIONAL
@pytest.mark.spec("req-tap-cares-run-id-7")
@pytest.mark.spec("req-tap-cares-run-id-10")
def test_a_runs_update_is_stamped_so_it_reaches_its_own_result_and_no_other_runs(kinds: dict[str, Any]) -> None:
    result, probe = kinds[RESULT], kinds[PROBE]
    owner = _job()

    def update(entity_id: str, name: str) -> dict[str, Any]:
        record = {"entity": {"entity_id": entity_id, "entity_type": RESULT, "dimensions": {}}, "node": {"name": name}}
        batch = _batch_container(_batch_entity_id(), nodes=[])
        batch["updates"] = {"on_missing": "error", "on_other_source": "overwrite", "nodes": [record], "edges": []}
        return _minimal_doc([batch])

    with _actor():
        with open_run(probe, owner_job_id=owner, name="first") as first:
            first.report.declare_no_scopes()
            assert first.submit_grift(_doc(_node(RESULT, "mine", ref="r"))).success
            target = str(result.objects.get(name="mine").entity_id)
            own = first.submit_grift(update(target, "mine-2"), on_rejection="return")
            assert own.success, own.errors
        with open_run(probe, owner_job_id=owner, name="second") as second:
            second.report.declare_no_scopes()
            other = second.submit_grift(update(target, "taken"), on_rejection="return")
            assert _codes(other) == [WRITE_ONCE_REFUSED] and other.errors[0].phase == "preflight"
    row = result.objects.get(entity_id=target)
    assert (row.name, row.tap_run_id) == ("mine-2", first.run_id)
