"""The typed form draws an array of flat objects as a list of rows.

Spec: tap_cares/specs/spec-tap-cares-run-configuration.md, req-tap-cares-runconfig-web-7 (the rows) and
req-tap-cares-runconfig-web-2 (every shape drawn before still renders and saves as it did).
"""

from __future__ import annotations

import hashlib
import json
from html.parser import HTMLParser
from typing import Any, ClassVar, cast

import pytest

from tap_cares.collectors import CollectorBase
from tap_cares.config_form import (
    SETTINGS_JSON,
    NotDrawable,
    RowsField,
    RunConfigurationEditorDescriptor,
    form_class_for,
    initial_for,
    plan,
    put_refusals,
)
from tap_cares.registry import reconcile_collector_nodes, register_collector
from tap_cares.run_configuration import check_declaration

SCOPE = "tap_cares.tests.runconfigrows"

# The motivating shape: a required list of small records of two required strings, beside typed fields that
# must stay typed. Plus every leaf kind a row may hold, and an optional list.
SCHEMA: dict[str, Any] = {
    "$id": "https://example.test/runconfig-rows/v1",
    "type": "object",
    "additionalProperties": False,
    "required": ["label", "groups"],
    "properties": {
        "label": {"type": "string", "minLength": 1, "title": "Label"},
        "groups": {
            "type": "array",
            "title": "Groups",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["group_type", "stable_id"],
                "properties": {
                    "group_type": {"type": "string", "minLength": 1, "title": "Group type"},
                    "stable_id": {"type": "string", "pattern": "^[a-z0-9-]+$"},
                },
            },
        },
        "weights": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name"],
                "properties": {
                    "name": {"type": "string", "order": 1},
                    "weight": {"type": "integer", "minimum": 0, "order": 2, "title": "Weight"},
                    "ratio": {"type": "number", "order": 3},
                    "active": {"type": "boolean", "order": 4},
                    "tier": {"enum": ["gold", "silver", 3], "order": 5},
                },
            },
        },
    },
}
VALID: dict[str, Any] = {
    "label": "prod",
    "groups": [{"group_type": "fleet", "stable_id": "a-1"}, {"group_type": "edge", "stable_id": "b-2"}],
    "weights": [
        {"name": "x", "weight": 2, "ratio": 0.5, "active": False, "tier": 3},
        {"name": "y", "tier": "gold"},
    ],
}


class Rows(CollectorBase):
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        return None


def _form_class(**kw: Any) -> Any:
    return form_class_for(f"{SCOPE}:rows", check_declaration(Rows), **kw)


class _Inputs(HTMLParser):
    """What a browser would post from a rendered form: named inputs, selects and textareas, outside any
    <template>. A text input's value loses its line breaks, and a textarea drops one leading newline and
    posts its line breaks as CRLF, as the HTML standard has a browser do."""

    def __init__(self) -> None:
        super().__init__()
        self.values: list[tuple[str, str]] = []
        self._template = 0
        self._select: str | None = None
        self._textarea: str | None = None
        self._chosen = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        if tag == "template":
            self._template += 1
        if self._template:
            return
        if tag == "input" and "name" in a:
            self.values.append((a["name"], a.get("value", "").replace("\r", "").replace("\n", "")))
        elif tag == "textarea" and "name" in a:
            self._textarea, self._chosen = a["name"], ""
        elif tag == "select" and "name" in a:
            self._select, self._chosen = a["name"], ""
        elif tag == "option" and self._select is not None and "selected" in a:
            self._chosen = a.get("value", "")

    def handle_data(self, data: str) -> None:
        if self._textarea is not None:
            self._chosen += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "template":
            self._template -= 1
        elif tag == "select" and self._select is not None and not self._template:
            self.values.append((self._select, self._chosen))
            self._select = None
        elif tag == "textarea" and self._textarea is not None and not self._template:
            text = self._chosen.removeprefix("\n").replace("\r\n", "\n").replace("\n", "\r\n")
            self.values.append((self._textarea, text))
            self._textarea = None


