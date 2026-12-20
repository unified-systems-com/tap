---
name: add-panel
description: Add a new panel type (or panel instance) to a TAP plugin or app. Use for any new dashboard widget, profile page, table panel, KPI/Finding strip, info window, or graph panel mounted on a Page.
allowed-tools: Read Write Edit Glob Grep Bash(scripts/dc exec -T web uv run --no-sync *) Bash(scripts/dc restart *) Bash(scripts/uuid7 *)
argument-hint: <plugin_or_app_slug> <panel_slug>
metadata:
  tap-audience: development
---

# Add a New Panel

> **Skill source-of-truth.** Canonical location: `tap_web/skills/add-panel/SKILL.md`. `.claude/skills/…` is a wiring symlink (`scripts/wire-skills.sh`). Edit the canonical. The canon is `tap_web/specs/spec-web-panels-standard.md`; where this skill and the spec disagree, the spec wins and this skill is the bug.

You are adding a panel to a TAP page. There are two distinct artifacts and you need to know up-front which you're creating:

- A **panel type** — a Python class that defines how a category of panels resolves data and renders. Lives in a plugin/app once; reusable across pages and consumers. Example: `FindingStripPanelType`, `KsiCompliancePanelType`, `tap_viz` graph panel.
- A **panel instance** — a `panel`-typed entity that mounts an instance of a panel type onto a specific page slot, with instance-specific configuration. Lives in GRIFT, owned by the *consuming* plugin (not the panel-type plugin).

Most "add a panel" requests need both. A few need only one — e.g. seeding a second instance of an existing panel type on a different page is instance-only; building a brand-new dashboard widget that no consumer needs yet is type-only.

## Best practices for TAP

