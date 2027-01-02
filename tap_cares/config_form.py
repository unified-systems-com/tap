"""The generic typed form for a run configuration, built from its component's `CONFIG_SCHEMA`.

req-tap-cares-runconfig-web-2 (tap_cares/specs/spec-tap-cares-run-configuration.md), under the
editor contract's typed-first rule (`req-web-editor-typed-4`, tap_web/specs/spec-web-editor.md).
One `EditorDescriptor` serves every collector and emitter: it reads the component's schema and
draws a Django form from it, so no plugin writes a form of its own. Raw JSON stays the fallback,
and the fallback is never silent: the form says why it is JSON.

**What the form draws** (the form-drawable rule, stated in the spec's Web Surfaces section).
Registration already holds every schema to the form-safe subset (`req-tap-cares-runconfig-schema`);
within it the form draws:

- an object that lists its `properties` and sets `additionalProperties: false`, as its fields in
  `order`, else declaration order; a nested object must be required;
- a `oneOf` choice among objects discriminated by a shared `const` (the subset's one `oneOf`), as a
  choice of option and each option's own fields;
- a string, integer, number or boolean leaf; an `enum` of scalars; a `const` (fixed, not drawn);
- an array of strings, integers or numbers (or of an `enum` of them), one item per line;
- an array of flat objects: items that are an object listing its `properties` with
  `additionalProperties: false`, every property a string, integer, number, boolean or `enum` of
  scalars, as an editable list of rows, one input per property (req-tap-cares-runconfig-web-7);
- a map: an object with no `properties` whose `additionalProperties` is a string, integer or number
  schema, one `key = value` per line.

Anything else (a `$ref`, a type list such as `["string", "null"]`, an array of objects that are not
flat and closed, an optional nested object, an object open to unknown keys) makes the whole form
fall back to raw JSON, with the reason on the form. So does a stored configuration holding a field
the form would not show, because saving the typed form would drop it.

**No silent defaults.** A required boolean or enum starts unchosen and must be chosen. A blank
optional leaf is left out of the settings; a blank required one is sent as blank and the schema
judges it. The form fills in nothing the schema does not fix (`const`).

**Field names.** `name`, `description`, `secret_ref` (only when the component declares a secret
kind) and `max_concurrent_runs` (only when it declares `OVERLAP_WITHIN_CONFIGURATION = True`); each
settings leaf is `settings__` plus its path joined by `__`; a `oneOf` is `settings__<path>__<the
discriminator>` and its options' fields `settings__<path>__<option const>__<field>`. An array of
flat objects is one field, `settings__<path>`, whose widget posts that name as a presence marker
and each row's inputs as `settings__<path>__<row>__<property>`. The arming fields are never fields:
only `arm_emitter` writes them (req-tap-cares-runconfig-emitter-arming-3).

**Refusals per field.** `clean()` validates the assembled settings against the schema and puts each
failure on its field; on save, every `RunConfigurationRefused` error from the configuration service
is put on its field the same way (`settings.a.b` on `settings__a__b`, else the nearest field above
it, else the form), and the refusal is raised again so the page re-renders the bound form.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, cast

from django import forms
from django.utils.html import format_html, format_html_join
from django.utils.safestring import SafeString
from jsonschema import Draft202012Validator

from tap_cares.run_configuration import Declaration
from tap_web.editor import EditorDescriptor

if TYPE_CHECKING:
    from django.http import HttpRequest

    from tap_cares.models import RunConfiguration

logger = logging.getLogger(__name__)

ENTITY_TYPE = "run_configuration"
SETTINGS_PREFIX = "settings"
SETTINGS_JSON = "settings_json"
_SEP = "__"
_SCALARS = ("string", "integer", "number")


class NotDrawable(ValueError):
    """A schema, or a stored configuration, the typed form cannot draw faithfully."""


# --- The plan: what the form draws, read from the schema -------------------------------------


@dataclass(frozen=True, slots=True)
class Leaf:
    """One input: a value at `path` in the settings."""

    path: tuple[str, ...]
    name: str
    kind: str  # string | integer | number | boolean | enum | list | rows | map | const
    schema: Mapping[str, Any]
    required: bool
    item_kind: str = ""  # list: the item type; map: the value type; "enum" for an enum of items
    columns: tuple[Leaf, ...] = ()  # rows: one leaf per item property, `path` and `name` the property's key


@dataclass(frozen=True, slots=True)
class Option:
    const: Any
    title: str
    nodes: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class Choice:
    """A `const`-discriminated `oneOf` at `path`: the option is chosen by `discriminator`."""

    path: tuple[str, ...]
    name: str
    discriminator: str
    schema: Mapping[str, Any]
    options: tuple[Option, ...]


@dataclass(frozen=True, slots=True)
class Group:
    """A required nested object: a heading over its own nodes."""

    path: tuple[str, ...]
    schema: Mapping[str, Any]
    nodes: tuple[Any, ...]


def _name(prefix: tuple[str, ...], *parts: str) -> str:
    return _SEP.join((SETTINGS_PREFIX, *prefix, *parts))


def _ordered(properties: Mapping[str, Any]) -> list[str]:
    keys = list(properties)
    return sorted(keys, key=lambda k: (properties[k].get("order", len(keys)), keys.index(k)))


def _where(path: tuple[str, ...]) -> str:
    return ".".join(path) or "the settings"


def _scalar_kind(schema: Mapping[str, Any], where: str) -> str:
    if "enum" in schema:
        if any(isinstance(v, (dict, list)) for v in schema["enum"]):
            raise NotDrawable(f"{where}: an enum of objects or arrays is not drawn")
        return "enum"
    kind = schema.get("type")
    if kind not in _SCALARS:
        raise NotDrawable(f"{where}: type {kind!r} is not drawn as a single input")
    return cast("str", kind)


def _leaf(sub: Mapping[str, Any], path: tuple[str, ...], name: str, required: bool) -> Any:
    where = _where(path)
    if "$ref" in sub:
        raise NotDrawable(f"{where}: $ref is not drawn")
    if "oneOf" in sub:
        if not required:
            raise NotDrawable(f"{where}: an optional choice is not drawn")
        return _choice(sub, path)
    if "const" in sub:
        return Leaf(path, name, "const", sub, required)
    if "enum" in sub:
        return Leaf(path, name, "enum", sub, required, _scalar_kind(sub, where))
    kind = sub.get("type")
    if isinstance(kind, list):
        raise NotDrawable(f"{where}: a type list {kind!r} is not drawn")
    if kind in (*_SCALARS, "boolean"):
        return Leaf(path, name, cast("str", kind), sub, required)
    if kind == "array":
        items = sub.get("items")
        if not isinstance(items, Mapping):
            raise NotDrawable(f"{where}: an array without one items schema is not drawn")
        if items.get("type") == "object":
            return Leaf(path, name, "rows", sub, required, "object", _columns(items, where))
        try:
            item_kind = _scalar_kind(items, f"{where}[]")
        except NotDrawable:
            raise NotDrawable(f"{where}: an array of {items.get('type', 'untyped')!r} items is not drawn") from None
        return Leaf(path, name, "list", sub, required, item_kind)
    if kind == "object":
        if "properties" not in sub and isinstance(sub.get("additionalProperties"), Mapping):
            value_kind = _scalar_kind(sub["additionalProperties"], f"{where}.*")
            if value_kind == "enum":
                raise NotDrawable(f"{where}: a map of enum values is not drawn")
            return Leaf(path, name, "map", sub, required, value_kind)
        if not required:
            raise NotDrawable(f"{where}: an optional nested object is not drawn")
        return Group(path, sub, tuple(_object(sub, path, path)))
    raise NotDrawable(f"{where}: a field with no type, enum or const is not drawn")


def _columns(items: Mapping[str, Any], where: str) -> tuple[Leaf, ...]:
    """The inputs of one row of an array of flat objects; anything but a flat, closed object is not drawn."""
    here = f"{where}[]"
    if "$ref" in items or "oneOf" in items:
        raise NotDrawable(f"{here}: an array of objects is drawn only when its items list their properties")
    properties = items.get("properties")
    if not isinstance(properties, Mapping) or not properties:
        raise NotDrawable(f"{here}: an array of objects is drawn only when its items list their properties")
    if items.get("additionalProperties") is not False:
        raise NotDrawable(
            f"{here}: an array of objects open to unlisted keys (no additionalProperties: false) is not drawn"
        )
    required = set(items.get("required") or [])
    columns = []
    for key in _ordered(properties):
        sub = properties[key]
        at = f"{here}.{key}"
        if _SEP in key:  # the row inputs are named `<field>__<row>__<key>`, so the key could not be read back
            raise NotDrawable(f"{at}: an array item property whose name holds {_SEP!r} is not drawn")
        if not isinstance(sub, Mapping) or "$ref" in sub or "oneOf" in sub or "const" in sub:
            raise NotDrawable(f"{at}: an array item property is drawn only as a string, number, boolean or enum")
        if "enum" in sub:
            kind = _scalar_kind(sub, at)
        elif sub.get("type") in (*_SCALARS, "boolean"):
            kind = cast("str", sub["type"])
        else:
            raise NotDrawable(f"{at}: an array item property of type {sub.get('type')!r} is not drawn")
        columns.append(Leaf((key,), key, kind, sub, key in required))
    return tuple(columns)


def _object(schema: Mapping[str, Any], path: tuple[str, ...], name_prefix: tuple[str, ...]) -> Iterator[Any]:
    """The nodes for an object's properties; `name_prefix` keeps option fields' names apart."""
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        if schema.get("additionalProperties") is False:
            return
        raise NotDrawable(f"{_where(path)}: an object without properties is not drawn")
    if schema.get("additionalProperties") is not False:
        raise NotDrawable(
            f"{_where(path)}: an object open to unlisted keys (no additionalProperties: false) is not drawn"
        )
    required = set(schema.get("required") or [])
    for key in _ordered(properties):
        sub = properties[key]
        if not isinstance(sub, Mapping):
            raise NotDrawable(f"{_where((*path, key))}: a boolean schema is not drawn")
        yield _leaf(sub, (*path, key), _name(name_prefix, key), key in required)


def _choice(schema: Mapping[str, Any], path: tuple[str, ...]) -> Choice:
    # Registration refuses any other oneOf (req-tap-cares-runconfig-schema-2); a shape it let through
    # anyway is still a fallback here, never a crash.
    options = schema["oneOf"]
    if (
        not isinstance(options, list)
        or len(options) < 2
        or not all(isinstance(o, Mapping) and isinstance(o.get("properties"), Mapping) for o in options)
    ):
        raise NotDrawable(f"{_where(path)}: a oneOf that is not a choice of two or more objects is not drawn")
    shared = set.intersection(
        *(
            {k for k, v in o["properties"].items() if isinstance(v, Mapping) and "const" in v}
            & set(o.get("required") or [])
            for o in options
        )
    )
    discriminator = next(
        (k for k in sorted(shared) if len({repr(o["properties"][k]["const"]) for o in options}) == len(options)),
        None,
    )
    if discriminator is None:
        raise NotDrawable(
            f"{_where(path)}: a oneOf with no required const discriminator distinct per option is not drawn"
        )
    built = []
    for option in options:
        const = option["properties"][discriminator]["const"]
        if not isinstance(const, (str, int)) or isinstance(const, bool):
            raise NotDrawable(f"{_where(path)}: a discriminator const must be a string or an integer")
        rest = {
            **option,
            "properties": {k: v for k, v in option["properties"].items() if k != discriminator},
        }
        nodes = tuple(_object(rest, path, (*path, str(const))))
        built.append(Option(const, str(option.get("title") or const), nodes))
    return Choice(path, _name(path, discriminator), discriminator, schema, tuple(built))


def plan(schema: Mapping[str, Any]) -> tuple[Any, ...]:
    """What the form draws for `schema`; raises `NotDrawable` naming the first thing it cannot."""
    if "oneOf" in schema:
        return (_choice(schema, ()),)
    return tuple(_object(schema, (), ()))


def _walk(nodes: tuple[Any, ...]) -> Iterator[Any]:
    for node in nodes:
        yield node
        if isinstance(node, Group):
            yield from _walk(node.nodes)
        elif isinstance(node, Choice):
            for option in node.options:
                yield from _walk(option.nodes)


def uncovered(nodes: tuple[Any, ...], settings: Any, path: tuple[str, ...] = ()) -> list[str]:
    """Dotted paths in `settings` that the plan would not carry through a save."""
    if not isinstance(settings, Mapping):
        return [_where(path)] if settings is not None else []
    covered: dict[str, Any] = {}
    for node in nodes:
        if isinstance(node, Choice) and node.path == path:
            chosen = next((o for o in node.options if o.const == settings.get(node.discriminator)), None)
            covered[node.discriminator] = None
            if chosen is None:
                return [_where((*path, node.discriminator))]
            rest = {k: v for k, v in settings.items() if k != node.discriminator}
            return uncovered(chosen.nodes, rest, path)
        covered[node.path[-1]] = node
    missing = []
    for key, value in settings.items():
        node = covered.get(key, ...)
        if node is ...:
            missing.append(_where((*path, key)))
        elif isinstance(node, Group):
            missing.extend(uncovered(node.nodes, value, (*path, key)))
        elif isinstance(node, Choice):
            missing.extend(uncovered((node,), value, (*path, key)))
        elif isinstance(node, Leaf) and node.kind == "rows":
            missing.extend(_rows_uncovered(node, value, (*path, key)))
    return missing


def _rows_uncovered(leaf: Leaf, value: Any, path: tuple[str, ...]) -> list[str]:
    """What a stored array of flat objects holds that its rows would not carry through a save."""
    if not isinstance(value, list):
        return [_where(path)]
    columns = {column.name: column for column in leaf.columns}
    missing = []
    for i, row in enumerate(value):
        if not isinstance(row, Mapping):
            missing.append(f"{_where(path)}[{i}]")
            continue
        missing.extend(
            f"{_where(path)}[{i}].{key}"
            for key, cell in row.items()
            if key not in columns or not _cell_round_trips(columns[key], cell)
        )
    return missing


def _cell_round_trips(column: Leaf, cell: Any) -> bool:
    """Whether a stored cell comes back unchanged through its input, derived by drawing it and reading it back.

    The text is what the input would post: a one-line input drops line breaks, and a textarea posts CRLF. The
    value read back must equal the cell in JSON, type included, so `5` stored in a string column, `2.0` in an
    integer one, `""` left blank in an optional one or a value that is not one of the choices all fall back.
    """
    if cell is None or isinstance(cell, (Mapping, list)):
        return False
    text = _cell_text(column, cell)
    if column.kind == "string" and column.schema.get("multiline"):
        # The page's parser turns CRLF and a bare CR into LF; submission turns every LF into CRLF.
        text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
    elif column.kind == "string":
        text = text.replace("\r", "").replace("\n", "")
    try:
        present, back = _read_cell(column, text, column.name)
    except forms.ValidationError:
        return False
    return present and json.dumps(back) == json.dumps(cell)


# --- Values in and out of the form fields --------------------------------------------------


def _coerce(kind: str, text: str, where: str) -> Any:
    if kind == "integer":
        try:
            return int(text)
        except ValueError:
            raise forms.ValidationError(f"{where}: {text!r} is not an integer") from None
    if kind == "number":
        try:
            number = float(text)
        except ValueError:
            raise forms.ValidationError(f"{where}: {text!r} is not a number") from None
        if not math.isfinite(number):
            raise forms.ValidationError(f"{where}: {text!r} is not a finite number; JSON has no NaN or infinity")
        return int(number) if number.is_integer() and "." not in text and "e" not in text.lower() else number
    return text


_ROW_INDEX = re.compile(r"[0-9]+")


def _label(leaf: Leaf) -> str:
    return str(leaf.schema.get("title") or leaf.path[-1])


def _cell_text(column: Leaf, value: Any) -> str:
    """A stored cell as the text its input shows; a boolean or enum as the JSON its select posts."""
    return json.dumps(value) if column.kind in ("boolean", "enum") else str(value)


class RowsWidget(forms.Widget):
    """An editable list of rows for an array of flat objects (req-tap-cares-runconfig-web-7).

    The widget posts its own name as a presence marker ("1" once the list is set, even to no rows)
    and each row's inputs as `<name>__<row>__<property>`. Adding and removing a row is
    `tap_web/static/tap_web/js/form-rows.js`, which reads the `data-tap-rows*` attributes drawn
    here; without it, the rows drawn still edit and save.
    """

    def __init__(self, columns: tuple[Leaf, ...], attrs: dict[str, Any] | None = None) -> None:
        super().__init__(attrs)
        self.columns = columns

    def value_from_datadict(self, data: Any, files: Any, name: str) -> list[dict[str, str]] | None:
        prefix = f"{name}{_SEP}"
        keys = {column.name for column in self.columns}
        rows: dict[str, dict[str, str]] = {}
        for key in data:
            if not key.startswith(prefix):
                continue
            index, sep, prop = key[len(prefix) :].partition(_SEP)
            if sep and _ROW_INDEX.fullmatch(index) and prop in keys:
                # Ordered as numbers without int(): a posted index of any length is only ever compared as text.
                rows.setdefault(index.lstrip("0") or "0", {})[prop] = str(data.get(key) or "")
        if not rows and not data.get(name):
            return None
        return [rows[i] for i in sorted(rows, key=lambda i: (len(i), i))]

    def id_for_label(self, id_: str) -> str:
        return id_

    def _cell(self, column: Leaf, text: str, name: str | None, row: int | None) -> SafeString:
        label = _label(column)
        aria = f"{label}, row {row + 1}" if row is not None else label
        named = format_html(' name="{}"', f"{name}{_SEP}{row}{_SEP}{column.name}") if name is not None else ""
        if column.kind in ("boolean", "enum"):
            values = [True, False] if column.kind == "boolean" else list(column.schema["enum"])
            names = {True: "Yes", False: "No"} if column.kind == "boolean" else {}
            options = format_html_join(
                "",
                '<option value="{}"{}>{}</option>',
                ((json.dumps(v), " selected" if json.dumps(v) == text else "", names.get(v, str(v))) for v in values),
            )
            return format_html(
                '<select{} data-tap-rows-field="{}" aria-label="{}"><option value="">— choose —</option>{}</select>',
                named,
                column.name,
                aria,
                options,
            )
        if column.kind == "string" and column.schema.get("multiline"):
            return format_html(
                '<textarea{} rows="2" data-tap-rows-field="{}" aria-label="{}">\n{}</textarea>',
                named,
                column.name,
                aria,
                text,
            )
        input_type, step = {"integer": ("number", "1"), "number": ("number", "any")}.get(column.kind, ("text", ""))
        return format_html(
            '<input type="{}"{}{} data-tap-rows-field="{}" aria-label="{}" value="{}">',
            input_type,
            format_html(' step="{}"', step) if step else "",
            named,
            column.name,
            aria,
            text,
        )

    def _row(self, cells: Mapping[str, str], name: str | None, row: int | None) -> SafeString:
        tds = format_html_join(
            "",
            "<td>{}</td>",
            ((self._cell(column, cells.get(column.name, ""), name, row),) for column in self.columns),
        )
        return format_html(
            '<tr data-tap-rows-row>{}<td><button type="button" class="tap-form-rows__remove" '
            'data-tap-rows-remove aria-label="Remove row">Remove</button></td></tr>',
            tds,
        )

    def render(self, name: str, value: Any, attrs: dict[str, Any] | None = None, renderer: Any = None) -> SafeString:
        built = self.build_attrs(self.attrs, attrs)
        rows = [row for row in value if isinstance(row, Mapping)] if isinstance(value, list) else []
        head = format_html_join(
            "",
            '<th scope="col">{}{}</th>',
            ((_label(column), " *" if column.required else "") for column in self.columns),
        )
        body = format_html_join("", "{}", ((self._row(row, name, i),) for i, row in enumerate(rows)))
        return format_html(
            '<div class="tap-form-rows"{} data-tap-rows="{}" data-tap-rows-next="{}">'
            '<input type="hidden" name="{}" value="{}" data-tap-rows-marker>'
            '<table class="tap-form-rows__table"><thead><tr>{}<th scope="col"></th></tr></thead>'
            "<tbody data-tap-rows-body>{}</tbody></table>"
            "<template data-tap-rows-template>{}</template>"
            '<button type="button" class="tap-form-rows__add" data-tap-rows-add>Add row</button>'
            "</div>",
            format_html(' id="{}"', built["id"]) if built.get("id") else "",
            name,
            len(rows),
            name,
            "1" if isinstance(value, list) else "",
            head,
            body,
            self._row({}, None, None),
        )


class RowsField(forms.Field):
    """The field for an array of flat objects: cleans to the posted rows, each a dict of its inputs' text."""

    def __init__(self, columns: tuple[Leaf, ...], **kwargs: Any) -> None:
        super().__init__(widget=RowsWidget(columns), **kwargs)
        self.columns = columns

    def to_python(self, value: Any) -> Any:
        return value


