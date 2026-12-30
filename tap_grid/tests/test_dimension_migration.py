"""The importer's replace and trust rules for the node-keyed dimension map (req-grid-dimension-reference-6, -7).

The tests of migration 0012, which re-keyed stored maps by node id (req-grid-dimension-reference-0),
went with it at the reset to 0001_baseline (req-boot-reset-baselines)."""

from __future__ import annotations

from typing import Any

import pytest

from tap_grid.models import Dimension, Entity

META = "01a1d14c-d80b-725d-8002-eb0b3e272f1d"  # tap.meta, core's seed
GRAPH = "01a1d14c-d80b-725d-8002-eb0c8e7f34c6"  # tap.graph, core's seed

def _doc(entity_id: str, dims: dict[str, Any], name: str = "replace-me") -> dict[str, Any]:
    import uuid

    from tap_grid.grift.upgrade import build_header
    from tap_grid.tests.test_grift import _batch_container, _minimal_doc

    doc = _minimal_doc([_batch_container(str(uuid.uuid7()))])
    batch = doc["batches"][0]
    batch["nodes"] = [
        {
            "entity": {"entity_id": entity_id, "entity_type": "dimension", "name": name, "dimensions": dims},
            "node": {"name": name, "description": "d"},
        }
    ]
    batch["edges"] = []
    doc["metadata"] = build_header(doc, unversioned=True)
    return doc


@pytest.mark.django_db
@pytest.mark.spec("req-grid-dimension-reference-7")
class TestReplaceIsAuthoritative:
    def test_an_empty_map_on_a_replace_clears_the_callers_values_and_the_defaults_return(self) -> None:
        """Issue# 608 - tap: {} on a replace used to be skipped. Q59 D6: the type's defaults return."""
        import uuid

        from tap_grid.grift import grift_import

        ident = str(uuid.uuid7())
        assert grift_import(_doc(ident, {"tap.graph": "web"})).success
        assert Entity.objects.get(pk=ident).dimensions[GRAPH]["v"] == "web"
        second = _doc(ident, {})
        second["batches"][0]["batch_entity"]["entity_id"] = str(uuid.uuid7())
        assert grift_import(second).success
        assert Entity.objects.get(pk=ident).dimensions == {META: {"v": "dimension", "src": "default"}}

    def test_a_collector_run_carrying_only_its_stamped_keys_keeps_the_type_defaults(self) -> None:
        """Q59 D6: a collector's envelope carries only the keys it stamps; the replace must not wipe
        the type's defaults on every run."""
        import uuid

        from tap_grid.grift import grift_import

        ident = str(uuid.uuid7())
        stamped = {"tap.graph": {"v": "web", "src": "derived"}}
        from tap_grid.grift import collector_derivation_scope

        with collector_derivation_scope():
            assert grift_import(_doc(ident, stamped)).success
        for _run in range(2):
            again = _doc(ident, stamped)
            again["batches"][0]["batch_entity"]["entity_id"] = str(uuid.uuid7())
            with collector_derivation_scope():
                assert grift_import(again).success
            assert Entity.objects.get(pk=ident).dimensions == {
                META: {"v": "dimension", "src": "default"},
                GRAPH: {"v": "web", "src": "derived"},
            }