def _browser_post(form: Any) -> dict[str, str]:
    """Render `form` and read back what its inputs would post."""
    parser = _Inputs()
    parser.feed(str(form))
    return dict(parser.values)


def _initial_form(settings: dict[str, Any]) -> Any:
    form_class = _form_class(stored_settings=settings)

    class Obj:
        name, description, secret_ref, max_concurrent_runs, stamp_dimensions = "cfg", "", "", None, None

    return form_class(initial=initial_for(form_class, cast("Any", Obj()), settings))


def _post(**values: Any) -> Any:
    return _form_class()(data={"name": "cfg", "description": "", "settings__label": "prod", **values})


class TestRowsAreDrawn:
    @pytest.mark.spec("req-tap-cares-runconfig-web-7")
    def test_the_whole_form_stays_typed_with_one_rows_field_per_array(self):
        form_class = _form_class()
        assert form_class.settings_plan is not None and form_class.fallback_reason == ""
        assert SETTINGS_JSON not in form_class.base_fields
        assert isinstance(form_class.base_fields["settings__groups"], RowsField)
        assert isinstance(form_class.base_fields["settings__weights"], RowsField)
        assert [c.name for c in form_class.base_fields["settings__weights"].columns] == [
            "name",
            "weight",
            "ratio",
            "active",
            "tier",
        ]

    @pytest.mark.spec("req-tap-cares-runconfig-web-7")
    def test_stored_rows_render_and_post_back_unchanged(self):
        form = _initial_form(VALID)
        html = str(form)
        assert html.count("data-tap-rows-row") == 2 + 2 + 2  # each list's rows, plus each list's empty template row
        posted = _browser_post(form)
        assert posted["settings__groups__1__stable_id"] == "b-2"
        assert posted["settings__weights__0__active"] == "false" and posted["settings__weights__0__tier"] == "3"
        again = _form_class(stored_settings=VALID)(data=posted)
        assert again.is_valid(), again.errors
        assert json.dumps(again.cleaned_data["settings"]) == json.dumps(VALID)

    @pytest.mark.spec("req-tap-cares-runconfig-web-7")
    def test_added_rows_save_in_order_and_a_removed_row_is_gone(self):
        # As form-rows.js posts them: row 0 removed, rows 1 and 5 kept (5 added after a removal), in index order.
        form = _post(
            settings__groups="1",
            settings__groups__5__group_type="late",
            settings__groups__5__stable_id="c-3",
            settings__groups__1__group_type="early",
            settings__groups__1__stable_id="b-2",
            settings__groups__1__unknown="ignored",
        )
        assert form.is_valid(), form.errors
        assert form.cleaned_data["settings"]["groups"] == [
            {"group_type": "early", "stable_id": "b-2"},
            {"group_type": "late", "stable_id": "c-3"},
        ]

    @pytest.mark.spec("req-tap-cares-runconfig-web-7")
    def test_empty_lists(self):
        required_empty = _post(settings__groups="1")
        assert required_empty.is_valid(), required_empty.errors
        assert required_empty.cleaned_data["settings"] == {"label": "prod", "groups": []}
        never_touched = _post()  # no marker at all: the required list is still sent, as []
        assert never_touched.is_valid(), never_touched.errors
        assert never_touched.cleaned_data["settings"] == {"label": "prod", "groups": []}
        stored = {"label": "prod", "groups": [], "weights": []}
        posted = _browser_post(_initial_form(stored))
        assert posted["settings__weights"] == "1"  # an optional list stored empty is marked set
        again = _form_class(stored_settings=stored)(data=posted)
        assert again.is_valid(), again.errors
        assert again.cleaned_data["settings"] == stored
        unset = {"label": "prod", "groups": []}
        posted = _browser_post(_initial_form(unset))
        assert posted["settings__weights"] == ""
        again = _form_class(stored_settings=unset)(data=posted)
        assert again.is_valid(), again.errors
        assert again.cleaned_data["settings"] == unset  # never set: left out, not invented as []

    def test_blank_cells_follow_the_leaf_rules(self):
        form = _post(
            settings__groups="1",
            settings__weights="1",
            settings__weights__0__name="n",
            settings__weights__0__weight="",
            settings__weights__0__ratio=" ",
            settings__weights__0__active="",
            settings__weights__0__tier="",
        )
        assert form.is_valid(), form.errors
        assert form.cleaned_data["settings"]["weights"] == [{"name": "n"}]

    @pytest.mark.spec("req-tap-cares-runconfig-web-7")
    def test_an_integer_in_a_number_cell_is_read_exactly(self):
        stored = {"label": "prod", "groups": [], "weights": [{"name": "big", "ratio": 9007199254740993}]}
        again = _form_class(stored_settings=stored)(data=_browser_post(_initial_form(stored)))
        assert again.is_valid(), again.errors
        assert again.cleaned_data["settings"] == stored  # not rounded through a float to ...992

    def test_a_row_index_of_any_length_is_read_without_int(self):
        huge = "9" * 5000  # past Python's int() digit limit
        form = _post(
            settings__groups="1",
            **{
                f"settings__groups__{huge}__group_type": "last",
                f"settings__groups__{huge}__stable_id": "z",
                "settings__groups__007__group_type": "first",
                "settings__groups__007__stable_id": "a",
            },
        )
        assert form.is_valid(), form.errors
        assert [g["group_type"] for g in form.cleaned_data["settings"]["groups"]] == ["first", "last"]

    @pytest.mark.spec("req-tap-cares-runconfig-web-7")
    def test_line_breaks_round_trip_only_where_the_input_keeps_them(self):
        class Notes(Rows):
            CONFIG_SCHEMA: ClassVar[dict[str, Any]] = {
                "$id": "https://example.test/runconfig-rows/notes",
                "type": "object",
                "additionalProperties": False,
                "required": ["notes"],
                "properties": {
                    "notes": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {"body": {"type": "string", "multiline": True}, "tag": {"type": "string"}},
                        },
                    }
                },
            }

        def opened(settings: dict[str, Any]) -> Any:
            form_class = form_class_for(f"{SCOPE}:notes", check_declaration(Notes), stored_settings=settings)

            class Obj:
                name, description, secret_ref, max_concurrent_runs, stamp_dimensions = "cfg", "", "", None, None

            return form_class, initial_for(form_class, cast("Any", Obj()), settings) if form_class.settings_plan else {}

        stored = {"notes": [{"body": "\nfirst\nsecond", "tag": "t"}]}
        form_class, initial = opened(stored)
        assert "<textarea" in str(form_class(initial=initial))
        again = form_class(data=_browser_post(form_class(initial=initial)))
        assert again.is_valid(), again.errors
        assert again.cleaned_data["settings"] == stored
        # a CRLF or a bare CR (the page's parser makes either LF); a break a text input would drop; an
        # optional "" a blank input would leave out
        for broken in ({"body": "a\r\nb"}, {"body": "a\rb"}, {"tag": "a\nb"}, {"tag": ""}):
            form_class, _ = opened({"notes": [broken]})
            assert form_class.settings_plan is None and "notes[0]." in form_class.fallback_reason

    def test_values_are_escaped(self):
        hostile = '"><script>alert(1)</script>'
        html = str(_initial_form({"label": "x", "groups": [{"group_type": hostile, "stable_id": "a"}]}))
        assert "<script>" not in html and "&lt;script&gt;" in html