_INTEGER_TEXT = re.compile(r"-?[0-9]+")


def _exact_integer(text: str) -> int | None:
    """An integer written in a number cell, read exactly rather than through a float, which rounds past 2**53."""
    if not _INTEGER_TEXT.fullmatch(text):
        return None
    try:
        return int(text)
    except ValueError:  # past Python's digit limit for int(): `_coerce` then refuses it on the cell
        return None


def _read_rows(leaf: Leaf, rows: list[Mapping[str, str]]) -> list[dict[str, Any]]:
    """The rows as settings: every bad cell named by its row and column, all at once."""
    out: list[dict[str, Any]] = []
    errors: list[str] = []
    for number, row in enumerate(rows, start=1):
        item: dict[str, Any] = {}
        for column in leaf.columns:
            try:
                present, value = _read_cell(column, str(row.get(column.name) or ""), f"row {number}, {_label(column)}")
            except forms.ValidationError as exc:
                errors.extend(exc.messages)
                continue
            if present:
                item[column.name] = value
        out.append(item)
    if errors:
        raise forms.ValidationError(errors)
    return out


def _read_cell(column: Leaf, text: str, at: str) -> tuple[bool, Any]:
    """`(present, value)` for one cell from the text its input posted; a bad cell raises, named by `at`."""
    if column.kind == "string":
        if column.schema.get("multiline"):
            text = text.replace("\r\n", "\n")  # a browser posts a textarea's line breaks as CRLF
        return (True, text) if text or column.required else (False, None)
    if not text.strip():
        return False, None  # unchosen or blank: left out, and a required one is refused by the schema
    if column.kind in ("boolean", "enum"):
        values = [True, False] if column.kind == "boolean" else list(column.schema["enum"])
        chosen = next((v for v in values if json.dumps(v) == text), ...)
        if chosen is ...:
            raise forms.ValidationError(f"{at}: {text!r} is not one of the choices")
        return True, chosen
    exact = _exact_integer(text.strip()) if column.kind == "number" else None
    return True, exact if exact is not None else _coerce(column.kind, text.strip(), at)


