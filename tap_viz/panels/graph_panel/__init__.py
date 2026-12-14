"""Graph Panel — built-in viz panel type for search-backed Cytoscape graph display.

Search binding:
  Panel links to a Layout via a USES_LAYOUT edge (Panel -> Layout).
  Layout links to a Search via a USES_SEARCH edge (Layout -> Search).
  Binding is pure topology — earliest-created edge wins. (The v0 role-name
  edge properties `layout-id`/`search-id` were deleted 2026-08-10 as unread
  remnants; future role-named multi-search binding rides a hotlink, see
  spec-viz-system.md.)

Rendering:
  Server-side: the linked Search executes during panel fragment rendering.
  The resulting nodes and edges are JSON-encoded and embedded in the template
  for Cytoscape to consume client-side.  Search inputs are forwarded from
  request.GET so that context parameters (e.g. entity_id) reach the search.

  Nodes and edges are returned in GRIFT extended layer format so the template
  receives icon_url, shape, url_id, from_name, to_name without additional
  panel-side enrichment.

Read-only: no graph or layout mutation occurs in this panel.
"""

from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import jsonschema

from tap.jsonfiles import jsonschema_validate
from tap_web.utils import graph_script_ids

# Accept only a narrow set of height values from panel config so the value can
# be emitted into an inline style attribute safely. Allowed:
#   - "100%"
#   - an integer-px value like "420px" (1..9999)
# Anything else falls back to the default (legacy 420px behaviour).
_ALLOWED_PANEL_HEIGHT = re.compile(r"^(100%|[1-9][0-9]{0,3}px)$")
_DEFAULT_PANEL_HEIGHT = "420px"


def _sanitize_panel_height(raw: Any) -> str:
    if isinstance(raw, str) and _ALLOWED_PANEL_HEIGHT.match(raw):
        return raw
    return _DEFAULT_PANEL_HEIGHT


if TYPE_CHECKING:
    from django.http import HttpRequest

    from tap_web.models import Panel

logger = logging.getLogger(__name__)


# Declarative node-click navigation. A panel's config may carry a `nav_rules`
# array; graph_panel matches each rendered node against the rules and stamps a
# `nav_url` onto the node's `display.tap_viz` lane, which panel-graph.js turns
# into a single-tap navigation. Routing lives in the consumer's panel config
# (e.g. samsite's landing graph) — graph_panel only interprets this generic
# shape, so no consumer URLs leak into the platform.
#
# A rule matches by `entity_type` (and optional `where` equality against
# per-model `data` fields), then yields a URL from exactly one of:
#   - url_template: a static/internal path carrying "{...}" placeholders, each
#     a dotted path into the node ("{entity_id}", "{data.full_name}"). A
#     placeholder with no value voids the whole link, so a node never navigates
#     to a page that cannot answer for it.
#   - url_field:    read a per-model `data` field (e.g. github html_url).
# `external: true` opens the target in a new tab.
_NAV_RULES_SCHEMA: dict[str, Any] = {
    "type": "array",
    "items": {
        "type": "object",
        "required": ["entity_type"],
        "properties": {
            "entity_type": {"type": "string", "minLength": 1},
            "where": {"type": "object", "additionalProperties": {"type": "string"}},
            "url_template": {"type": "string", "minLength": 1},
            "url_field": {"type": "string", "minLength": 1},
            "external": {"type": "boolean"},
        },
        "oneOf": [
            {"required": ["url_template"]},
            {"required": ["url_field"]},
        ],
        "additionalProperties": False,
    },
}


# Settle mode (spec-viz-label-sizing § Settle Mode). One shape for the per-class dial: the exponent that sets how far
# the element follows the zoom, and the band, as multiples of the element's own base size, that holds it.
_ZOOM_CLASS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "exponent": {
            "type": "number",
            "minimum": 0,
            "maximum": 1,
            "description": (
                "How far this class follows the zoom: on-screen size is base * zoom^exponent. 1 is the renderer's own "
                "geometric scaling, 0 is constant on-screen size. Omitted: the top-level `exponent`."
            ),
        },
        "min_scale": {
            "type": "number",
            "exclusiveMinimum": 0,
            "maximum": 1,
            "description": "Floor of the on-screen size as a multiple of the element's base size (at most 1).",
        },
        "max_scale": {
            "type": "number",
            "minimum": 1,
            "maximum": 10,
            "description": "Ceiling of the on-screen size as a multiple of the element's base size (at least 1).",
        },
    },
}