class TestRowErrors:
    @pytest.mark.spec("req-tap-cares-runconfig-web-7")
    def test_bad_cells_name_their_row_and_column_on_the_field(self):
        form = _post(
            settings__groups="1",
            settings__weights="1",
            settings__weights__0__name="ok",
            settings__weights__1__name="bad",
            settings__weights__1__weight="x",
            settings__weights__1__tier='"bronze"',
            settings__weights__1__active="maybe",
        )
        assert not form.is_valid()
        errors = form.errors["settings__weights"]
        assert "row 2, Weight: 'x' is not an integer" in errors
        assert "row 2, tier: '\"bronze\"' is not one of the choices" in errors
        assert "row 2, active: 'maybe' is not one of the choices" in errors

    @pytest.mark.spec("req-tap-cares-runconfig-web-7")
    def test_schema_failures_name_their_row_and_column_on_the_field(self):
        form = _post(
            settings__groups="1",
            settings__groups__0__group_type="fleet",
            settings__groups__0__stable_id="UPPER",
            settings__groups__1__group_type="edge",
            settings__groups__1__stable_id="",
            settings__weights="1",
            settings__weights__0__name="n",
            settings__weights__0__weight="-1",
        )
        assert not form.is_valid()
        groups = form.errors["settings__groups"]
        assert any(e.startswith("row 1, stable_id: 'UPPER' does not match") for e in groups), groups
        assert any(e.startswith("row 2, stable_id: '' does not match") for e in groups), groups
        assert any(e.startswith("row 1, Weight: -1 is less than the minimum") for e in form.errors["settings__weights"])

    @pytest.mark.spec("req-tap-cares-runconfig-web-7")
    def test_a_missing_required_cell_is_named_and_a_blank_required_string_is_sent_blank(self):
        class Flagged(Rows):
            CONFIG_SCHEMA: ClassVar[dict[str, Any]] = {
                "$id": "https://example.test/runconfig-rows/flagged",
                "type": "object",
                "additionalProperties": False,
                "required": ["flags"],
                "properties": {
                    "flags": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["on", "note"],
                            "properties": {"on": {"type": "boolean"}, "note": {"type": "string"}},
                        },
                    }
                },
            }

        form_class = form_class_for(f"{SCOPE}:flagged", check_declaration(Flagged))
        form = form_class(data={"name": "cfg", "settings__flags": "1", "settings__flags__0__on": ""})
        assert not form.is_valid()
        assert form.errors["settings__flags"] == ["row 1, on: This field is required."]  # unchosen: not defaulted
        blank_note = form_class(data={"name": "cfg", "settings__flags__0__on": "true"})
        assert blank_note.is_valid(), blank_note.errors
        assert blank_note.cleaned_data["settings"] == {"flags": [{"on": True, "note": ""}]}

    def test_service_refusals_inside_the_array_name_the_row(self):
        form = _post(settings__groups="1")
        assert form.is_valid(), form.errors
        put_refusals(
            form, [("settings.groups.1.group_type", "bad"), ("settings.groups", "too few"), ("settings.groups.0", "x")]
        )
        assert form.errors["settings__groups"] == ["row 2, Group type: bad", "too few", "row 1: x"]

    def test_a_dotted_property_is_named_by_its_own_title(self):
        from tap_cares.config_form import Leaf, RowsField, _rows_message

        field = RowsField(
            (
                Leaf(("a",), "a", "string", {"title": "A"}, False),
                Leaf(("a.b",), "a.b", "string", {"title": "A dot B"}, False),
            )
        )
        assert _rows_message(field, ("0", "a", "b"), "bad") == "row 1, A dot B: bad"