@pytest.mark.django_db
@pytest.mark.spec("req-grid-dimension-reference-6")
class TestTrustedDerivation:
    def _import(self, trusted: bool) -> dict[str, Any]:
        import uuid

        from tap_grid.grift import grift_import

        ident = str(uuid.uuid7())
        from tap_grid.grift import collector_derivation_scope

        doc = _doc(ident, {"tap.graph": {"v": "web", "src": "derived"}})
        if trusted:
            with collector_derivation_scope():
                result = grift_import(doc)
        else:
            result = grift_import(doc)
        assert result.success, result.errors
        stored: dict[str, Any] = Entity.objects.get(pk=ident).dimensions[GRAPH]
        return stored

    def test_a_portable_import_resets_derived_to_declared(self) -> None:
        assert self._import(trusted=False) == {"v": "web", "src": "declared"}

    def test_the_collector_runner_keeps_derived(self) -> None:
        assert self._import(trusted=True) == {"v": "web", "src": "derived"}

    def test_a_documents_src_default_entries_are_dropped_and_re_stamped(self) -> None:
        """Q59 D4: the grid stamps its own defaults, so a document's default entries are dropped."""
        import uuid

        from tap_grid.grift import grift_import

        ident = str(uuid.uuid7())
        exported_shape = {
            META: {"v": "dimension", "src": "default"},
            "tap.graph": {"v": "web", "src": "default"},  # not a Dimension default: dropped, not re-stamped
        }
        result = grift_import(_doc(ident, exported_shape))
        assert result.success, result.errors
        assert Entity.objects.get(pk=ident).dimensions == {META: {"v": "dimension", "src": "default"}}

    def test_an_export_of_a_defaulted_type_re_imports_into_an_empty_grid(self) -> None:
        """Q59 D4 round trip: a Dimension node carries its type default (tap.meta, src default)."""
        from tap_grid.grift import grift_import
        from tap_grid.grift.exporter import export_grid
        from tap_grid.tests.test_grift_export import _empty_the_grid

        node = Dimension.objects.create(name="tap.test.round-trip")
        before = Entity.objects.get(pk=node.entity_id).dimensions
        assert before == {META: {"v": "dimension", "src": "default"}}
        from django.utils import timezone

        export = export_grid(captured_at=timezone.now(), name="defaulted round trip")
        assert export.issues == [], export.issues
        _empty_the_grid()
        result = grift_import(export.document, dangling_edge_mode="strict")
        assert result.success, [(i.code, i.path, i.message) for i in result.errors]
        assert Entity.objects.get(pk=node.entity_id).dimensions == before

    def test_an_undeclared_dimension_fails_preflight(self) -> None:
        import uuid

        from tap_grid.grift import grift_import

        result = grift_import(_doc(str(uuid.uuid7()), {"tap.test.never-seeded": "x"}))
        assert not result.success
        assert any("tap.test.never-seeded" in str(e) for e in result.errors)