ZOOM_SETTLE_SCHEMA: dict[str, Any] = {
    "description": (
        "Settle mode: keep fonts, borders, edge widths and icon cards a similar size on screen at any zoom. Nothing is "
        "written while the viewer zooms; once the zoom has been still for `debounce_ms` the sizes are rewritten once "
        "for the zoom reached. Off unless `enabled` is true."
    ),
    "type": "object",
    "additionalProperties": False,
    "required": ["enabled"],
    "properties": {
        "enabled": {
            "type": "boolean",
            "description": "True turns settle mode on for this panel. Absent or false leaves the graph as it is.",
        },
        "debounce_ms": {
            "type": "integer",
            "minimum": 0,
            "maximum": 5000,
            "description": "Milliseconds the zoom must stay still before the sizes are rewritten. Default 150.",
        },
        "exponent": {
            "type": "number",
            "minimum": 0,
            "maximum": 1,
            "description": (
                "Default zoom exponent for every class: on-screen size is base * zoom^exponent, then clamped. 0 is "
                "constant on screen, 1 is no policy. Default 0.3."
            ),
        },
        "classes": {
            "type": "object",
            "additionalProperties": False,
            "description": "Per-class overrides of the exponent and the clamp band. An absent class takes the defaults.",
            "properties": {
                "font": {
                    **_ZOOM_CLASS_SCHEMA,
                    "description": "Node, parent and edge label font sizes. Default band 0.85 to 1.45 of base (12 to 20 px around 14 px).",
                },
                "border": {
                    **_ZOOM_CLASS_SCHEMA,
                    "description": "Node and parent border widths. Default band 0.6 to 1.7.",
                },
                "edge": {**_ZOOM_CLASS_SCHEMA, "description": "Edge line widths. Default band 0.6 to 1.7."},
                "arrow": {**_ZOOM_CLASS_SCHEMA, "description": "Edge arrowhead scale. Default band 0.6 to 1.7."},
                "icon": {
                    **_ZOOM_CLASS_SCHEMA,
                    "description": "Icon-node card width and height (icon nodes only). Default band 0.6 to 1.7.",
                },
            },
        },
        "texture_on_viewport": {
            "type": "boolean",
            "description": (
                "Draw motion frames from a bitmap (Cytoscape textureOnViewport): 4-7 ms frames instead of 35-45 ms, but "
                "soft while moving. Default false; needs a visual check before use."
            ),
        },
    },
}

#: The backdrop class of the graph container, by the panel's `background` config (req-viz-panel-background).
#: Grid is the default (Q78: an explicit required key would change every existing panel config). `dots` draws
#: the dot backdrop in its place; the grid CSS is not changed.
_BACKGROUND_CLASSES: dict[str, str] = {"grid": "tap-cy-static-grid", "dots": "tap-cy-static-dots"}

#: Panel.config of a Graph panel. Keys the panel reads; others pass through untouched.
GRAPH_CONFIG_SCHEMA: dict[str, Any] = {
    "description": "Config of a Graph panel. Only the keys named here are read; any other key is ignored.",
    "type": "object",
    "properties": {
        "height": {
            "type": "string",
            "pattern": _ALLOWED_PANEL_HEIGHT.pattern,
            "description": "Graph height: `100%` to fill the slot, or whole pixels such as `420px` (default).",
        },
        "hide_header": {"type": "boolean", "description": "When true, omit the panel's name heading."},
        "nav_rules": {
            **_NAV_RULES_SCHEMA,
            "description": "Declarative node-click navigation: the first rule matching a node yields its URL.",
        },
        "zoom_settle": ZOOM_SETTLE_SCHEMA,
        "background": {
            "type": "string",
            "enum": list(_BACKGROUND_CLASSES),
            "description": "Backdrop of the graph: `grid` (default, the grid lines) or `dots` (a dot on an 18px pitch).",
        },
    },
}


def _background_class(config: Any) -> str:
    """The backdrop class for the panel's `background` config: `dots` only when asked for, `grid` otherwise.

    A value the schema refuses (anything but grid or dots) falls back to the grid, the default, and is logged:
    the schema is where it is refused (req-viz-panel-background-1), and the view still renders.
    """
    raw = (config or {}).get("background") if isinstance(config, dict) else None
    if raw is None:
        return _BACKGROUND_CLASSES["grid"]
    # A stored list or dict is unhashable: the membership test must not see it (it would raise, not fall back).
    if isinstance(raw, str) and raw in _BACKGROUND_CLASSES:
        return _BACKGROUND_CLASSES[raw]
    logger.warning("[b7e2] Graph panel background config ignored: %r is not grid or dots", raw)
    return _BACKGROUND_CLASSES["grid"]