def _rows_message(field: RowsField, rest: tuple[str, ...], message: str) -> str:
    """A failure inside an array of flat objects, named by its row and column."""
    if not rest:
        return message
    if not _ROW_INDEX.fullmatch(rest[0]):
        return f"{'.'.join(rest)}: {message}"
    where = f"row {int(rest[0]) + 1}"
    if len(rest) > 1:
        key = ".".join(rest[1:])  # an item is flat, so the rest of the path is one property name, dots and all
        column = next((c for c in field.columns if c.name == key), None)
        where += f", {_label(column) if column else key}"
    return f"{where}: {message}"


def _field_for(leaf: Leaf) -> forms.Field | None:
    schema = leaf.schema
    label = str(schema.get("title") or leaf.path[-1])
    help_text = str(schema.get("description") or "")
    common: dict[str, Any] = {"label": label, "help_text": help_text, "required": False}
    if leaf.kind == "const":
        return None
    if leaf.kind == "string":
        widget = forms.Textarea(attrs={"rows": 4}) if schema.get("multiline") else forms.TextInput
        return forms.CharField(strip=False, widget=widget, **common)
    if leaf.kind == "integer":
        return forms.IntegerField(**common)
    if leaf.kind == "number":
        return forms.FloatField(**common)
    if leaf.kind in ("boolean", "enum"):
        values = [True, False] if leaf.kind == "boolean" else list(schema["enum"])
        names = {True: "Yes", False: "No"} if leaf.kind == "boolean" else {}
        choices = [("", "— choose —")] + [(json.dumps(v), names.get(v, str(v))) for v in values]
        return forms.ChoiceField(choices=choices, **common)
    if leaf.kind == "list":
        return forms.CharField(
            strip=False,
            widget=forms.Textarea(attrs={"rows": 4}),
            **{**common, "help_text": f"{help_text} One per line.".strip()},
        )
    if leaf.kind == "rows":
        return RowsField(leaf.columns, **common)
    if leaf.kind == "map":
        return forms.CharField(
            strip=False,
            widget=forms.Textarea(attrs={"rows": 4}),
            **{**common, "help_text": f"{help_text} One `key = value` per line.".strip()},
        )
    raise NotDrawable(f"{_where(leaf.path)}: kind {leaf.kind} has no field")