The shared list is [AGENTS.md § Best practices for TAP](../../../AGENTS.md#best-practices-for-tap). For this skill, lead with:

- **Keep projects to data** (1): an instance plugin is bundles, Searches, Pages, panel configs, tags and layout hints.
- **Place and group from the graph** (7): containment from edges, arrangement from data-carried tags and typed fields.
- **Write programmatic layouts through the layout skill** (8): [`create-layout`](../../../tap_viz/skills/create-layout/SKILL.md) configures the tap_viz runtime; shared geometry lives in tap_viz.
- **Grow the owning plugin when a capability is missing** (2): add it once, by reviewed PR, where the concept lives, then use it from data.


## Authoritative Sources (read these first; do not guess from memory)

- **[`tap_web/specs/spec-web-page.md`](../../specs/spec-web-page.md)** — Page model, layout JSON shape, how slots work, `USES_PANEL` hotlink.
- **[`tap_web/specs/spec-web-panels-standard.md`](../../specs/spec-web-panels-standard.md)** — the standard panel types tap_web ships (`viewer`, `editor`, `table`, `flip`, `history`); read before deciding to author a custom type.
- **[`tap_web/specs/spec-web-panels-standard-table.md`](../../specs/spec-web-panels-standard-table.md)** — read first if your panel is tabular; the standard table panel may already cover the use case.
- **[`tap_grid/specs/spec-grid-traversal-language.md`](../../../tap_grid/specs/spec-grid-traversal-language.md)** — gryphon syntax for any data-loading queries the panel runs.
- **[`tap_grid/specs/spec-grid-search.md`](../../../tap_grid/specs/spec-grid-search.md)** — when the panel uses a Search entity instead of an inline gryphon string.
- **[`tap_grid/specs/spec-grift-v0.md`](../../../tap_grid/specs/spec-grift-v0.md)** — for seeding the panel instance and the page's `USES_PANEL` edge.

If a spec contradicts a pattern in code, flag it to the user — do not silently work around it.

## Step 1: Decide The Panel's Shape With The User

Before writing any code, agree on:

1. **Type or instance only?** Is this a brand-new panel category (type + instance), an additional instance of an existing type (instance only), or a hypothetical type with no consumer yet (type only)?
2. **Standard or custom?** Could this be one of the tap_web standard panel types (`viewer`, `editor`, `table`, `flip`, `history`)? If yes, prefer that — author a panel **instance** with the standard type's `view` and skip the panel-type code entirely. Only build a custom type when the standard panel can't express what you need (per the open-alerts panel-type requirement in the genericom plugin repo's spec; examples: plugin-defined columns the standard table can't express, row-detail expand-on-click, layout shapes outside the standard set).
3. **Plugin home for the type.** Generic panel types should live in `tap_web` so any plugin can use them. Domain-specific panel types live in the domain plugin (e.g. KSI Compliance Panel lives in `fedramp_20x_ksi`). Confirm before creating the directory.
4. **Plugin home for the instance.** Per the finding-strip instance-config requirement (genericom plugin repo's spec): the **consuming** plugin owns the instance, not the panel-type plugin. The Genericom landing's Finding Strip instance lives in the genericom plugin, not `fedramp_20x_ksi`.
5. **Slug, label, view path.** The panel type's `slug` (snake_case, e.g. `finding_strip`), `label` ("Finding Strip"), `view` template path (`<plugin>/panels/<slug>.html`).
6. **Data shape.** Where does the panel get its data? a Search built with Gryphon (the first choice), or, where Gryphon cannot express it, an `orm`-mode or `module` Search that the user has chosen over building the Gryphon capability (`req-grid-search-canonical-read`). For data-loading questions or gryphon limitations, see [`feedback_gryphon_in_development.md`](../../../../.claude/projects/-Users-george-Documents-code-tap/memory/feedback_gryphon_in_development.md) — **flag missing gryphon features to the user before falling back**.
7. **Configuration surface.** What does an instance configure? List every key that lives in `panel.config` (e.g. `tiles`, `column_mode`, `hide_header`, `entity_id_param`, etc.) and whether each is required or optional.
8. **Static assets.** CSS file, JS file (if any). Server-rendered panels often need no JS.
9. **Editor view.** Is in-page editing in scope for v0? Usually no; declare `editor_view = ""`.

Write down the agreed shape before generating code; it becomes the spec section in Step 7.

## Step 2: Author The Spec First

Spec-first is the standing rule (`CLAUDE.md`, *TAP Core Architectural Rules*: specifications are the canonical source of truth): new components must be driven by a spec before code lands.

**Where the panel's requirement lives (rule, 2026-09-02).** Every panel type has **one requirement
with acceptance criteria** (`req-<slug>-panel-<panel>`) before any code is written, and every panel
*instance* is covered by the requirement of the page that mounts it (or its own instance requirement
when the instance carries configuration worth validating). If the panel type belongs to a plugin
that has a plugin spec (`spec-<slug>-v0.md`), the requirement lives **there** — the plugin spec is the
durable place where every surface is built out, tweaked and validated over time — and this skill fills
its `#### Implementation` body and flips its status. Reusing a standard tap_web panel type needs no
panel-type requirement; the instance is covered by the mounting page's requirement unless its
configuration warrants an explicit instance requirement in the consuming plugin's spec. A standalone
panel spec (below) is for a panel type large enough to carry several requirements of its own; even
then the plugin spec's panel requirement points at it.

Place a standalone spec (when warranted) at:

- `<panel-type-plugin>/specs/spec-<plugin>-<panel>.md` for plugin-owned panel types (e.g. `spec-fedramp-20x-ksi-finding-strip.md`).
- `tap_web/specs/spec-web-panels-<panel>.md` for tap_web-owned types.

Required sections (model on [`spec-fedramp-20x-ksi-finding-strip.md`](../../../plugins/fedramp_20x_ksi/specs/spec-fedramp-20x-ksi-finding-strip.md)):

- Philosophy — what the panel is for, why it exists separate from sibling panels.
- Goals (numbered table).
- Requirements table at top with RIDs and statuses (initially `In Development`).
- Per-requirement sections, each with:
  - Status Details (when relevant — e.g. why this is `In Development` rather than `Approved for Development`).
  - Implementation (concrete file paths, class names, field names, configuration shape).
  - Acceptance Criteria table (ACIDs that prove the requirement is met).
  - Future bullets (deferred work that has a clear shape).
- Out Of Scope (v0).
- Future (forward-looking changes).

Typical RIDs for a panel-type spec:
- `req-<panel>-panel-type` — class shape, registration, slug, label, view, css, config_defaults.
- `req-<panel>-tile-schema` / `req-<panel>-config-schema` — what `panel.config` accepts.
- `req-<panel>-resolution` — how data loads, gryphon vs ORM, error semantics.
- `req-<panel>-rendering` — template structure, CSS conventions, empty state, header behavior.
- `req-<panel>-instance-config` — how consuming plugins seed instances.

Get user agreement on the spec before generating code. Update statuses to `Implemented` as each piece lands.

## Step 3: Author The Panel Type Class

Skip if you're authoring an instance only.

Create `<panel-type-plugin>/panels/<slug>/__init__.py` with the class shape demonstrated by [`FindingStripPanelType`](../../../plugins/fedramp_20x_ksi/panels/finding_strip/__init__.py):

```python
"""<Panel name> — <one-line purpose>."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from django.http import HttpRequest

    from tap_web.models import Panel

logger = logging.getLogger(__name__)


class <Class>PanelType:
    slug = "<snake_case_slug>"
    label = "<Human Label>"
    view = "<plugin>/panels/<slug>.html"
    css: list[str] = ["<plugin>/css/<slug>.css"]
    js: list[str] = []  # optional; usually empty for server-rendered panels
    editor_view = ""  # only set if in-page editing is in scope
    config_defaults: dict[str, Any] = {}  # safe defaults so an unconfigured instance still renders

    @classmethod
    def get_view_context(cls, panel: Panel, request: HttpRequest) -> dict[str, Any]:
        # Pull config off panel.config, run gryphon queries, return template context.
        # Wrap data loading in try/except so one failed query doesn't kill the page;
        # surface failures in the context (e.g. tile.error) and let the template render
        # an inline error indicator. See req-<panel>-error-handling.
        ...
```

### Class members the renderer reads

- **`slug`** — registry key. The panel page renderer matches an instance's `view` field against the registered type's `view` template path; the slug is also used in the HTMX panel URL.
- **`label`** — human-readable type name. Shown in admin / debug UIs.
- **`view`** — Django template path. Must exist under `<plugin>/templates/<plugin>/panels/<slug>.html`.
- **`css`** — list of static file paths. The page pipeline injects `<link>` tags for these.
- **`editor_view`** — separate template for an "edit mode" of the panel. Empty string if not supported.
- **`config_defaults`** — dict applied when a panel instance has no `config` field.
- **`get_view_context(panel, request)`** — `@classmethod` returning a dict the template renders. The panel argument is the `Panel` model instance; `request` is the HTTP request. **All data loading happens here**; the template should be dumb.

### Data loading

Default to **gryphon** for any read. Two shapes:

- **Search entity reference** (preferred when the query is reusable / shared):
  ```python
  from tap_grid.search import execute_search
  from tap_grid.models import Search
  search = Search.objects.get(entity_id=panel.config["search_id"])
  envelope = execute_search(search, inputs={...})
  ```
- **Inline gryphon string** (preferred when the query is panel-specific and not worth a separate Search entity):
  ```python
  from tap_grid.gryphon.executor import execute_gryphon_raw
  envelope = execute_gryphon_raw(query_str, inputs, db_alias="search_readonly")
  ```

Both return `{"nodes": [...], "edges": [...], "rows": [...], "info": {...}, "warnings": {...}}`. **Beware** of `Search.default_limit`: when set, the response is wrapped in `{count, limit, offset, results}` and you must read from `results.<key>` instead. Keep `default_limit` unset for badge / strip / tile-style panels whose JS reads `data.rows` at the top level.

### Error handling

Wrap each query in `try/except Exception as exc:` and:

- Log via `logger.exception(...)` so the traceback hits server logs.
- Surface the error string in the template context (e.g. `tile["error"] = str(exc)`).
- Return a valid context dict regardless — the panel must not crash the page.

## Step 4: Author The Template

Create `<panel-type-plugin>/templates/<plugin>/panels/<slug>.html`:

```html
<div class="tap-panel tap-panel--<panel-slug-kebab>">
    {% if not panel.config.hide_header %}{% include "tap_web/panel_header.html" %}{% endif %}
    {% if <context-key> %}
    <div class="tap-<panel>">
        ...render the data...
    </div>
    {% else %}
    <div class="tap-<panel>--empty">No <thing> configured.</div>
    {% endif %}
</div>
```

### Template conventions

- **Outer wrapper** is `<div class="tap-panel tap-panel--<panel-slug-kebab>">`. The `tap-panel` base class is global; `tap-panel--<panel>` is panel-specific.
- **Optional header** via `{% include "tap_web/panel_header.html" %}`, suppressed by `panel.config.hide_header`.
- **Empty state** must render even when the data list is empty — never produce an empty container.
- **Error rendering** — when a tile / row / section has an `error` field set by the resolver, render an inline error indicator with the message in the `title` attribute for hover.
- **Links are panel config, never a route in code** (`req-tap-plugin-arch-core-names-no-plugin`, AP-18 in [`specs/spec-tap-antipatterns.md`](../../../specs/spec-tap-antipatterns.md)). A panel type in core (`tap_web`, `tap_viz`) takes its link targets from the instance's config — `row_url_template` (table panel, badge-set info window), `nav_rules` (graph panel), `detail_page_slug` / `entity_id_var` (batch panels) — and falls back to something generic (`/object/`, a plain row) when none is set. It never names a plugin's slug, type or page in its Python, template or JavaScript; the plugin that owns the page sets the config on its own panel instance, in its own bundle. The `core-names-no-plugin` guard fails a core panel that names one. If a panel needs core to know about a plugin, stop and ask for a generic mechanism.

### Tailwind: invoke /tailwind-rebuild after a class change

Templates use Tailwind utility classes (e.g. `flex`, `w-full`, `text-slate-500`, `sm:grid-cols-3`). The compiled stylesheet at `tap_web/static/tap_web/css/tailwind.css` is committed to git and regenerated **on demand** by the `/tailwind-rebuild` skill — there is NO container watcher, by design ([`tap_web/specs/spec-web-tailwind-pipeline.md`](../../specs/spec-web-tailwind-pipeline.md) explains the rationale).

If your panel template adds or removes Tailwind utility class strings (anything in a `class="..."` attribute — `flex`, `gap-4`, `text-amber-300`, responsive variants like `sm:grid-cols-3`, arbitrary values like `max-w-[90rem]`), invoke `/tailwind-rebuild` before declaring the panel done. The skill installs the pinned binary (cached after first use), rebuilds the CSS, and you commit the regenerated `tap_web/static/tap_web/css/tailwind.css` alongside the template change.

Scanned content paths: `tap_web/templates`, `tap_viz/templates`, and `plugins/**/templates`. Plugin templates are covered — utilities used only inside a plugin template will be in the compiled output after the skill runs (`req-web-tailwind-pipeline-content-paths`).

If you skip the skill after adding a new class, the symptom is "class attribute set on the element, computed style ignores it." This is NOT a CSS-specificity bug — the rule simply doesn't exist in the compiled CSS. Recognize on sight, invoke the skill, retry. Recovery procedure if the skill itself fails: [`docs/misc/doc-dev-tailwind-rebuild.md`](../../../docs/misc/doc-dev-tailwind-rebuild.md).

## Step 5: Author The CSS

Create `<panel-type-plugin>/static/<plugin>/css/<slug>.css`:

- Class names follow BEM: `.tap-<panel>`, `.tap-<panel>__<element>`, `.tap-<panel>--<modifier>`.
- Color palette defaults to TAP's slate scale (`#64748b` slate-500, `#1e293b` slate-800, `#94a3b8` slate-400, `#e2e8f0` slate-200). Domain-specific brand colors require explicit justification.
- Numeric values use `font-variant-numeric: tabular-nums` so digit width stays stable across refresh.
- Use CSS-only `:has()` overrides scoped to the panel class when the panel needs to influence enclosing page layout (see [`panel-open-alerts.css`](../../../plugins/genericom/static/genericom/css/panel-open-alerts.css) for an example).

## Step 6: Register The Panel Type

Edit the panel-type plugin's `apps.py`:

```python
from tap_plugins.base import TapPluginConfig


class <Plugin>Config(TapPluginConfig):
    def ready(self) -> None:
        super().ready()
        from plugins.<plugin>.panels.<slug> import <Class>PanelType
        from tap_web.registry import panel_type_registry

        panel_type_registry.register("<slug>", <Class>PanelType)
```

The registration **must** happen in `AppConfig.ready()` — earlier registration sites run before all apps load and miss dependencies. The registry is a `ScopedRegistry` keyed by plugin scope; the `register("<slug>", cls)` call binds the slug to the class for the duration of the process.

## Step 7: Seed The Panel Instance

Skip if you're authoring a panel type only.

In the **consuming plugin's** GRIFT directory (e.g. `plugins/genericom/grift/pages-<panel>.grift.json`):

```json
{
  "metadata": {"grift_version": "1", "spine_version": 2, "type_versions": {"<each type the bundle carries or names>": 1}},
  "_reserved": {},
  "batches": [
    {
      "batch_entity": {
        "entity_id": "<scripts/uuid7>",
        "entity_type": "batch",
        "name": "<Plugin> <Panel> v0.1.0",
        "dimensions": {}
      },
      "batch_node": {
        "source": "plugins.<consuming-plugin>",
        "name": "<Plugin> <Panel> v0.1.0",
        "description": "<one-line purpose>"
      },
      "nodes": [
        {
          "entity": {
            "entity_id": "<scripts/uuid7>",
            "entity_type": "panel",
            "name": "<Instance Name>",
            "dimensions": {"tap.graph": "web"}
          },
          "node": {
            "slug": "<consuming-plugin>-<panel>",
            "name": "<Instance Name>",
            "view": "<panel-type-plugin>/panels/<slug>.html",
            "editor_view": "",
            "config": {
              "hide_header": true,
              "<config-keys>": ...
            }
          }
        }
      ],
      "edges": [
        {
          "entity": {
            "entity_id": "<scripts/uuid7>",
            "entity_type": "edge",
            "name": "Page USES_PANEL <Panel>",
            "dimensions": {}
          },
          "edge": {
            "from_entity_id": "<page-entity-id>",
            "to_entity_id": "<panel-entity-id>",
            "edge_type": "USES_PANEL",
            "properties": {"hotlink": {"model": "page", "spec": "page-panels", "value": "<slot-name>"}}
          }
        }
      ]
    }
  ]
}
```

### GRIFT bookkeeping

- All UUIDs come from `scripts/uuid7`. Never hand-shape.
- `panel.view` **must** match the panel type's `view` attribute exactly. Mismatch → page renders nothing for that slot.
- `USES_PANEL` edge `properties.hotlink.value` must match the slot name in the page's `layout.columns.<col>.rows.<row>.panel-id`. The slot name is independent of the panel slug — pages own slot names.
- Register the new GRIFT bundle in the consuming plugin's `tap-plugin.toml` under `[grift]`, with a key matching the file's base name (without `.grift.json`).

### Iterating on a panel instance

Per `req-tap-plugin-arch-iterative-dev`:

- **Version bump** (always valid): create a new batch with a fresh `batch_entity_id` and a bumped name (`v0.1.0` → `v0.2.0`). Node and edge entity IDs inside the batch stay stable so upsert applies.
- **Force re-import** (DEBUG-only): `import_plugin_grift <plugin> --force-batches=<batch_id>`.

Editing GRIFT in place without one of those paths is silently ignored.

## Table panels bound to searches — the rules that bit (2026-09-02, the status wall)

The standard table panel (`spec-web-panels-standard-table.md`) is search-bound and declarative;
most of a table is `Panel.config`. These are the things that cost a round trip each on the first
real one (git-serious's status wall, `tap_plugin/git_serious/grift/landing.grift.json`):

- **Envelope mode OR projection mode — the panel follows the envelope's shape.** `RETURN r`
  yields `nodes` and a node table; `RETURN a.x AS col, …` yields `rows` and zero `nodes`, and the
  table renders the rows (`req-web-stdpanel-table-rows`, tap#432): each `columns[].field` names a
  RETURN alias, `link`'s `href_template` takes `{alias}` placeholders, and `row_url_template` makes
  a whole row a link. A join (an assignment, a rule and its policy) is a projection table, not a
  custom panel. ORDER BY a field path never works on a traversal pattern (tap#298). Prove it before
  seeding: `execute_search(...)` under `acting_as(get_builtin_actor(COLLECTOR))` and check
  `len(envelope["nodes"])` or `len(envelope["rows"])` — for a projection the envelope's
  `info.total_count` counts nodes (0), so read the rows, not it.
- **Page inputs reach the search coerced by its own schema.** `?workflow_id=123` arrives as a string;
  the panel passes it through `tap_grid.search.inputs_from_query`, which coerces by the search's
  `input_schema` type. Declare the input's real type (`integer`) — an untyped or `string` schema
  silently matches nothing against an integer field.
- **Paging is real for every search type.** A Gryphon search executes whole; `execute_search` pages the
  envelope by `limit`/`offset` and records `info.total_count`, so the footer's "showing 200 of 826" is
  true (tap#299). Set `default_page_size` deliberately — the client-side baselines and sparklines
  compute over the loaded page, and the sample size column discloses that.
- **Everything declarative lives in `columns[]`.** `formatter` + `formatter_params` (`link` with
  `href_field` / `href_template` / `text`; `elapsed` with `start` / `end` / `require_field`;
  `baselineRatio` / `baselineN` with `baseline.group_by` / `where` / `min_n`; `sparkline` with
  `group_by` / `x` / `href_template`; `iconMap` with `icons` / `labels`; `entityType` with `show` / `tone` (an entity-type column's icon and display name, resolved from the type's published `ENTITY_ICON` / `ENTITY_NAME` — never hand-write an `iconMap` / `toneBadge` map keyed by entity type); `tailSegment`;
  `conclusionBadge`), `header_tooltip` for the heading's pop-over, `width` / `widthGrow`, `headerSort`.
  Panel-level: `height` (px, Tabulator-owned scroll with a sticky header), `refresh_seconds` (↻ button
  + interval selector — never a countdown the reader can watch), `quick_filter`.
  `show_all_rows: false` drops the `All` entry from the Rows selector (a long table stays paged);
  table-level `empty_text` replaces the generic "No results." when there are no rows.
  A column's `wrap: true` wraps its long text onto several lines (the row grows) instead of an ellipsis.
- **Split what sorts.** A derived number a reader would sort by (a ratio, a sample size) is its own
  column; a decoration (▲) never carries the only copy of a number.
- **The third state names its window.** A table whose rows mean "not observed" states, in its panel
  description, the window that produced them ("the last 10 runs per repository") — a grey cell that
  reads as *never* when it means *not in the window* is the `bypass_actors` failure again.
- **A page that scrolls.** A full-bleed page whose graph must keep a definite height uses a `vh` row
  (`75vh`) for the graph and `auto` rows for the tables, each table with its own `height`; `fr` rows
  collapse once `auto` rows exceed the viewport.
- **Trigger glyphs ship in core.** `/static/tap_web/icons/trigger-*.svg` (push, pull request, schedule,
  manual, chained, platform; Octicon-derived, NOTICE alongside) — map a vendor's event vocabulary onto
  them with `iconMap`, do not copy SVGs into the plugin.
- **A live table needs a moving feed.** `refresh_seconds` over a grid nothing writes to is theatre;
  the consumer declares the collector's `Schedule` bundle (build-collector, Step 9) and observes a fire.

## Graph panels and their scene searches — the rules that bit (2026-09-10, the machinery views)

A graph panel is a projection over a *scene*: one or more Searches whose nodes and edges the panel
merges and pre-bakes, then hands to the tap_viz runtime (`spec-viz-projection.md`,
`spec-viz-nested-projection.md`). Almost everything expensive or silent about a graph panel is in
the scene, not the drawing. These cost a day between them on the git-serious machinery views
(tap#402):

- **`icon-badge` is the node style, unless you are formally told otherwise.** Set the projection's
  `definition.node_style` to `{"mode": "icon-badge"}`: each node's type icon becomes a badge at its
  upper-left corner, containers included, which is the look every TAP graph shares. `"default"`
  (the icon as the node body) is a deliberate exception that needs an explicit ask. It is not a way to
  make a small icon look bigger. When an icon renders tiny or off-centre as a badge, the SVG is the
  bug: give it `width`/`height` and a square `viewBox`. Ruled by George 2026-09-22 after the highbar
  landing diagram shipped `"default"` tiles and hand-drew account icons in the upper-right.
- **A search that filters on a dimension brackets the key.** `WHERE n.dimensions["tap.graph"] = "web"`,
  never `n.dimensions.tap.graph`: dimension keys contain dots, and the dotted path matches nothing without
  an error (tap#781, `req-grid-dimension-query-form` in `tap_grid/specs/spec-grid-dimension.md`).
- **The scene's edge search names the edge types it draws.** `panel-graph.js` keeps only edges whose
  BOTH endpoints are in the node set — that is a guard against adding an edge to a graph that has no
  such node, **not a fetch strategy**. Leaning on it (`"filters": {}`, "the panel filters by
  node-set") reads as a supported contract and is how three pages ended up shipping every edge on
  the grid: 19,349 fetched, 214 drawable, a 23 MB fragment. Narrow it: `filters:
  {"edge_type__in": [...]}` goes straight to `Edge.objects.filter(**filters)` and `edge_type` is
  indexed. Result: 23 MB → 1.8 MB, panel 2.5 s → 0.4 s. Keep the client-side filter; it is cheap
  and it is the reason the unfiltered version looked free.
- **Derive that type list from what DRAWS, not from the projection's source.** On this scene two
  types that render — `PROTECTS_REF`, `TRIGGERS_WORKFLOW` — appear nowhere in either projection
  module, because a panel draws every edge whose endpoints are present whatever its type. A list
  read off the code would have dropped them with no error. Take the union of drawn types across
  every page that shares the search, then walk EVERY edge type on the grid and confirm each
  exclusion has an endpoint that is not a scene node. Record the rule in the search's description:
  when the scene gains a node type, its edges must be added.
- **Point panels at one Search; never copy the definition.** A Search is a grid entity and
  `USES_SEARCH` crosses plugin boundaries — git-serious-double-tap's tap lanes point at
  git_serious's scene searches. Three pages each grew their own copy of one definition because
  copying a working search is the path of least resistance.
- **Cross-bundle references decide which bundle owns a shared Search.** Bundles import in the order
  `tap-plugin.toml` declares. An edge whose endpoint is defined in a later bundle dangles and is
  DROPPED on a fresh import (seed mode is `dangling_edge_mode="warn"`). Check what already
  references what before choosing a home — here `repository.grift.json` already referenced
  `landing.grift.json`, so landing had to own it.
- **Edge endpoints are immutable, and re-pointing one in a bundle fails SILENTLY.** Changing a
  `USES_SEARCH` edge's `to_entity_id` and re-importing reports success, imports the batch, and
  changes nothing — the old edge survives and keeps the old search live. Delete the stale edge
  through the service layer (`tap_grid.services.delete_edge`) first, then re-import. Verify by
  reading the live edge back, never by a clean import result. **Deleting live grid edges is a
  destructive operator action, not a build step: name the exact edges, get the human's go-ahead,
  and write the cleanup into the PR so whoever runs it on another grid knows it is required.**
- **Dropping a node from a bundle needs `grid.delete`, which the seed actor does not hold.** On a
  forced re-import the removed node becomes a batch-sweep candidate and the sweep is refused:
  `actor lacks capability 'grid.delete'` (the bootloader's bundle is `grid.import_grift` +
  `grid.write`). Bites only on a forced re-import of an existing grid — a fresh install never had
  the node and a normal boot is skip-if-exists — but it means a shipped bundle cannot express "this
  entity is gone". Plan the cleanup as an operator step and say so in the PR.
- **Profile the panel FRAGMENT, not the query.** On this scene the database read was 110 ms and
  building the same rows into search envelopes was 4–5 s — roughly 250 µs per edge. Timing the
  query would have shown nothing wrong. `curl -w "ttfb=%{time_starttransfer} total=%{time_total}
  size=%{size_download}"` the panel URL first; it separates server work from payload immediately.
- **A click on a container node hits the child drawn inside it.** In a nested projection jobs sit
  inside their workflow's box, so a `nav_rules` entry for the workflow alone leaves most of the box
  dead. Give the child its own rule (`workflow_job` names its workflow with `workflow_path`, not
  `path`). `url_template` takes dotted `{data.<field>}` placeholders, so a node can route to a
  parameterized page; a placeholder with no value voids the link and the node stays un-navigable
  (`req-viz-panel-click-semantics-8`).
- **Containment is positional, not structural.** No Cytoscape compounds: children carry
  `_viewport_parent` and are placed inside the parent's bounding box
  (`req-viz-nested-projection-bounded-layer`). A first cut written against compounds draws nothing.
- **Synthetic nodes need their colours in `data`.** The base stylesheet maps `fill_color`,
  `border_color` and `label_color` off each node's data (`panel-graph.js`), so a node a layout
  module invents renders blank until it carries them plus explicit label styles.
- **Verify a graph panel by presence, and know what the harness cannot do.** Count nodes and edges
  in the live `cy` instance and read the failure-path log site — "no error selector matched" is not
  a pass (`drive-browser`). A synthetic node *click* could not be driven headlessly here (cytoscape
  registered no tap for any node, including ones whose rules were untouched), so verify navigation
  by reading `nav_url` off the node data and loading that URL directly.

## Step 8: Wire The Page Layout (If Needed)

If you're adding a new slot to an existing page or seating the panel on a new page, follow the **[`add-page`](../add-page/SKILL.md) skill** for the page-side work. It owns the page-layout JSON grammar, the `USES_PANEL` hotlink invariant, the `panel-id` slot semantics, and the rules for adding-a-slot-to-existing-page vs creating-a-new-page.

A panel instance on its own does nothing — it must be mounted on a page via a `USES_PANEL` edge whose `properties.hotlink.value` matches the page's `panel-id` slot. Use `add-page` for that wiring.

## Step 9: Verify End-To-End

Restart the web service if you registered a new panel type (so `AppConfig.ready()` runs):

```bash
scripts/dc restart web
```

Re-import GRIFT:

```bash
scripts/dc exec -T web uv run --no-sync python manage.py import_plugin_grift <consuming-plugin>
```

Visit the page in a browser and confirm:

- The panel renders.
- Data loads (or the empty state renders cleanly).
- CSS is applied (no FOUC, no missing class names).
- HTMX swap re-init works if the panel has interactive JS.

Use Playwright to screenshot any new panel — per [`feedback_playwright_verify.md`](../../../../.claude/projects/-Users-george-Documents-code-tap/memory/feedback_playwright_verify.md). Save screenshots to `screenshots/` (gitignored).

## AI affordances (before the PR)

Ask two questions about what you just built (owner ruling 2026-12-07; roster
[tap#1870](https://github.com/unified-systems-com/tap/issues/1870)):

- **Use and operate (priority a):** what would an agent need to read to help someone use this, or to run the
  product built on it?
- **Manage and diagnose (priority b):** what would an agent need to read to manage this on a running instance, or
  to tell why it failed?

Development on TAP from within TAP is a distant priority c: note it only when it is obvious. List each candidate
in the PR body: the question, the data it needs, the owning app or plugin, the capability, the priority. "None" is
a fine answer, and it goes in the PR body only. Then draft the same rows for the owner's roster and post them only
on the user's yes: tap#1870 for work on TAP and unified-systems-com plugins, or wherever another owner tracks such
things (ask; never post another organisation's design to ours). Do not build one unasked:
[`create-ai-affordance`](../../../tap_ai/skills/create-ai-affordance/SKILL.md) is the build path, and it starts
from written user questions.

## Step 10: Spec Sync

- Flip every requirement and ACID from `In Development` → `Implemented` once the panel renders correctly end-to-end.
- Update the spec's requirement-status table at the top to match.
- If any docs reference the panel's RIDs, update them per the doc-spec sync rules in [`specs/spec-docs.md`](../../../specs/spec-docs.md).

## Common Mistakes (do not commit any of these)

- **Authoring a custom type when a standard panel works.** Always check `tap_web/specs/spec-web-panels-standard*.md` first. Authoring a one-off custom panel that should have been a standard table panel creates duplicate code paths that drift apart.
- **Seeding instances from the panel-type plugin.** The Finding Strip panel type lives in `fedramp_20x_ksi`, but the Genericom landing instance lives in `plugins/genericom/`. Cross-pollination here couples the type to one consumer and blocks reuse.
- **`panel.view` doesn't match the type's `view`.** Page renders nothing for that slot. Triple-check this when you bump a batch after a rename — the GRIFT instance and the panel-type class must move in lockstep.
- **Forgetting `panel_type_registry.register()` in `AppConfig.ready()`.** Symptom: panel slug is unknown to the renderer; HTMX swap returns 404. Registration **must** be in `ready()`, not at module import time.
- **Setting `default_limit` on a Search whose results the JS reads from `data.rows`.** Pagination wraps the response in `data.results.rows`. Status badges and tile-style panels that hit `/api/v1/searches/{id}/execute` and read `data.rows` will silently fail.
- **Ids drawn from a pool.** A batch of UUIDs minted at the start of a session handed back an id already used as an edge, then as a batch, and the importer refused both bundles. `scripts/uuid7` per id, in the command that writes it; assert uniqueness inside the bundle before writing; in zsh `${arr[0]}` is empty.
- **Hand-shaped UUIDs in GRIFT.** Always use `scripts/uuid7`. The hand-shaped synthetic style was retired; new shapes will not pass the synthetic-UUID lint.
- **`USES_PANEL.properties.hotlink.value` doesn't match the page's `panel-id` slot.** Hotlink validation fails with `missing edges for: [...]` or `extra edges: [...]`. Slot name is the source of truth on the page; the edge property mirrors it.
- **An unfiltered edge search on a graph panel.** `"filters": {}` with "the panel filters by node-set" in the name is not a design — it ships every edge on the grid so the browser can throw 99% away, and it gets worse with every collection tick. Name the edge types the scene draws (tap#402).
- **Missing empty state in the template.** Empty data lists must render an empty-state element with helpful text, not an empty container.
- **Skipping the spec.** Per CLAUDE.md feedback, new components must be driven by a spec. If none exists, draft one before coding (Step 2).
- **Reading the graph in the panel code.** A panel gets its data from a Search. If Gryphon falls short, **put the choice to the user** (build the Gryphon capability, or an `orm`/`module` Search) and do not query the graph from the panel itself.

## Quick Reference: Anatomy Of A Panel

```
plugins/<panel-type-plugin>/
├── apps.py                                    # registers the type in ready()
├── panels/
│   └── <slug>/
│       └── __init__.py                        # PanelType class (Step 3)
├── templates/<plugin>/panels/
│   └── <slug>.html                            # template (Step 4)
├── static/<plugin>/css/
│   └── <slug>.css                             # styling (Step 5)
└── specs/
    └── spec-<plugin>-<panel>.md               # the spec (Step 2)

plugins/<consuming-plugin>/
├── tap-plugin.toml                            # registers the GRIFT bundle
└── grift/
    └── pages-<panel>.grift.json               # panel instance + USES_PANEL edge (Step 7)
```

## Existing Panels For Reference

When designing a new panel, skim one of these end-to-end first to anchor your approach:

- **Finding Strip** — generic configurable tile strip, gryphon-driven. [`spec-fedramp-20x-ksi-finding-strip.md`](../../../plugins/fedramp_20x_ksi/specs/spec-fedramp-20x-ksi-finding-strip.md), [`panels/finding_strip/`](../../../plugins/fedramp_20x_ksi/panels/finding_strip/).
- **KSI Compliance View** — domain-specific table with plugin-defined columns. [`spec-fedramp-20x-ksi-compliance-view.md`](../../../plugins/fedramp_20x_ksi/specs/spec-fedramp-20x-ksi-compliance-view.md).
- **KSI Indicator Profile** — single-entity detail page with gryphon hub-and-spoke loading. [`spec-fedramp-20x-ksi-indicator-profile.md`](../../../plugins/fedramp_20x_ksi/specs/spec-fedramp-20x-ksi-indicator-profile.md).
- **Genericom Open Alerts** — Tabulator-backed table panel with grouping, formatters, and HTMX re-init. [`spec-genericom-open-alerts-table.md`](../../../plugins/genericom/specs/spec-genericom-open-alerts-table.md).
- **tap_viz Graph Panel** — Cytoscape-rendered graph panel with status badges and projection runtime. [`spec-viz-panel.md`](../../../tap_viz/specs/spec-viz-panel.md).