def _zoom_settle_attr(config: Any) -> str:
    """The panel's `zoom_settle` config as a JSON string for the template, or "" when settle mode is off.

    Settle mode is opt-in, so anything short of an enabled, schema-valid object yields "" and the graph renders
    exactly as before; a malformed config is logged, not raised, because the view is a display enhancement.
    """
    raw = (config or {}).get("zoom_settle") if isinstance(config, dict) else None
    if not isinstance(raw, dict) or raw.get("enabled") is not True:
        return ""
    try:
        jsonschema_validate(raw, ZOOM_SETTLE_SCHEMA)
    except jsonschema.ValidationError as exc:
        logger.warning("[c41e] Graph panel zoom_settle config ignored: %s", exc.message)
        return ""
    return json.dumps(raw, separators=(",", ":"))


#: Placeholders in a nav `url_template`: a dotted path into the node envelope.
_NAV_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z0-9_.]+)\}")


def _fill_url_template(template: str, node: dict[str, Any]) -> str | None:
    """Substitute a nav template's placeholders from one node; None when it cannot be filled.

    Each `{dotted.path}` reads the node envelope (`{entity_id}`, `{data.full_name}`) and is
    URI-encoded per path segment, so `owner/name` and `.github/workflows/ci.yml` keep their
    slashes. A placeholder that resolves to nothing voids the WHOLE link rather than building a
    half-formed URL — a page reached without its input has nothing to answer with. Same
    placeholder semantics as the table panel's `link` formatter (`href_template`).
    """
    out: list[str] = []
    pos = 0
    for match in _NAV_PLACEHOLDER_RE.finditer(template):
        cur: Any = node
        for part in match.group(1).split("."):
            if not isinstance(cur, dict):
                cur = None
                break
            cur = cur.get(part)
        if cur is None or cur == "":
            return None
        out.append(template[pos : match.start()])
        out.append(quote(str(cur), safe="/"))
        pos = match.end()
    out.append(template[pos:])
    return "".join(out)


def _safe_nav_url(url: str) -> str | None:
    """A nav target is a same-origin path or an absolute http(s) URL; anything else is refused.

    Two shapes are turned away: a "//host" protocol-relative URL, which reads as a path but
    navigates off-site, and any other scheme (javascript:, data:) that would execute rather than
    navigate. Both can arrive from COLLECTED data — a `url_field` reads a per-model field, and a
    template placeholder is filled from one — so neither is the panel author's to vouch for.
    """
    if url.startswith("/") and not url.startswith("//"):
        return url
    if url.lower().startswith(("http://", "https://")):
        return url
    return None


def _apply_nav_rules(
    nodes: list[dict[str, Any]],
    rules: Any,
    panel_id: Any,
) -> None:
    """Stamp `display.tap_viz.nav_url` onto nodes per the panel's nav_rules.

    Mutates `nodes` in place. Navigation is a display enhancement, so invalid
    rules degrade gracefully (logged, no navigation) rather than blanking the
    graph. First matching rule wins per node.
    """
    if not rules:
        return
    try:
        jsonschema_validate(rules, _NAV_RULES_SCHEMA)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[c3a7] graph panel %s: invalid nav_rules, skipping node navigation: %s",
            panel_id,
            exc,
        )
        return

    for node in nodes:
        entity_type = node.get("entity_type")
        data = node.get("data") or {}
        for rule in rules:
            if rule["entity_type"] != entity_type:
                continue
            where = rule.get("where") or {}
            if any(str(data.get(k)) != str(v) for k, v in where.items()):
                continue
            if "url_template" in rule:
                filled = _fill_url_template(rule["url_template"], node)
                if filled is None:
                    break  # a placeholder had no value — leave it un-navigable
                url_or_none = _safe_nav_url(filled)
            else:
                field_val = data.get(rule["url_field"])
                if not field_val:
                    break  # no URL on this instance — leave it un-navigable
                url_or_none = _safe_nav_url(str(field_val))
            if url_or_none is None:
                logger.warning(
                    "[8b41] graph panel %s: nav rule for %s yielded a refused target, node left un-navigable",
                    panel_id,
                    entity_type,
                )
                break
            url = url_or_none
            display = node.setdefault("display", {})
            tap_viz = display.setdefault("tap_viz", {})
            tap_viz["nav_url"] = url
            if rule.get("external"):
                tap_viz["nav_external"] = True
            break