@pytest.mark.spec("req-grid-dimension-reference-6")
class TestTheTrustHatchHasOneCaller:
    """In-process code is trusted by construction; this guard names the one writer allowed to keep
    `src: derived`, so a second one cannot appear unnoticed (PR# 1196 - tap review)."""

    # Files that ENTER the scope (`with collector_derivation_scope(`); naming it in a docstring is not
    # entering it.
    ALLOWED = {
        # The collector runner, the one caller: `CollectionContext.submit_grift`, the run context's
        # import (tap#1447 moved it there from `CollectorBase.submit_grift`, which no longer exists).
        "tap_cares/run_context.py",
        "tap_grid/tests/test_dimension_migration.py",  # these tests
        "tap_grid/tests/test_dimension_map.py",  # the provenance tests
    }
    # The scope's flag and the seal that lets a settled map skip re-judging: only the module that
    # owns them and the scope that sets the flag may name them (PR# 1196 - tap review, round 2).
    PRIVATE_ALLOWED = {
        "_DERIVATION_TRUSTED": {"tap_grid/dimension_map.py", "tap_grid/grift/importer.py"},
        "_SEAL": {"tap_grid/dimension_map.py"},
        # The scope in which a batch is recorded as a CARES run's, and its flag (req-grift-yield
        # rule 1, ACID -13): the module that owns them and the CARES runner (a collector's run and import, an action's
        # kickoff and run, a reception's import), no one else.
        "run_write_scope": {
            "tap_grid/write_identity.py",
            "tap_cares/run_context.py",
            "tap_cares/tasks.py",
            "tap_cares/services/action.py",
            "tap_cares/action_run.py",
            "tap_cares/receivers/reception.py",
        },
        # Its counterpart, which steps out of a run's scope so the run's record is written under its
        # lifecycle batch's identity (the run-record rule, tap#1173 step 2): the owner and the three
        # places core keeps a collector's or a reception's record, no one else (review round 2).
        "outside_run_scope": {
            "tap_grid/write_identity.py",
            "tap_cares/tasks.py",
            "tap_cares/run_context.py",
            "tap_cares/receivers/reception.py",
        },
        "_RUN": {"tap_grid/write_identity.py"},
    }

    def test_only_the_owners_name_the_flag_and_the_seal(self) -> None:
        import re
        from pathlib import Path

        import tap_grid

        root = Path(tap_grid.__file__).resolve().parent.parent
        for token, allowed in self.PRIVATE_ALLOWED.items():
            pattern = re.compile(rf"\b{token}\b")
            hits = set()
            for app in ("tap_grid", "tap_web", "tap_viz", "tap_api", "tap_boot", "tap_cares", "tap_plugins", "tap", "tap_auth"):
                base = root / app
                if not base.is_dir():
                    continue
                for path in base.rglob("*.py"):
                    if "/tests/" in str(path):
                        continue
                    if pattern.search(path.read_text(encoding="utf-8")):
                        hits.add(str(path.relative_to(root)))
            assert hits <= allowed, f"{token} named outside its owners: {sorted(hits - allowed)}"

    def test_only_the_collector_runner_enters_the_scope(self) -> None:
        import re
        from pathlib import Path

        import tap_grid

        root = Path(tap_grid.__file__).resolve().parent.parent
        hits = set()
        for app in ("tap_grid", "tap_web", "tap_viz", "tap_api", "tap_boot", "tap_cares", "tap_plugins", "tap", "tap_auth"):
            base = root / app
            if not base.is_dir():
                continue
            for path in base.rglob("*.py"):
                if re.search(r"with\s+(?:\w+\.)?collector_derivation_scope\(", path.read_text(encoding="utf-8")):
                    hits.add(str(path.relative_to(root)))
        extra = sorted(hits - self.ALLOWED)
        assert extra == [], f"only the collector runner may enter collector_derivation_scope; also found: {extra}"


@pytest.mark.django_db
@pytest.mark.spec("req-grid-dimension-reference-7")
class TestEveryWritePathSettlesItsMap:
    """PR# 1196 - tap review: every path that writes dimensions goes through stamp()/supplied(),
    or refuses a map it does not write."""

    def test_a_create_through_the_service_layer_is_stamped(self) -> None:
        from tap_grid.service_types import WriteOperation
        from tap_grid.services import write_batch

        result = write_batch([WriteOperation(verb="create_node", type_slug="dimension", payload={"name": "tap.test.svc"}, dimensions={"tap.graph": "web"})])
        assert result.success, result
        entity_id = result.results[0].entity_id
        assert entity_id is not None
        stored = Entity.objects.get(pk=entity_id).dimensions
        assert stored == {META: {"v": "dimension", "src": "default"}, GRAPH: {"v": "web", "src": "declared"}}

    def test_a_service_caller_cannot_claim_a_default(self) -> None:
        from tap_grid.service_types import WriteOperation
        from tap_grid.services import write_batch

        result = write_batch([WriteOperation(verb="create_node", type_slug="dimension", payload={"name": "tap.test.claim"}, dimensions={"tap.graph": {"v": "web", "src": "default"}})])
        assert not result.success

    def test_a_replace_or_patch_verb_refuses_a_dimensions_map(self) -> None:
        from tap_grid.service_types import WriteOperation
        from tap_grid.services import write_batch

        node = Dimension.objects.create(name="tap.test.replace-dims")
        for verb in ("replace_node", "patch_node"):
            for dims in ({"tap.graph": "web"}, {}):  # {} too: on a replace it would mean "clear"
                result = write_batch([WriteOperation(verb=verb, target=str(node.entity_id), payload={"name": "tap.test.replace-dims"}, dimensions=dims)])
                assert not result.success, (verb, dims)
                assert any("does not write dimensions" in str(r) for r in result.results), (verb, dims, result)
