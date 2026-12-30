---
name: add-model
description: Add a new TAP-managed BaseModel to an existing plugin or app. Use when extending an existing plugin or app with a new entity type (e.g. adding Evidence to fedramp_20x_ksi).
allowed-tools: Read Write Edit Glob Grep Bash(scripts/dc exec -T web uv run --no-sync *)
argument-hint: <plugin_or_app_slug> <model_class_name>
metadata:
  tap-audience: development
---

# Add a New BaseModel

> **Skill source-of-truth.** Canonical location: `tap_grid/skills/add-model/SKILL.md`. `.claude/skills/…` is a wiring symlink (`scripts/wire-skills.sh`). Edit the canonical. The canon is `tap_grid/specs/spec-grid-entity.md`; where this skill and the spec disagree, the spec wins and this skill is the bug.

You are adding a new TAP-managed entity type to an existing plugin or app. The model becomes a typed BaseModel subclass, gets an Entity-spine row per instance, and is reachable through the service layer, GRIFT, and the edge system.

## Best practices for TAP

The shared list is [AGENTS.md § Best practices for TAP](../../../AGENTS.md#best-practices-for-tap). For this skill, lead with:

- **Declare vocabulary contract-first** (3): start from the `BaseModel` contract and the spec, not a neighbouring model.
- **Key identity on stable columns** (4): stable source identifiers stored as fields, scoped by what makes them unique.
- **Record null for unobserved** (5): empty means observed-empty; null means nobody has looked.


## Authoritative Sources (read these first; do not guess from memory)

- **[`tap_grid/specs/spec-grid-entity.md`](../../specs/spec-grid-entity.md)** — BaseModel contract, dual schema requirement, dimensions, display metadata, validation hooks. This is canonical; everything below is operational summary.
- **[`tap_grid/specs/spec-grid-node.md`](../../specs/spec-grid-node.md)** — node display projection (Entity.name as subordinate of model name), revision counter, tombstone delete.
- **[`tap_grid/specs/spec-grid-icon.md`](../../specs/spec-grid-icon.md)** — icon key format, SVG requirements.
- **[`tap_grid/specs/spec-grid-history.md`](../../specs/spec-grid-history.md)** — django-simple-history is on BaseModel; concrete subclasses get history tables automatically.
- **[`tap_grid/specs/spec-grid-hotlink.md`](../../specs/spec-grid-hotlink.md)** — read this if your model carries references to other entities inside a JSON field.
- **[`tap_plugins/specs/spec-tap-plugin-manifest-v0.md`](../../../tap_plugins/specs/spec-tap-plugin-manifest-v0.md)** — manifest registration (where the model gets wired in).

If a spec contradicts a pattern in code, flag it to the user — do not silently work around it.

## Step 1: Confirm the Shape With the User

**Work from the BaseModel contract, not from examples.** Do not copy the shape of another model, including one in the plugin you are working on or one you just read. A field that is right in its own model can be wrong in yours. Derive every field from the contract above and from this model's own source, and use existing models only to check what you derived. A session that generated plugin stubs by copying `aws_core`'s model shape copied its `configuration` field too. That field holds raw boto3 responses in `aws_core`; in the copies nothing filled it, and it had to be removed from about 45 models across six plugins.

Before writing code, gather:

1. **Plugin or app slug** (e.g. `fedramp_20x_ksi`, `tap_grid`).
2. **Model class name** (PascalCase) and **`ENTITY_TYPE` slug** (snake_case). These usually match. If not, justify.
3. **Display metadata**: `ENTITY_NAME` (human-readable), `ENTITY_DESCRIPTION` (1-2 sentences), `ENTITY_ICON` (kebab-case key).
4. **Dimensions** — what `DEFAULT_DIMENSIONS` should new instances carry? Dimension-less BaseModels are a design red flag; require justification before allowing one.
5. **Fields** — name, type, defaults, required-on-create. For each non-trivial field, confirm whether it appears in `FIELD_CRUD_SCHEMA`, `FIELD_VALIDATION_SCHEMA`, or both, and what JSON Schema it validates against.
5a. **Who else already holds each fact?** For every field, ask whether some other node type on the grid already carries that exact value. Search by fact, not by type or field name — `aws_iam_oidc_provider.url` and `oidc_issuer.issuer_url` are the same string under different names, in different plugins, with nothing keeping them consistent. If a substrate (`*_core`) already holds the fact, **traverse to it instead of copying it**; if a genuine boundary forces the duplicate, tag every site `TAP-KNOWN-DUPE(<group-id>)` and add the group row to `specs/spec-tap-known-dupes.md` in the same change. The [`build-domain-vocabulary`](../build-domain-vocabulary/SKILL.md) skill's Step 1 has the search commands.
5b. **A free-form JSON field needs a named source.** Before you add a `JSONField` whose schema is a bare `{"type": "object"}` (or `"array"`), name the source whose payload fills it: the API call, response, or document the collector writes into it. If you cannot name one, do not add the field. A field is added when a source fills it, not in case one might later.
6. **`get_name()` strategy** — what's the canonical display name expression? (Entity.name is auto-synced from this; see `req-grid-node-display`.)
7. **Hotlink-bearing JSON fields** — does any field hold IDs that should map to graph edges? If yes, plan the `HOTLINKS` declaration alongside the field. Any edge you introduce here MUST follow the edge-naming discipline in the [`add-edge`](../add-edge/SKILL.md) skill: name the specific mechanical relationship, never a bare/philosophical verb (`PROTECTS`, `DEPENDS_ON`) and never a generic containment/`CONTAINS` edge that conflates several relationships — one edge, one relationship.
8. **Identity — how is one of these found again?** (`req-grid-entity-natural-key`.) Either the constituting properties, `NATURAL_KEY = ("<field>", …)` — the source's *stable* identifiers first (a numeric id, an ARN, an oid); a name only where the source offers nothing better; never a dimension value, never a timestamp — or `NATURAL_KEY = KEYLESS` with a one-sentence `NATURAL_KEY_REASON` for a type that observes no source object (a run, a fire, a registration). Leaving it undeclared fails `test_no_core_type_is_undeclared`; "keyless by default" is not a state. Prefer a column. Where the source's identity genuinely lives inside a JSON document, an entry may be a dotted path into a `JSONField` — `("repo_id", "location.route")` (`req-grid-entity-natural-key-14`): the value keeps its JSON type (`123` is not `"123"`), a missing key and a JSON `null` are both "unobserved" (the row cannot be found again, exactly as for a null column), `""` is observed-empty and searchable, and the root field must be a `JSONField` (a schema in `FIELD_VALIDATION_SCHEMA` is checked for the key). The grid generates an expression index for it; the declaration lands as a migration.
9. **Containment — does this node contain children that must retire with it?** `CONTAINMENT_EDGES = ("<EDGE_TYPE>", …)` names the edge types cascade follows (`req-grid-service-delete-cascade`); every one must also appear in `OUTBOUND_EDGES`, which stays the permission declaration and carries no delete semantics. Undeclared means reference: never followed. Work the **delete tree** out explicitly before writing the tuple — see "Designing the delete tree" below.
10. **History — does TAP need this type's past values?** Leave `TRACK_HISTORY` undeclared (default `True`) unless the owner decides otherwise. `TRACK_HISTORY = False` (`req-grid-history-optout`) removes the type's `Historical<Type>` table: the spine, `flip_map` and `BatchEvent`s still say who changed it, when and through which batch, but not what the values were before. It fits a type re-collected from its source on a schedule; it does not fit analyst-asserted data or configuration whose change over time is the question. Flipping it later drops (or creates an empty) history table in the plugin's next migration. The choice is visible without reading the class: registration stamps it onto `EntityType.track_history`, `validate_plugin` lists opted-out types under `history-opt-outs` (info), and the `grid.history_agreement` health probe reports a row that disagrees with its class.

Write down the agreed shape before generating code; it becomes the spec section in Step 6.

### Designing the delete tree

`delete_node(x, cascade="contained")` retires `x` and then walks **only** the edge types each model lists in `CONTAINMENT_EDGES`, breadth-first, retiring every live far node it reaches and ending every edge incident to a retired node. The declaration is per model: a child type contains its own children only if *it* declares so. Draw the tree before you declare it — one line per edge type — and ask, for each outgoing edge type:

- **Does the far node exist only as a part of this one?** A workflow's jobs, a repository's rulesets, a forum's posts: ending the parent ends them. That is containment. A repository's *owner*, a job's *runner*, a post's *author*: they exist on their own and other things point at them. That is a reference — the edge ends when the near node retires (the endpoint rule), the far node stays.
- **Could the far node have a second live parent?** A node with two containing parents retires with the **first** parent that cascades (`req-grid-service-delete-cascade`, ruled). If that would be wrong — a shared account reached from two repositories must not retire because one repository disappears — it is not containment, whatever the edge is called. Shared things stay off `CONTAINMENT_EDGES`.
- **Does the chain stop where you think it stops?** Containment is followed only through types that declare it. If `repository` contains `workflow` and `workflow` declares nothing, a cascade from the repository retires the workflow and *stops*: the workflow's jobs stay live with their edges ended by the endpoint rule. Declare each level, or accept the stop on purpose.
- **Is the edge type spelled exactly as its definition?** `CONTAINMENT_EDGES` must be a subset of `OUTBOUND_EDGES` (guarded at class creation), and every slug in both must resolve to a defined edge — a `.edge.json` in this plugin's manifest, a declared dependency's, or a core edge. A renamed definition leaves both declarations reading as valid while the cascade follows an edge nothing will ever carry; the boot-time check `tap_grid.E004` refuses the stack and `validate_plugin`'s `edge-declarations` check fails the plugin, so run the validator after any edge rename (Issue# 583 - tap).
- **Does identity depend on a fact the model does not carry?** A cascade is only as good as the
  node it starts from being the node you meant. If the natural key rests on something computed
  in a collector's id recipe — a host, a case fold, a normalized form — the generated search
  cannot filter it and a second spelling mints a second node behind an unchanged edge, which
  strands a row where nothing will look for it. **Put the fact in a column and key on the
  column.** Ruled by George 2026-09-20 on `tap-plugin-github-core#164` and `#165`, which were
  exactly this twice: a platform host that lived only in the id, and a secret name the recipe
  upper-cased while the stored field kept GitHub's spelling. Adding a column is cheap; if it
  buys precision at the cost of a little more data it is worth it. Keep the reported value
  beside the canonical one when they differ — what was reported and what the thing IS are two
  facts, and only one of them is identity. A node's DIMENSIONS are not an escape hatch here:
  the generated search ignores them on purpose, because dimension values vary by collection
  path, so a dimension filter would fail to find a row's own previous write
  (`req-grid-entity-natural-key-10`).
- **Is this type the middle of a compound edge?** A flow, session or finding that sits between a sender and a receiver declares `COMPOUND_EDGE` (`req-grid-edge-compound`, `tap_grid/specs/spec-grid-edge.md` § Compound Edges): its `source` / `destination` role edges (named `<KIND>_SOURCE` / `<KIND>_DESTINATION`, see the `add-edge` skill), optional `carrier` and `path` (`TRAVERSES_COMPONENT`), and `retires_with`, the ends whose retirement retires this node too, by a plain delete or a cascade. A role edge is never in `CONTAINMENT_EDGES`. The declaration says nothing about history; leave `TRACK_HISTORY` to the item-10 decision like any other type.
- **How big can the closure get?** One contained cascade may discover at most `TAP_CASCADE_MAX_CLOSURE` nodes (default 5000), root included, shared children counted once; over the cap the whole cascade is refused and nothing is written. A type whose subtree can exceed that is a design question, not a settings question.

The cascade confirmation corpus (`tap_grid/cascade_corpus/`, `spec-grid-cascade-corpus.md`) holds seventy-odd worked examples — chains, diamonds, cycles, references at each depth, blocked branches, undeclared levels — with the exact retired sets each produces. When a declaration is not obvious, find the scenario that matches your shape and read its `note`.

## Step 2: Create the Model File

Create `<plugin_or_app>/models/<model_slug>.py`. Required class members (see `spec-grid-entity.md` for the full contract):

```python
"""<Model> — <one-line description>."""

from typing import Any, ClassVar

from django.db import models

from tap_grid.models import BaseModel


class <Model>(BaseModel):
    """<Docstring: what the model represents and why it's distinct from siblings.>

    Spec: <plugin>/specs/<spec-name>.md
    """

    ENTITY_TYPE: ClassVar[str] = "<slug>"
    ENTITY_NAME: ClassVar[str] = "<Display Name>"
    ENTITY_DESCRIPTION: ClassVar[str] = "<1-2 sentence description>"
    ENTITY_ICON: ClassVar[str] = "<kebab-case-icon-key>"
    DEFAULT_DIMENSIONS: ClassVar[dict[str, str]] = {"<key>": "<value>"}

    # Identity: how one of these is found again (req-grid-entity-natural-key).
    # Stable source identifiers first; or KEYLESS + NATURAL_KEY_REASON for a type
    # that observes no source object. Undeclared fails the guard.
    NATURAL_KEY: ClassVar[tuple[str, ...]] = ("<stable_id_field>",)

    # Containment: edge types whose far nodes retire with this one
    # (req-grid-service-delete-cascade). Must be a subset of OUTBOUND_EDGES.
    CONTAINMENT_EDGES: ClassVar[tuple[str, ...]] = ()

    # FIELD_CRUD_SCHEMA: what the API accepts on create/update.
    FIELD_CRUD_SCHEMA: ClassVar[dict[str, Any]] = {
        "name": {"type": "string", "minLength": 1},
        # ...
    }

    # FIELD_VALIDATION_SCHEMA: what the model validates before save.
    # Often duplicates CRUD_SCHEMA; can be stricter (e.g. enums, regex).
    FIELD_VALIDATION_SCHEMA: ClassVar[dict[str, Any]] = {
        "name": {"validation": "jsonschema", "schema": {"type": "string", "minLength": 1}},
        # ...
    }

    CREATE_REQUIRED: ClassVar[list[str]] = ["name"]

    # Optional: HOTLINKS for JSON fields that reference other entities.
    # See spec-grid-hotlink.md.
    # HOTLINKS: ClassVar[list[dict]] = [...]

    name = models.CharField(max_length=255, blank=True, default="")
    # ... other fields ...

    class Meta(BaseModel.Meta):
        db_table = "<table_name>"

    def get_name(self) -> str:
        return self.name or ""

    def __str__(self) -> str:
        return self.get_name()
```

### Field gotchas

- **Reserved names**: the history model defines these names itself, so a model field with one of them is silently never recorded in history: no error, and makemigrations stays clean. Avoid `instance`, `instance_type`, `next_record`, `prev_record`, `revert_url`, `history`, `history_id`, `history_date`, `history_change_reason`, `history_type`, `history_object`, `history_user`, `history_user_id`, and the history base's `batch_id`, `event_start`, `event_end` and `event_precision`. The boot check `tap_grid.E007` and `validate_plugin`'s `history-fields` check refuse one (`req-grid-history-fields`); `tap_grid.history.history_reserved_names(Model)` gives the exact set for a model. An Anchore field named `instance` was lost this way before it shipped (Issue# 1743 - tap).
- **`tap_` names are core's**: never name a field `tap_<anything>`, and never give one a `db_column` that starts with `tap_` or a foreign key called `tap` (its column is `tap_id`); the comparison ignores case. A `tap_` field reaches a type only by inheriting the core mixin that supplies it, unchanged. Boot refuses anything else (`tap_grid.E008`) and so does `validate_plugin` (`reserved-prefix`). A run-minted type inherits `tap_cares.runs.RunMinted` instead of declaring a run field, and lists `tap_run_id` in its `NATURAL_KEY` (`req-tap-cares-run-id`; boot check `tap_cares.E003`). A vendor's own name such as `run_id` is yours to use. Naming for every kind of name on a grid model is in `tap_grid/specs/spec-grid-node.md`, *Naming Conventions For Grid Models* (`req-grid-node-reserved-prefix`, `req-grid-node-naming`).
- **Nullable fields**: prefer `blank=True, default=""` for strings, `null=True` for nullable foreign keys / numbers. The dual schema must reflect nullability; see `spec-grid-entity.md` § "Nullable field handling."
- **Indexes**: add `db_index=True` on fields you'll filter by; Django creates the index in the migration automatically.
- **JSON fields**: only with a named source (Step 1, item 5b). Use `JSONField(default=dict, blank=True)` and validate with a `jsonschema` entry in `FIELD_VALIDATION_SCHEMA`.

### `get_name()` is the source of truth

Per `req-grid-node-display`, `Entity.name` is a subordinate projection of `get_name()` and gets re-synced on every save. Don't store a separate canonical-display name; derive it from your fields in `get_name()`.

If the model has a `name` field, it must explicitly override `get_name()` (usually `return self.name or ""`). Do not rely on `__str__()` or the presence of a `name` field; inherited `BaseModel.get_name()` returns `""`, and the save pipeline will project that empty value onto `Entity.name`.

## Step 3: Re-export From `models/__init__.py`

Add the model to the package's re-export so `from <plugin>.models import <Model>` works:

```python
from .<model_slug> import <Model>

__all__ = [
    # ...existing exports...
    "<Model>",
]
```

## Step 4: Register in the Plugin Manifest

Edit `<plugin>/tap-plugin.toml`. Under `[models]`, add the dotted path:

```toml
[models]
<entity_slug> = "<plugin_dotted_path>.models.<model_slug>.<Model>"
```

The `entity_slug` key on the left **must** equal the model's `ENTITY_TYPE`. Any mismatch surfaces as a manifest validation error.

For first-party apps (e.g. `tap_grid`, `tap_viz`), models are typically auto-registered via the registry; check existing app conventions before adding manifest entries.

## Step 5: Make and Apply Migrations

```bash
scripts/dc exec -T web uv run --no-sync python manage.py makemigrations <plugin_or_app>
scripts/dc exec -T web uv run --no-sync python manage.py migrate
```

Review the generated migration before applying. Confirm:

- The `<entity_slug>` table is created.
- A `historical<entity_slug>` table is created (django-simple-history).
- Indexes match what your `db_index=True` fields requested.

### The model's event time

Every node model declares `EVENT_TIME`, beside `NATURAL_KEY`: when the thing happened or held in the world, as its source states it (`req-grid-entity-event-time`). The grid derives the spine's `event_start`, `event_end` and `event_precision` from the field you name, on every save; nothing a collector or a caller supplies reaches those columns.

```python
from tap_grid.event_time import NO_EVENT_TIME, Interval, Moment, from_epoch_seconds

EVENT_TIME = Moment("published_at", "published")                      # it happened at one time
EVENT_TIME = Interval("created_at", "created")                        # it holds from then on; the source states no end
EVENT_TIME = Interval("created_at", "created", end="deleted_at")      # the source states an end
EVENT_TIME = Moment("first_seen", "first_seen", reader=from_epoch_seconds)   # the source sends a count of seconds
EVENT_TIME = NO_EVENT_TIME                                            # this type has no such time, on purpose
```

- **The kind** is one of `occurred`, `created`, `first_seen`, `published`. It becomes the row's `tap.time` dimension, which is the grid's to write: never define or write a dimension named `tap.time`. The bare name `time` is not reserved and is a plugin's to use.
- **Keep the field as the source sent it.** The typed field holds the source's value in the source's own form (rule 22). Do not convert a time in the collector, and do not change a field's type to suit the spine. A field that already holds a date, a date-time with a zone, or text in a FHIR `dateTime` form (`2026`, `2026-12`, `2026-12-01`, `2026-12-01T18:30:00Z`) needs nothing more.
- **Any other form needs a reader.** Name a function with `reader=` (and `end_reader=` for an interval's end; each end has its own). The grid calls it with the stored value and reads what it returns: a date, a date-time **with a zone**, FHIR text, or `None` for "no time". Core ships `from_epoch_seconds` and `from_epoch_milliseconds`. For anything else, and for a source's "unset" marker such as `-1`, write your own: a plain function at module level (not a lambda, a nested function, a method or a `functools.partial`), or name it by path, `"package.module:function"`. It must be pure; if it raises, the grid stores no event time for that row, warns, and the write goes on. With a reader the field may be of any type, a JSON field included, and the function receives the value as the model holds it.
- **A last sighting is not an end.** An interval's end is only a time the source states as the end (deleted, terminated, expires). `last_seen` stays an ordinary field, as every other time the source gives does (rules 7 and 14). The grid never closes an interval because a collector stopped seeing the object.
- **Changing a reader changes meaning.** The version record keeps the function's name, not its code. If you change what it returns, raise `MODEL_VERSION` by hand and run `manage.py rederive_event_time --as <user>` (rule 28).

**A time inside a JSON field.** Where the source's time sits inside a JSON field and has no column of its own, name the member: `EVENT_TIME = Moment("configuration", "created", member="CreationDate")`, or `member=("Status", "StartedAt")` for a nested one, and `end_member=` for an interval's end. Keys are text; a list position is not a member. An absent or null member is "no time" and warns of nothing. Add `reader=` only where the member holds a form the grid does not read (a count, text with no zone); the reader is then given the member's value, not the whole field (`req-grid-entity-event-time` rules 29 and 30).

### The model's version

A new model states no version and is at version 1. When you later change an existing model's definition (a field added, removed or retyped, a constraint, the natural key, the service schema, the edge rules it declares, its `EVENT_TIME` declaration), raise `MODEL_VERSION` on the class by one, ship the migration that moves the stored rows and ends by calling `tap_grid.model_version.set_applied_version("<slug>", <new version>)` in the same transaction, and record the new version with `manage.py model_versions --record --app <plugin>` so `<plugin>.model_versions.json` gains its entry; plugin validation fails a recorded type whose definition changed while its version did not. The check cannot see a change of meaning that leaves the definition alone, such as a field that now holds seconds where it held milliseconds or a new convention inside a JSON field: raise the version by hand for that too, because a document written under the old meaning must not be read as the new one. A migration that removes a field also removes that column from the type's history table, so its old values are gone from the grid. See `req-grid-entity-model-version` in `tap_grid/specs/spec-grid-entity.md`.

Every version after the first needs a link from the version before it, or plugin validation fails. Declare it in `model_links.py` at the root of your plugin package, in one name, `LINKS`, keyed by type slug and then by the version the link arrives at:

```python
from tap_grid.version_links import Break, Step, TypeLinks

def _to_2(fields):          # what ONE record asserts at version 1 -> the same at version 2
    if "summary" in fields:
        fields["description"] = fields.pop("summary")
    fields.pop("legacy_code", None)
    return fields

LINKS = {"myplugin__thing": TypeLinks(links={2: Step(_to_2, renames={"description": "summary"}, drops=("legacy_code",))})}
```

A step is plain code over the mapping it is given. It never imports the model class, reads no other record and no database, and adds no default: a record may be partial, and a field the sender did not send stays unsent. Declare what the step costs, because the guard compares the two versions and fails what is not declared: `drops` for a removed field, `renames` for a field that changed its name, `derived` for a new field built from one old field (never from two), `may_refuse` where a field is narrowed or made required and some old records cannot be carried (raise `RecordRefused` for those), and `key` or `key_refused` where the natural key changes. Where no step can exist, declare `Break("the reason")`; an import that would cross it is refused. An import upgrades an older document through these links before it validates it (`req-grid-entity-model-version` rules 9 to 26).

**The migration that ships a version.** Stored rows reach the new version through core's adapter, never by writing the table from the migration yourself: the adapter gives each changed row a new revision, a history row and a maintenance batch event, keeps each field's source attribution with the source that asserted it, and writes the applied version last. Call it once per version from a `RunPython`, after the operations that add the columns your step writes and before the ones that remove a column it reads or change a column's type:

```python
from django.db import migrations, models
from tap_grid.version_migration import apply_version

def to_version_2(apps, schema_editor):
    apply_version(apps, schema_editor, "<your type slug>", to_version=2)

class Migration(migrations.Migration):
    dependencies = [("<your app>", "0003_previous"), ("tap_grid", "0001_baseline")]
    operations = [
        migrations.AddField("widget", "title", models.CharField(max_length=64, null=True)),
        migrations.AddField("historicalwidget", "title", models.CharField(max_length=64, null=True)),
        migrations.RunPython(to_version_2, migrations.RunPython.noop),
        migrations.RemoveField("widget", "label"),
        migrations.RemoveField("historicalwidget", "label"),
    ]
```

`makemigrations` writes the schema operations, for the model and for its history model; you add the `RunPython` and put it in that order. Keep the migration atomic (the default): a refused or failed migration then changes nothing and leaves the applied version where it was. The adapter refuses, naming what it found, when the step refuses a record; when the step declares `tightens_edges` and a live edge breaks the new rules (retire or correct those edges through an ordinary batch and migrate again; retirement by id works while the versions disagree); and when a field changes type and a history value cannot be converted. For that last case you may name the field in the step's `discards_history`, which leaves such history values empty and reports how many, and is allowed only where the new field can be empty. A field you remove takes its history column with it: its old values are then gone from the grid, so say so in your release notes. A field built from more than one old field is refused; keep the old fields beside the new one, or declare a break.

## Step 6: Update or Add the Spec

Specs are authoritative. Either:

- Add a new requirement to an existing plugin spec (e.g. a new section in `spec-<plugin>-v0.md` or a sibling `spec-<plugin>-<model>.md`), OR
- Author a fresh spec file if the model introduces a new domain concept.

The requirement should:

- Have a stable RID (`req-<plugin>-<model>`).
- List ACIDs covering field schema, dimensions, display metadata, history, and any model-specific invariants.
- Set Status: `In Development` while you build, then flip to `Implemented` after Step 9 passes.

If the model affects existing requirements (changes a behavior, deprecates a field), update those requirements' Status and notes — spec drift is a bug.

## Step 7: Add an Icon (if `ENTITY_ICON` is set)

Drop the SVG at `<plugin>/static/<plugin>/icons/<icon-key>.svg`. Read [`spec-grid-icon.md`](../../specs/spec-grid-icon.md) for size, viewBox, and color requirements (TAP convention is `currentColor`; vendor brand colors require explicit justification).

If an existing icon fits, the new model can share an icon key — that's acceptable and idiomatic.

**AWS service models (`aws_core`):** do not hand-author the SVG. Run the `get-aws-icons` skill (`plugins/aws_core/skills/get-aws-icons/`) for the model's `ENTITY_ICON` key — it sources the official AWS Architecture icon (downloaded on demand to tmp, never committed) and installs it normalized to the existing 80×80 branded `aws_core` convention. The "vendor brand colors require explicit justification" clause above is satisfied for AWS service icons by recognizability plus consistency with their 30+ peers; the icon-spec's 24×24/`currentColor` line is a known, separate drift.

## Step 8: Tests

Add tests that exercise behavior, not implementation. Minimum coverage:

- **Create-via-service-layer**: the model can be created through `create_node()` with valid input.
- **Validation**: required fields are enforced; field schemas reject invalid input.
- **Display projection**: `Entity.name` is set correctly after create and re-synced after save (per `req-grid-node-display`).
- **Dimensions**: `DEFAULT_DIMENSIONS` is applied to new instances.

Place tests in `<plugin>/tests/test_<model_slug>.py`. Use the service layer for setup; reach for direct ORM only when intentionally testing model-level behavior (per CLAUDE.md "Testing Framework").

## Step 9: Verify and Sync

```bash
# Run the new model's tests.
scripts/dc exec -T web uv run --no-sync pytest <plugin>/tests/test_<model_slug>.py -v

# Run the plugin's full test suite.
scripts/dc exec -T web uv run --no-sync pytest <plugin>/tests/ -v

# Type-check and lint.
scripts/dc exec -T web uv run --no-sync mypy <plugin>/
scripts/dc exec -T web uv run --no-sync ruff check <plugin>/
```

Once green:

- Flip the spec requirement Status from `In Development` → `Implemented`.
- Update the spec's requirement-status table at the top of the file to match.
- If docs reference any RIDs you changed, follow the doc-spec sync rules in [`specs/spec-docs.md`](../../../specs/spec-docs.md).

## Common Mistakes (do not commit any of these)

- **Skipping the spec.** Per CLAUDE.md feedback, new components must be driven by a spec. If none exists, draft one before coding.
- **Using direct ORM writes in tests** for service-layer behavior. Use the service layer; reserve ORM-only tests for explicitly model-level behavior.
- **Forgetting `Meta(BaseModel.Meta)`.** Without it, you'll lose the inherited `abstract = False` / db conventions.
- **Adding `HistoricalRecords` directly to the new model.** Don't — it's already on the abstract `BaseModel` (`inherit=True`); concrete subclasses get history tables automatically.
- **Leaving `NATURAL_KEY` undeclared, or declaring it from a name, a dimension value or a timestamp.** Undeclared fails the guard; a name-keyed type churns on rename; a dimension value is a collection-path artefact; a timestamp is never identity. `KEYLESS` with a reason is the honest declaration for a type that observes no source thing.
- **Putting cascade semantics on `OUTBOUND_EDGES`.** That declaration is edge *permission*. Containment is `CONTAINMENT_EDGES`, a dedicated tuple; a guard fails if it names an edge `OUTBOUND_EDGES` does not permit.
- **Storing a denormalized display-name field.** Use `get_name()` and let the BaseModel save pipeline keep `Entity.name` in sync.
- **Re-modelling a concept a substrate already owns.** A vendor-side record and a neutral thing are two nodes linked by an edge, not one node doing both jobs and not two nodes each holding the same fact. The settled pattern: `github_core__github_repository` (settings/hosting facts) `HOSTS_REPOSITORY` → `git_core__git_repository` (the neutral thing) — the type is neutral, the key is per-observer, and each shared fact lives on exactly one side.
- **A field that restates another field on the same model.** `name` set to the same value as `full_name`, or `default_branch` beside a `default_ref` that is the same fact with a prefix. Derive one from the other, or drop one — two writable copies drift the first time only one of them is updated.
- **Writing migrations that mix data and schema changes.** Keep them separate; data migrations get their own file.