class GraphPanelType:
    """Built-in graph panel type descriptor.

    Implements get_view_context(panel, request) -> dict used by panel_view
    to resolve layout, execute the linked search, and return graph data
    for Cytoscape rendering.
    """

    slug = "graph"
    label = "Graph Panel"
    view = "tap_viz/panels/graph_panel.html"
    js: list[str] = [
        "tap_viz/js/lib/cytoscape.min.js",
        "tap_viz/js/panel-graph.js",
    ]
    css: list[str] = ["tap_viz/css/panel-graph.css"]
    config_defaults: dict[str, Any] = {}

    @classmethod
    def get_view_context(cls, panel: Panel, request: HttpRequest) -> dict[str, Any]:
        """Resolve projection (preferred) or legacy layout, execute seed search, and
        pre-bake results for Cytoscape rendering.

        Resolution order:
          1. USES_PROJECTION edge -> Projection (new, projection-hosted panels)
          2. USES_LAYOUT edge -> Layout (legacy fallback)

        For projection-hosted panels: serializes the projection definition into
        the context so the client runtime can orchestrate elevations + layouts
        after bootstrap. The seed search (if any) is pre-baked for fast first
        paint, mirroring the legacy rendering path.
        """
        projection = _get_panel_projection(panel)
        if projection is not None:
            return cls._projection_context(panel, projection, request)

        layout = _get_panel_layout(panel)
        if layout is None:
            return _error_ctx("No projection or layout linked to this panel.")

        searches = _get_layout_searches(layout)
        if not searches:
            return _error_ctx("No search linked to this layout (USES_SEARCH edge missing).")

        nodes: dict[str, dict[str, Any]] = {}
        edges: dict[str, dict[str, Any]] = {}

        try:
            from tap_grid.search import execute_search, inputs_from_query

            # Each search receives only its declared inputs, coerced by its schema.
            for search in searches:
                inputs = inputs_from_query(search, request.GET)
                result = execute_search(search, inputs=inputs or None, layer="extended")
                envelope = result.get("results", result)
                # Envelopes follow spec-grift-envelope: spine fields flat at top;
                # edge endpoint refs live in `data` for the lite-fallback key.
                for node in envelope.get("nodes", []):
                    nodes.setdefault(node["entity_id"], node)
                for edge in envelope.get("edges", []):
                    if "entity_id" in edge:
                        key = edge["entity_id"]
                    else:
                        ed = edge.get("data") or edge
                        key = f"{ed['from_entity_id']}-{ed['to_entity_id']}-{ed['edge_type']}"
                    edges.setdefault(key, edge)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[b9e0] Graph panel search execution failed for panel %s", panel.entity_id)
            return _error_ctx(f"Search execution failed: {exc}")

        presentation = layout.definition.get("presentation", {})
        placement = presentation.get("placement", "cytoscape:cose")
        nesting_enabled = presentation.get("nesting", {}).get("enabled", False)

        node_list = list(nodes.values())
        _apply_nav_rules(node_list, (panel.config or {}).get("nav_rules"), panel.entity_id)

        return {
            "graph_nodes": node_list,
            "graph_edges": list(edges.values()),
            "graph_projection": None,
            "graph_inputs": {},
            **graph_script_ids(panel.entity_id),
            "graph_placement": placement,
            "graph_nesting_enabled": nesting_enabled,
            "graph_height": _sanitize_panel_height((panel.config or {}).get("height")),
            "graph_zoom_settle": _zoom_settle_attr(panel.config),
            "graph_background_class": _background_class(panel.config),
            "graph_error": None,
        }

    @classmethod
    def _projection_context(
        cls,
        panel: Panel,
        projection: Any,
        request: HttpRequest,
    ) -> dict[str, Any]:
        """Build a context dict for a projection-hosted graph panel.

        Pre-bakes the optional seed search (via USES_SEARCH on the Panel itself)
        for fast first paint; otherwise starts with an empty node/edge set. The
        client-side projection runtime takes over after handoff.
        """
        nodes: dict[str, dict[str, Any]] = {}
        edges: dict[str, dict[str, Any]] = {}

        seed_searches = _get_panel_seed_searches(panel)
        try:
            from tap_grid.search import execute_search, inputs_from_query

            raw_inputs = {k: v for k, v in request.GET.items() if k not in ("limit", "offset", "page_size")}
            for search in seed_searches:
                inputs = inputs_from_query(search, request.GET)
                result = execute_search(search, inputs=inputs or None, layer="extended")
                envelope = result.get("results", result)
                # Envelopes follow spec-grift-envelope: spine fields flat at top.
                for node in envelope.get("nodes", []):
                    nodes.setdefault(node["entity_id"], node)
                for edge in envelope.get("edges", []):
                    if "entity_id" in edge:
                        key = edge["entity_id"]
                    else:
                        ed = edge.get("data") or edge
                        key = f"{ed['from_entity_id']}-{ed['to_entity_id']}-{ed['edge_type']}"
                    edges.setdefault(key, edge)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[b601] Graph panel seed search failed for panel %s", panel.entity_id)
            return _error_ctx(f"Seed search execution failed: {exc}")

        from tap_viz.panels.graph_panel.projection_resolver import resolve_projection_definition

        resolved_definition = resolve_projection_definition(projection.definition or {})

        node_list = list(nodes.values())
        _apply_nav_rules(node_list, (panel.config or {}).get("nav_rules"), panel.entity_id)

        return {
            "graph_nodes": node_list,
            "graph_edges": list(edges.values()),
            "graph_projection": resolved_definition,
            "graph_inputs": raw_inputs,
            **graph_script_ids(panel.entity_id),
            "graph_placement": "projection",
            "graph_nesting_enabled": False,
            "graph_height": _sanitize_panel_height((panel.config or {}).get("height")),
            "graph_zoom_settle": _zoom_settle_attr(panel.config),
            "graph_background_class": _background_class(panel.config),
            "graph_error": None,
        }