def _read(leaf: Leaf, raw: Any) -> tuple[bool, Any]:
    """`(present, value)` for one leaf from its cleaned field value."""
    where = _where(leaf.path)
    if leaf.kind == "const":
        return True, leaf.schema["const"]
    blank = raw is None or raw == ""
    if blank and not leaf.required:
        return False, None
    if leaf.kind == "rows":
        return True, _read_rows(leaf, raw or [])  # required and unset: sent as [], and the schema judges it
    if leaf.kind == "string":
        return True, raw or ""
    if leaf.kind in ("integer", "number"):
        return (False, None) if raw is None else (True, raw)
    if leaf.kind in ("boolean", "enum"):
        return (False, None) if blank else (True, json.loads(raw))
    lines = [line for line in str(raw or "").splitlines() if line.strip()]
    if leaf.kind == "list":
        if leaf.item_kind == "enum":
            enum = leaf.schema["items"]["enum"]
            return True, [_enum_item(enum, line.strip(), where) for line in lines]
        return True, [_coerce(leaf.item_kind, line.strip(), where) for line in lines]
    mapping: dict[str, Any] = {}
    for line in lines:
        key, sep, value = line.partition("=")
        if not sep:
            raise forms.ValidationError(f"{where}: {line.strip()!r} is not `key = value`")
        mapping[key.strip()] = _coerce(leaf.item_kind, value.strip(), where)
    return True, mapping