class TestWhatIsNotDrawn:
    @pytest.mark.parametrize(
        ("items", "reason"),
        [
            ({"type": "object", "properties": {"a": {"type": "string"}}}, "open to unlisted keys"),
            ({"type": "object", "additionalProperties": False}, "list their properties"),
            ({"type": "object", "additionalProperties": False, "properties": {}}, "list their properties"),
            ({"type": "object", "$ref": "#/$defs/x"}, "list their properties"),
            (
                {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"a": {"type": "object", "additionalProperties": False, "properties": {}}},
                },
                "p[].a",
            ),
            (
                {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"a": {"type": "array", "items": {"type": "string"}}},
                },
                "p[].a",
            ),
            ({"type": "object", "additionalProperties": False, "properties": {"a": {"const": "x"}}}, "p[].a"),
            ({"type": "object", "additionalProperties": False, "properties": {"a": {"$ref": "#/x"}}}, "p[].a"),
            (
                {"type": "object", "additionalProperties": False, "properties": {"a": {"type": ["string", "null"]}}},
                "p[].a",
            ),
            ({"type": "object", "additionalProperties": False, "properties": {"a": {"enum": [{"x": 1}]}}}, "p[].a"),
            (
                {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"a": {"oneOf": [{"type": "string"}, {"type": "integer"}]}},
                },
                "p[].a",
            ),
            ({"type": "array", "items": {"type": "string"}}, "p"),
            ({"type": "object", "additionalProperties": False, "properties": {"a__b": {"type": "string"}}}, "p[].a__b"),
        ],
    )
    @pytest.mark.spec("req-tap-cares-runconfig-web-7")
    def test_anything_but_a_flat_closed_object_is_not_drawn_and_is_named(self, items, reason):
        schema = {
            "type": "object",
            "additionalProperties": False,
            "required": ["p"],
            "properties": {"p": {"type": "array", "items": items}},
        }
        with pytest.raises(NotDrawable) as caught:
            plan(schema)
        assert reason in str(caught.value) and str(caught.value).startswith("p")

    @pytest.mark.parametrize(
        ("groups", "named"),
        [
            ([{"group_type": "a", "stable_id": "b", "extra": 1}], "groups[0].extra"),
            (["not an object"], "groups[0]"),
            ({"group_type": "a"}, "groups"),
            ([{"group_type": {"nested": 1}, "stable_id": "b"}], "groups[0].group_type"),
            ([{"group_type": None, "stable_id": "b"}], "groups[0].group_type"),
            ([{"group_type": 5, "stable_id": "b"}], "groups[0].group_type"),  # would save as "5"
        ],
    )
    @pytest.mark.spec("req-tap-cares-runconfig-web-7")
    def test_stored_rows_the_form_cannot_carry_fall_back(self, groups, named):
        form_class = _form_class(stored_settings={"label": "x", "groups": groups})
        assert form_class.settings_plan is None and named in form_class.fallback_reason

    @pytest.mark.parametrize(
        ("cell", "named"),
        [
            ({"name": "n", "weight": 2.0}, "weights[0].weight"),  # would be refused by int("2.0")
            ({"name": "n", "active": "true"}, "weights[0].active"),  # not one of the choices: would be dropped
            ({"name": "n", "tier": "bronze"}, "weights[0].tier"),
            ({"name": "n", "ratio": "5"}, "weights[0].ratio"),  # would save as 5
        ],
    )
    @pytest.mark.spec("req-tap-cares-runconfig-web-7")
    def test_a_stored_cell_that_would_not_read_back_the_same_falls_back(self, cell, named):
        form_class = _form_class(stored_settings={"label": "x", "groups": [], "weights": [cell]})
        assert form_class.settings_plan is None and named in form_class.fallback_reason