def _get_panel_projection(panel: Panel) -> Any | None:
    """Return the Projection linked to a Panel via USES_PROJECTION edge, or None."""
    from tap_grid.models import Edge
    from tap_viz.models import Projection

    edge = (
        Edge.objects.filter(
            from_entity=panel.entity,
            edge_type="USES_PROJECTION",
        )
        .select_related("to_entity")
        .order_by("entity__created_at")
        .first()
    )
    if edge is None:
        return None

    try:
        return Projection.objects.select_related("entity").get(entity=edge.to_entity)
    except Projection.DoesNotExist:
        logger.warning(
            "[eb52] USES_PROJECTION edge %s points to missing Projection entity %s",
            edge.pk,
            edge.to_entity_id,
        )
        return None


def _get_panel_seed_searches(panel: Panel) -> list[Any]:
    """Return any seed Searches linked directly to a Panel via USES_SEARCH edges."""
    from tap_grid.models import Edge, Search

    edges = (
        Edge.objects.filter(
            from_entity=panel.entity,
            edge_type="USES_SEARCH",
        )
        .select_related("to_entity")
        .order_by("entity__created_at")
    )

    results: list[Any] = []
    for edge in edges:
        try:
            results.append(Search.objects.select_related("entity").get(entity=edge.to_entity))
        except Search.DoesNotExist:
            logger.warning(
                "[1cbb] USES_SEARCH edge %s points to missing Search entity %s",
                edge.pk,
                edge.to_entity_id,
            )
    return results


def _get_panel_layout(panel: Panel) -> Any | None:
    """Return the Layout linked to a Panel via the earliest-created USES_LAYOUT edge, or None."""
    from tap_grid.models import Edge
    from tap_viz.models import Layout

    edge = (
        Edge.objects.filter(
            from_entity=panel.entity,
            edge_type="USES_LAYOUT",
        )
        .select_related("to_entity")
        .order_by("entity__created_at")
        .first()
    )
    if edge is None:
        return None

    try:
        return Layout.objects.select_related("entity").get(entity=edge.to_entity)
    except Layout.DoesNotExist:
        logger.warning(
            "[6f4e] USES_LAYOUT edge %s points to missing Layout entity %s",
            edge.pk,
            edge.to_entity_id,
        )
        return None


def _get_layout_searches(layout: Any) -> list[Any]:
    """Return all Searches linked to a Layout via USES_SEARCH edges, ordered by creation."""
    from tap_grid.models import Edge, Search

    edges = (
        Edge.objects.filter(
            from_entity=layout.entity,
            edge_type="USES_SEARCH",
        )
        .select_related("to_entity")
        .order_by("entity__created_at")
    )

    results = []
    for edge in edges:
        try:
            results.append(Search.objects.select_related("entity").get(entity=edge.to_entity))
        except Search.DoesNotExist:
            logger.warning(
                "[3255] USES_SEARCH edge %s points to missing Search entity %s",
                edge.pk,
                edge.to_entity_id,
            )
    return results


def _error_ctx(message: str) -> dict[str, Any]:
    return {
        "graph_nodes": [],
        "graph_edges": [],
        "graph_projection": None,
        "graph_inputs": {},
        "graph_placement": "cytoscape:cose",
        "graph_height": _DEFAULT_PANEL_HEIGHT,
        "graph_zoom_settle": "",
        "graph_background_class": _BACKGROUND_CLASSES["grid"],
        "graph_error": message,
    }
