"""The data lane joins a node's model through the Entity relation the model declares, not one built from its class name.

`_orm_path_for_envelope_path` reaches a chain node's per-model fields through the reverse relation from
Entity to that model. It used to build that name as the lowercased class name, which is only BaseModel's
default (`related_name="%(class)s"`). A model that sets its own related_name (tap_cares' workflow job takes
`cares_workflow_job`, tap#1944) then got a join that does not exist: every `j.data.<field>` on such a node in
a chain raised a raw Django FieldError. On an install with a second app whose model has the same class name
and the default name, the built name is that other model's relation instead.

The default related_name itself, and making it app-qualified, is tap#1892 / tap#1946 and not this file.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any, cast

import pytest
from django.core.exceptions import FieldDoesNotExist
from django.db.models import ForeignObject

from tap_grid.gryphon import execute_gryphon_raw
from tap_grid.gryphon.executor import _node_label_to_related

pytestmark = pytest.mark.django_db(databases=["default", "search_readonly"])

NODE = "grid_fixtures__node"
LINKS = "PG_LINKS__grid_fixtures"


def _rows(query: str, inputs: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    return list(execute_gryphon_raw(query, inputs or {})["rows"])


class TestEveryLabelResolvesToItsDeclaredRelation:
    def test_every_registered_label_uses_the_models_own_query_name(self) -> None:
        """Structural: for every registered type, the name is the one its `entity` field declares, and Entity has it."""
        from tap_grid.models import BaseModel, Entity
        from tap_grid.registry import get_model_class, list_entity_types

        checked = 0
        for label in list_entity_types():
            model = get_model_class(label)
            try:
                field = cast("type[BaseModel]", model)._meta.get_field("entity")
            except FieldDoesNotExist:
                continue  # a registered type without the base link has no data lane join
            if not isinstance(field, ForeignObject):
                continue
            expected = field.related_query_name()
            assert _node_label_to_related(label) == expected, label
            Entity._meta.get_field(expected)  # raises FieldDoesNotExist if the join is not real
            checked += 1
        assert checked, "vacuous: no registered type was checked"

    def test_workflow_job_resolves_to_its_explicit_name(self) -> None:
        assert _node_label_to_related("workflow_job") == "cares_workflow_job"

    def test_two_apps_one_class_name_each_resolve_to_their_own(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Two models that share a class name in two apps, one with an explicit related query name.

        Stand-ins, because core ships no such pair and adding one would add a relation to Entity for every
        test. The class name is identical, so only the declared name can tell them apart.
        """

        from django.db import models as dj_models

        from tap_grid.models import Entity

        def _stand_in(related_name: str) -> type:
            # A real, unbound one-to-one link: its query name comes from its related_name, as a bound one's does.
            link = dj_models.OneToOneField(Entity, on_delete=dj_models.CASCADE, related_name=related_name)
            meta = SimpleNamespace(get_field=lambda name: link if name == "entity" else None)
            return type("Twin", (), {"_meta": meta})

        twins = {"app_one__twin": _stand_in("twin"), "app_two__twin": _stand_in("two_twin")}

        def _get_model_class(label: str) -> type:
            return twins[label]

        monkeypatch.setattr("tap_grid.registry.get_model_class", _get_model_class)
        assert _node_label_to_related("app_one__twin") == "twin"
        assert _node_label_to_related("app_two__twin") == "two_twin"

    def test_a_type_whose_entity_field_is_not_a_link_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Apply-or-reject: no relation to join is a named refusal, never a guessed name."""
        from django.db import models as dj_models

        from tap_grid.exceptions import SearchExecutionError

        not_a_link = dj_models.CharField(max_length=8)
        meta = SimpleNamespace(get_field=lambda name: not_a_link)
        stand_in = type("Twin", (), {"_meta": meta})
        monkeypatch.setattr("tap_grid.registry.get_model_class", lambda label: stand_in)
        with pytest.raises(SearchExecutionError, match="no link to the Entity spine"):
            _node_label_to_related("app_three__twin")


# Committed rows: the read runs on the `search_readonly` alias, which sees only what is committed.
@pytest.mark.django_db(transaction=True, databases=["default", "search_readonly"])
class TestDataLaneAnswersOnAnExplicitRelatedName:
    @pytest.fixture
    def jobs(self) -> dict[str, Any]:
        from tap_plugin.grid_fixtures.models import PgNode

        from tap_cares.models import WorkflowJob
        from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
        from tap_grid.models import Edge, Entity

        ambient = get_caller_context()
        assert ambient is not None  # nosec B101
        set_caller_context(CallerContext(user=ambient.user, batch_id=str(uuid.uuid4())))
        out: dict[str, Any] = {}
        for slug, target_name in (("alpha", "A"), ("beta", "B")):
            job_entity = Entity.objects.create(entity_type="workflow_job", name=f"job-{slug}")
            WorkflowJob.objects.create(entity=job_entity, plugin_slug=slug)
            target = Entity.objects.create(entity_type=NODE, name=target_name)
            PgNode.objects.create(entity=target, name=target_name, kind="island")
            Edge.objects.create(
                entity=Entity.objects.create(entity_type="edge"),
                from_entity=job_entity,
                to_entity=target,
                edge_type=LINKS,
            )
            out[slug] = job_entity
        return out

    def test_where_on_the_data_lane_returns_only_its_own_rows(self, jobs: dict[str, Any]) -> None:
        rows = _rows(
            f"MATCH (j:workflow_job)-[:{LINKS}]->(t:{NODE}) WHERE j.data.plugin_slug = $s RETURN t.name AS n",
            {"s": "alpha"},
        )
        assert [r["n"] for r in rows] == ["A"]

    def test_where_on_the_data_lane_with_no_match_is_empty(self, jobs: dict[str, Any]) -> None:
        rows = _rows(
            f"MATCH (j:workflow_job)-[:{LINKS}]->(t:{NODE}) WHERE j.data.plugin_slug = $s RETURN t.name AS n",
            {"s": "gamma"},
        )
        assert rows == []

    def test_return_of_the_data_lane_projects_its_own_values(self, jobs: dict[str, Any]) -> None:
        rows = _rows(f"MATCH (j:workflow_job)-[:{LINKS}]->(t:{NODE}) RETURN j.data.plugin_slug AS s")
        assert sorted(r["s"] for r in rows) == ["alpha", "beta"]

    def test_the_far_node_of_a_chain_resolves_too(self, jobs: dict[str, Any]) -> None:
        rows = _rows(
            f"MATCH (t:{NODE})<-[:{LINKS}]-(j:workflow_job) WHERE j.data.plugin_slug = $s RETURN t.name AS n",
            {"s": "beta"},
        )
        assert [r["n"] for r in rows] == ["B"]