def _enum_item(enum: list[Any], text: str, where: str) -> Any:
    for value in enum:
        if str(value) == text:
            return value
    raise forms.ValidationError(f"{where}: {text!r} is not one of {', '.join(str(v) for v in enum)}")


def _show(leaf: Leaf, value: Any) -> Any:
    """A stored value as its field's initial."""
    if leaf.kind in ("boolean", "enum"):
        return json.dumps(value)
    if leaf.kind == "list":
        return "\n".join(str(v) for v in value or [])
    if leaf.kind == "rows":
        return [
            {column.name: _cell_text(column, row[column.name]) for column in leaf.columns if column.name in row}
            for row in value or []
            if isinstance(row, Mapping)
        ]
    if leaf.kind == "map":
        return "\n".join(f"{k} = {v}" for k, v in (value or {}).items())
    return value


def _put(target: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    for key in path[:-1]:
        target = target.setdefault(key, {})
    target[path[-1]] = value


def _get(source: Any, path: tuple[str, ...]) -> tuple[bool, Any]:
    for key in path:
        if not isinstance(source, Mapping) or key not in source:
            return False, None
        source = source[key]
    return True, source


def _assemble(
    nodes: tuple[Any, ...],
    data: Mapping[str, Any],
    out: dict[str, Any],
    index: dict[tuple[str, ...], str],
    field_errors: dict[str, forms.ValidationError] | None = None,
) -> None:
    """The settings from the cleaned fields; a bad cell in rows goes in `field_errors` under its field."""
    for node in nodes:
        if isinstance(node, Leaf):
            index[node.path] = node.name
            try:
                present, value = _read(node, data.get(node.name))
            except forms.ValidationError as exc:
                if node.kind != "rows" or field_errors is None:
                    raise
                field_errors[node.name] = exc
                continue
            if present:
                _put(out, node.path, value)
        elif isinstance(node, Group):
            _put(out, node.path, {})
            _assemble(node.nodes, data, out, index, field_errors)
        else:
            index[(*node.path, node.discriminator)] = node.name
            index[node.path] = node.name
            raw = data.get(node.name)
            chosen = next((o for o in node.options if raw not in (None, "") and o.const == json.loads(raw)), None)
            if node.path:
                _put(out, node.path, {})
            target = _get(out, node.path)[1] if node.path else out
            if chosen is None:
                continue  # unchosen: the schema refuses the missing discriminator, on this field
            target[node.discriminator] = chosen.const
            _assemble(chosen.nodes, data, out, index, field_errors)


def _initial(nodes: tuple[Any, ...], settings: Any, out: dict[str, Any]) -> None:
    for node in nodes:
        if isinstance(node, Leaf):
            present, value = _get(settings, node.path)
            if present and node.kind != "const":
                out[node.name] = _show(node, value)
        elif isinstance(node, Group):
            _initial(node.nodes, settings, out)
        else:
            present, here = _get(settings, node.path) if node.path else (True, settings)
            const = here.get(node.discriminator) if present and isinstance(here, Mapping) else None
            chosen = next((o for o in node.options if o.const == const), None)
            if chosen is not None:
                out[node.name] = json.dumps(chosen.const)
                _initial(chosen.nodes, settings, out)


# --- Errors on fields ------------------------------------------------------------------------


def _flatten(error: Any, chosen_index: Any) -> Iterator[tuple[tuple[str, ...], str]]:
    """`(path, message)` per failure, descending into the chosen `oneOf` option."""
    path = tuple(str(p) for p in error.absolute_path)
    if error.validator == "oneOf":
        index = chosen_index(path)
        inner = [e for e in error.context or [] if index is not None and e.relative_schema_path[0] == index]
        if inner:
            for sub in inner:
                yield from _flatten(sub, chosen_index)
            return
    if error.validator == "required" and isinstance(error.instance, Mapping):
        for key in error.validator_value:
            if key not in error.instance:
                yield (*path, str(key)), "This field is required."
        return
    yield path, error.message


def schema_errors(schema: Mapping[str, Any], settings: Any) -> list[tuple[tuple[str, ...], str]]:
    """Every way `settings` fails `schema`, by settings path, with `oneOf` failures narrowed to the chosen option."""

    def chosen_index(path: tuple[str, ...]) -> int | None:
        present, here = _get(settings, path) if path else (True, settings)
        sub: Any = schema
        for key in path:
            sub = _subschema(sub, key, settings)
        options = sub.get("oneOf") if isinstance(sub, Mapping) else None
        if not present or not isinstance(here, Mapping) or not options:
            return None
        for i, option in enumerate(options):
            consts = {
                k: v["const"]
                for k, v in option.get("properties", {}).items()
                if isinstance(v, Mapping) and "const" in v
            }
            if consts and all(here.get(k) == v for k, v in consts.items()):
                return i
        return None

    validator = Draft202012Validator(schema)
    out: list[tuple[tuple[str, ...], str]] = []
    for error in sorted(validator.iter_errors(settings), key=lambda e: (list(e.absolute_path), e.message)):
        out.extend(_flatten(error, chosen_index))
    return out


def _subschema(schema: Mapping[str, Any], key: str, settings: Any) -> Any:
    props = schema.get("properties") if isinstance(schema, Mapping) else None
    if isinstance(props, Mapping) and key in props:
        return props[key]
    for option in schema.get("oneOf") or [] if isinstance(schema, Mapping) else []:
        if key in (option.get("properties") or {}):
            return option["properties"][key]
    return {}


def _field_for_path(form: forms.BaseForm, index: Mapping[tuple[str, ...], str], path: tuple[str, ...]) -> str | None:
    for end in range(len(path), 0, -1):
        name = index.get(path[:end])
        if name and name in form.fields:
            return name
    return SETTINGS_JSON if SETTINGS_JSON in form.fields else None


def put_refusals(form: forms.BaseForm, errors: list[tuple[str, str]]) -> None:
    """Put each `(field, message)` from the configuration service on its form field (-web-2)."""
    index: Mapping[tuple[str, ...], str] = getattr(form, "settings_index", {}) or {}
    for name, message in errors:
        if name == SETTINGS_PREFIX or name.startswith(f"{SETTINGS_PREFIX}."):
            path = tuple(p for p in name.split(".")[1:] if p)
            target = _field_for_path(form, index, path)
            text = message if target and target != SETTINGS_JSON else f"{name}: {message}"
            field = form.fields.get(target) if target else None
            if isinstance(field, RowsField):
                depth = next((end for end in range(len(path), 0, -1) if index.get(path[:end]) == target), len(path))
                text = _rows_message(field, path[depth:], message)
        else:
            target = name if name in form.fields else None
            text = message if target else (f"{name}: {message}" if name and name != "__all__" else message)
        form.add_error(target, text)


# --- The forms -------------------------------------------------------------------------------


class RunConfigurationForm(forms.Form):
    """The fields every configuration form has; built per component by `form_class_for`."""

    declaration: ClassVar[Declaration]
    component_registry_key: ClassVar[str]
    settings_plan: ClassVar[tuple[Any, ...] | None]  # None: the raw-JSON fallback
    fallback_reason: ClassVar[str]

    name = forms.CharField(max_length=255, strip=False, label="Name")
    description = forms.CharField(
        required=False, strip=False, widget=forms.Textarea(attrs={"rows": 3}), label="Description"
    )

    @property
    def typed(self) -> bool:
        return self.settings_plan is not None

    def clean(self) -> dict[str, Any]:
        data: dict[str, Any] = super().clean() or {}
        self.settings_index: dict[tuple[str, ...], str] = {}
        settings: Any = {}
        if self.settings_plan is None:
            raw = data.get(SETTINGS_JSON)
            try:
                settings = json.loads(raw) if isinstance(raw, str) and raw.strip() else None
            except json.JSONDecodeError as exc:
                self.add_error(SETTINGS_JSON, f"not JSON: {exc.msg} (line {exc.lineno})")
                return data
            if not isinstance(settings, dict):
                self.add_error(SETTINGS_JSON, "the settings are a JSON object")
                return data
        else:
            field_errors: dict[str, forms.ValidationError] = {}
            try:
                _assemble(self.settings_plan, data, settings, self.settings_index, field_errors)
            except forms.ValidationError as exc:
                self.add_error(None, exc)
                return data
            if field_errors:
                for field_name, error in field_errors.items():
                    self.add_error(field_name, error)
                return data
        schema = self.declaration.schema or {}
        put_refusals(
            self,
            [
                (f"{SETTINGS_PREFIX}.{'.'.join(p)}" if p else SETTINGS_PREFIX, m)
                for p, m in schema_errors(schema, settings)
            ],
        )
        data["settings"] = settings
        if "secret_ref" in data:
            data["secret_ref"] = data["secret_ref"] or ""
        return data


def _declaration_of(registry_key: str) -> Declaration:
    from tap_cares.registry import action_registry, collector_registry, emitter_registry
    from tap_cares.run_configuration import check_declaration
    from tap_cares.workflows.registry import workflow_registry

    held = [
        cls
        for cls in (
            r.get_optional(registry_key)
            for r in (collector_registry, emitter_registry, action_registry, workflow_registry)
        )
        if cls is not None
    ]
    if len(held) > 1:
        raise LookupError(f"{registry_key!r} is registered as more than one kind; its form cannot be chosen")
    if held:
        return check_declaration(held[0])
    raise LookupError(f"no collector, emitter, action or workflow is registered as {registry_key!r} in this process")


def _is_collector(registry_key: str) -> bool:
    """Whether `registry_key` is registered as a collector: the one kind whose run reconciles."""
    from tap_cares.registry import collector_registry

    return collector_registry.get_optional(registry_key) is not None


class _BlankableJSONField(forms.JSONField):
    """A JSON field whose empty value is shown as a blank box, not as the text ``null``."""

    def prepare_value(self, value: Any) -> Any:
        return "" if value is None else super().prepare_value(value)

    def clean(self, value: Any) -> Any:
        """A blank box, or a JSON object. Any other JSON is refused here, never read as "no stamp"."""
        cleaned = super().clean(value)
        if cleaned is not None and not isinstance(cleaned, dict):
            raise forms.ValidationError(
                "Enter a JSON object of dimension name to value, or leave the box blank to stamp nothing."
            )
        return cleaned


def _stamps(registry_key: str) -> bool:
    """Whether a configuration of `registry_key` may stamp dimensions: every kind but one that writes no GRIFT.

    An emitter and a workflow write none, and a stamp on either is refused when the configuration is
    saved (req-tap-cares-runconfig-stamp-dimensions-9), so the editor does not offer the field.
    """
    from tap_cares.registry import emitter_registry
    from tap_cares.workflows.registry import workflow_registry

    return all(registry.get_optional(registry_key) is None for registry in (emitter_registry, workflow_registry))


def _warn_of_sibling_stamps(request: HttpRequest | None, saved: Any) -> None:
    """Warn, after a save, that another configuration of the component stamps a key differently.

    The save stands whatever this finds (req-tap-cares-runconfig-stamp-dimensions-13).
    """
    if request is None:
        return
    from django.contrib import messages

    from tap_cares.stamp_dimensions import sibling_stamp_conflicts

    for conflict in sibling_stamp_conflicts(saved):
        messages.warning(request, conflict)


def form_class_for(
    registry_key: str, declaration: Declaration, *, stored_settings: Any = None
) -> type[RunConfigurationForm]:
    """The form for a configuration of the component `registry_key`: typed, or raw JSON naming why.

    TAP-IMPLEMENTS: req-tap-cares-runconfig-web@4d974e73b570/726fbe7446b1 (surface) — the one generic form drawn from any form-drawable
        CONFIG_SCHEMA, with the loud raw-JSON fallback.

    `stored_settings` are the settings an edit opens with (migrated in memory); when they hold a field
    the typed form would not show, the form falls back so a save cannot drop it.
    """
    if not declaration.configurable or declaration.schema is None:
        raise ValueError(f"{registry_key} is not configurable; its configuration has no form")
    fields: dict[str, Any] = {}
    reason = ""
    nodes: tuple[Any, ...] | None
    try:
        nodes = plan(declaration.schema)
        hidden = uncovered(nodes, stored_settings) if stored_settings else []
        if hidden:
            raise NotDrawable(f"the stored settings hold {', '.join(hidden)}, which the form would not show")
        for node in _walk(nodes):
            if isinstance(node, Leaf):
                made = _field_for(node)
                if made is not None:
                    fields[node.name] = made
            elif isinstance(node, Choice):
                fields[node.name] = forms.ChoiceField(
                    label=str(node.schema.get("title") or (node.path[-1] if node.path else node.discriminator)),
                    help_text=str(node.schema.get("description") or ""),
                    required=False,
                    choices=[("", "— choose —")] + [(json.dumps(o.const), o.title) for o in node.options],
                )
    except NotDrawable as exc:
        nodes = None
        reason = str(exc)
        fields = {
            SETTINGS_JSON: forms.CharField(
                label="Settings (raw JSON)",
                required=False,
                strip=False,
                widget=forms.Textarea(attrs={"rows": 12}),
                help_text=f"Raw JSON, because this component's settings cannot be drawn as a form: {reason}.",
            )
        }
        logger.warning("[d0b7] run configuration form for %s falls back to raw JSON: %s", registry_key, reason)
    if declaration.secret_kinds:
        fields["secret_ref"] = forms.CharField(
            required=False,
            max_length=512,
            label="Secret reference",
            help_text=f"The envelope this configuration uses, as scope:key; of kind {', '.join(sorted(declaration.secret_kinds))}.",
        )
    if declaration.overlap_within_configuration:
        fields["max_concurrent_runs"] = forms.IntegerField(
            required=False,
            min_value=1,
            label="Max concurrent runs",
            help_text="Optional: a tighter cap on live runs of this configuration. Blank adds no cap.",
        )
    if declaration.parallel_import:
        fields["import_workers"] = forms.IntegerField(
            required=False,
            min_value=1,
            label="Import workers",
            help_text=(
                "How many worker processes import a phase of batches. 1 imports in the run's own process. "
                "Only 1 works today: more than 1 is counted against this instance's TAP_IMPORT_WORKERS_TOTAL "
                "when a run starts, and the run's import is then refused until worker processes are built. "
                "Each worker costs about 300 MB of memory and one database connection. Blank declares none, "
                "and a run that imports a phase in parallel is then refused."
            ),
        )
    if _is_collector(registry_key):
        # A collector's configuration states both, and nothing is filled in: the switch has no
        # initial choice and the budget no initial number (req-tap-cares-runconfig-reconcile-2).
        fields["reconcile_authority"] = forms.TypedChoiceField(
            required=True,
            choices=[("", "— choose —"), ("true", "On"), ("false", "Off")],
            coerce=lambda value: value == "true",
            empty_value=None,
            label="Reconcile authority",
            help_text=(
                "Whether a run of this configuration may retire what it no longer observes. A run retires "
                "only when this is On and the collector's own switch is on too (manage.py arm_reconcile). "
                "Off: every run of this configuration is additive only."
            ),
        )
        fields["reconcile_budget"] = forms.IntegerField(
            required=True,
            min_value=0,
            label="Reconcile budget",
            help_text=(
                "The most candidates one run hands to falsifiers, and the most probes a collector that "
                "probes on its own makes in one run; each is counted separately. Candidates beyond it are "
                "recorded as undetermined for budget. 0 probes nothing. There is no default."
            ),
        )
    if _stamps(registry_key):
        # Optional on every kind whose runs write GRIFT. An emitter's configuration has no such field:
        # a stamp there would never be applied (req-tap-cares-runconfig-stamp-dimensions-1, -9).
        fields["stamp_dimensions"] = _BlankableJSONField(
            required=False,
            label="Stamp dimensions",
            widget=forms.Textarea(attrs={"rows": 3}),
            help_text=(
                'Optional. A JSON object of dimension name to a fixed value, for example {"team.env": "prod"} '
                "with a dimension of your own (a tap.* dimension is refused). Every node and edge a run of this configuration writes gets "
                "each one, and this value replaces one the component sends. Values are used exactly as "
                "written. Blank stamps nothing."
            ),
        )
    attrs = {
        **fields,
        "declaration": declaration,
        "component_registry_key": registry_key,
        "settings_plan": nodes,
        "fallback_reason": reason,
        "__module__": __name__,
    }
    return cast("type[RunConfigurationForm]", type("RunConfigurationSettingsForm", (RunConfigurationForm,), attrs))


def initial_for(form_class: type[RunConfigurationForm], config: RunConfiguration, settings: Any) -> dict[str, Any]:
    """A form's initial values for `config`, from its (migrated) `settings`."""
    initial: dict[str, Any] = {"name": config.name, "description": config.description}
    if "secret_ref" in form_class.base_fields:
        initial["secret_ref"] = config.secret_ref
    if "max_concurrent_runs" in form_class.base_fields:
        initial["max_concurrent_runs"] = config.max_concurrent_runs
    if "import_workers" in form_class.base_fields:
        initial["import_workers"] = config.import_workers
    if "reconcile_authority" in form_class.base_fields and config.reconcile_authority is not None:
        initial["reconcile_authority"] = "true" if config.reconcile_authority else "false"
    if "reconcile_budget" in form_class.base_fields:
        initial["reconcile_budget"] = config.reconcile_budget
    if "stamp_dimensions" in form_class.base_fields and config.stamp_dimensions:
        initial["stamp_dimensions"] = config.stamp_dimensions
    if form_class.settings_plan is None:
        initial[SETTINGS_JSON] = json.dumps(settings, indent=2, sort_keys=True)
    else:
        _initial(form_class.settings_plan, settings, initial)
    return initial


class RunConfigurationEditorDescriptor(EditorDescriptor):
    """The one editor for every component's run configurations (req-tap-cares-runconfig-web-2).

    Registered by `tap_cares` for `run_configuration` through `tap_web.registry.register_editor`. Edit
    goes through `get_form_class` / `get_editor_initial` / `handle_save`; create, which the generic
    shell has no hook for, through `create_form_class` / `handle_create`. A `not_configurable`
    configuration has no form: users never write it (req-tap-cares-runconfig-not-configurable-2).
    """

    entity_type = ENTITY_TYPE

    def _opened(self, obj: RunConfiguration) -> tuple[type[RunConfigurationForm] | None, Any, str]:
        from tap_cares.run_configuration_status import state_of

        state = state_of(obj)
        if state.not_configurable:
            return None, state.settings, "a not-configurable configuration offers no edit: its plugin's seed writes it"
        if state.component_unavailable or state.contradictory:
            return None, state.settings, "; ".join(m for _, m in state.problems) or "its component cannot be read"
        try:
            declaration = _declaration_of(state.component_registry_key)
        except Exception as exc:
            return None, state.settings, str(exc)
        return (
            form_class_for(state.component_registry_key, declaration, stored_settings=state.settings),
            state.settings,
            "",
        )

    def get_form_class(self, obj: Any) -> type[RunConfigurationForm] | None:
        return self._opened(obj)[0]

    def get_editor_initial(self, obj: Any) -> dict[str, Any]:
        form_class, settings, reason = self._opened(obj)
        if form_class is None:
            raise ValueError(f"run configuration {obj.entity_id} has no form: {reason}")
        return initial_for(form_class, obj, settings)

    def get_extra_context(self, obj: Any) -> dict[str, Any]:
        form_class, _, reason = self._opened(obj)
        return {
            "run_configuration_form_typed": bool(form_class and form_class.settings_plan is not None),
            "run_configuration_fallback_reason": form_class.fallback_reason if form_class else "",
            "run_configuration_no_form_reason": reason,
            "run_configuration_seeded_by": obj.seeded_by or "",
        }

    def handle_save(self, form: Any, obj: Any, request: HttpRequest | None) -> Any:
        """Save the changed fields through the configuration service; refusals go on their fields."""
        from tap_cares.services import update_run_configuration
        from tap_cares.services.run_configuration import RunConfigurationRefused

        data = form.cleaned_data
        changes: dict[str, Any] = {}
        for key in (
            "name",
            "description",
            "settings",
            "secret_ref",
            "max_concurrent_runs",
            "import_workers",
            "reconcile_authority",
            "reconcile_budget",
        ):
            if key in data and data[key] != getattr(obj, key):
                changes[key] = data[key]
        # A blank field and a stored null or {} all stamp nothing: only a real difference is a change.
        if "stamp_dimensions" in data and (data["stamp_dimensions"] or None) != (obj.stamp_dimensions or None):
            changes["stamp_dimensions"] = data["stamp_dimensions"] or None
        if not changes:
            return obj
        try:
            saved = update_run_configuration(obj.entity_id, **changes)
            _warn_of_sibling_stamps(request, saved)
            return saved
        except RunConfigurationRefused as exc:
            put_refusals(form, exc.errors)
            raise

    def create_form_class(self, component_registry_key: str) -> type[RunConfigurationForm]:
        """The empty form for a new configuration of `component_registry_key` (a `scope:key`)."""
        return form_class_for(component_registry_key, _declaration_of(component_registry_key))

    def handle_create(self, form: Any, component_registry_key: str, request: HttpRequest | None) -> RunConfiguration:
        """Create a configuration from a valid form through the configuration service."""
        from tap_cares.services import create_run_configuration
        from tap_cares.services.run_configuration import RunConfigurationRefused

        data = form.cleaned_data
        try:
            saved = create_run_configuration(
                component=component_registry_key,
                name=data["name"],
                description=data.get("description") or "",
                settings=data["settings"],
                secret_ref=data.get("secret_ref") or "",
                max_concurrent_runs=data.get("max_concurrent_runs"),
                import_workers=data.get("import_workers"),
                reconcile_authority=data.get("reconcile_authority"),
                reconcile_budget=data.get("reconcile_budget"),
                stamp_dimensions=data.get("stamp_dimensions") or None,
            )
            _warn_of_sibling_stamps(request, saved)
            return saved
        except RunConfigurationRefused as exc:
            put_refusals(form, exc.errors)
            raise