@pytest.fixture
def rows_component(isolate_collector_registry) -> None:
    register_collector(key="rows", cls=Rows, scope=SCOPE, name="rows", description="rows test")
    reconcile_collector_nodes()


@pytest.mark.django_db
class TestThroughTheEditor:
    @pytest.mark.spec("req-tap-cares-runconfig-web-7")
    def test_create_edit_and_an_unchanged_save_writes_nothing(self, rows_component):
        descriptor = RunConfigurationEditorDescriptor()
        form = descriptor.create_form_class(f"{SCOPE}:rows")(
            data={
                "name": "new",
                "description": "",
                "settings__label": "prod",
                "settings__groups": "1",
                "settings__groups__0__group_type": "fleet",
                "settings__groups__0__stable_id": "a-1",
                "reconcile_authority": "false",
                "reconcile_budget": "0",
            }
        )
        assert form.is_valid(), form.errors
        created = descriptor.handle_create(form, f"{SCOPE}:rows", None)
        assert created.settings == {"label": "prod", "groups": [{"group_type": "fleet", "stable_id": "a-1"}]}
        version = created.entity.version
        form_class = descriptor.get_form_class(created)
        assert form_class is not None and form_class.settings_plan is not None
        unchanged = form_class(data=_browser_post(form_class(initial=descriptor.get_editor_initial(created))))
        assert unchanged.is_valid(), unchanged.errors
        descriptor.handle_save(unchanged, created, None)
        created.refresh_from_db()
        assert created.entity.version == version  # the rows read back exactly: nothing written
        posted = _browser_post(form_class(initial=descriptor.get_editor_initial(created)))
        posted.pop("settings__groups__0__group_type")
        posted.pop("settings__groups__0__stable_id")  # the one row removed
        emptied = form_class(data=posted)
        assert emptied.is_valid(), emptied.errors
        assert descriptor.handle_save(emptied, created, None).settings["groups"] == []


# --- Every shape drawn before renders and saves as it did ---------------------------------------
#
# The digests are of the pages tap_cares/config_form.py rendered as it stood before the rows were added
# (origin/main 4ade67c6), from test_run_configuration_web's own schema and values, so a change to any
# shape drawn before shows here byte for byte: the form opened on stored settings, the form as posted,
# and the same post with a failure on a field; and the settings it saves, in full. Digests rather than
# the pages themselves, which are near copies of each other.

_RENDERED_BEFORE = {
    "opened": "fdef6bd4d1ae0a518770f7a205d1f2e16dcdca6ebdb5530a17a91dbbefa1332e",
    "posted": "42014389de82d7fc03f69e13e5cc0b42af2342e1c17daf010a86a68ff4dd2ee2",
    "refused": "23f4e1335509dc1f03e274e4964821c3c783a77043ccad43e80529794f312bd7",
}
_SAVED_BEFORE = (
    '{"label": "prod", "scope": {"by": "groups", "group_ids": [3, 7]}, "sources": {"detections": true}, '
    '"account": "token", "names": {"vpc-1": "corp"}}'
)


@pytest.mark.spec("req-tap-cares-runconfig-web-7")
def test_shapes_drawn_before_render_and_save_byte_identically():
    from tap_cares.tests.test_run_configuration_web import _TYPED, Shaped
    from tap_cares.tests.test_run_configuration_web import VALID as SHAPED_VALID

    form_class = form_class_for(f"{SCOPE}:shaped", check_declaration(Shaped))

    class Obj:
        name, description, secret_ref, max_concurrent_runs, stamp_dimensions = "cfg", "", "", None, None

    def digest(form: Any) -> str:
        # `stamp_dimensions` was added to the form after these digests were taken (Issue# 907 - tap). It
        # is no settings shape, so it is left out of what is compared and every shape drawn before it
        # is still held byte for byte.
        form.fields.pop("stamp_dimensions")
        return hashlib.sha256(str(form).encode()).hexdigest()

    initial = initial_for(form_class, cast("Any", Obj()), SHAPED_VALID)
    opened = form_class(initial=initial)
    assert digest(opened) == _RENDERED_BEFORE["opened"], str(opened)
    bound = form_class(data={"name": "cfg", "description": "", **_TYPED})
    assert bound.is_valid(), bound.errors
    assert digest(bound) == _RENDERED_BEFORE["posted"], str(bound)
    assert json.dumps(bound.cleaned_data["settings"]) == _SAVED_BEFORE
    bad = form_class(data={"name": "cfg", "description": "", **_TYPED, "settings__label": "Bad1"})
    assert not bad.is_valid()
    assert digest(bad) == _RENDERED_BEFORE["refused"], str(bad)
