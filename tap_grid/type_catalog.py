"""Type catalog reads for discovery: what the grid can hold, never what it holds (req-tap-ai-schema).

Two ``grid.discover``-gated service functions over the type registries and each model's declared
field schema. They read declarations only — no graph rows — which is why ``grid.discover`` (less
sensitive than ``grid.read``) is the capability that gates them.

Sources, in order of authority:

- **node types**: the model registry (``tap_grid.registry``), the types this process loaded;
- **edge types**: the edge-constraint registry, plus the ``EntityType`` catalog's edge rows for an
  edge that registers no constraints (a wildcard edge, whose endpoints are unconstrained);
- **names, descriptions and owners**: the ``EntityType`` catalog where it has the row, else the
  model and the Django app that registered it.

The agent schema tool (``grid.schema.describe`` in ``tap_ai``) calls these; the older
``describe_node_type`` / ``describe_edge_type`` service functions answer the write verbs' question
(which payload a create or patch accepts) and stay as they are.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from tap_auth.capabilities import DISCOVER_CAPABILITY
from tap_auth.enforcement import requires_capability
from tap_grid.exceptions import ServiceNotFoundError

if TYPE_CHECKING:
    from tap_grid.caller_context import CallerContext

# An edge type that registers no endpoint constraints accepts any source and any target.
UNCONSTRAINED = "unconstrained"


def _catalog_rows() -> dict[str, dict[str, str]]:
    """The ``EntityType`` catalog, by slug: kind, name, description, owning app module."""
    from tap_grid.models import EntityType

    return {
        str(row["slug"]): {key: str(value) for key, value in row.items()}
        for row in EntityType.objects.order_by("slug").values("slug", "kind", "name", "description", "plugin_name")
    }


def _plugin_slug(app_module: str) -> str:
    """The plugin slug for the app module that registered a type; empty for a core app."""
    if not app_module:
        return ""
    from django.apps import apps

    from tap_plugins.base import TapPluginConfig

    for config in apps.get_app_configs():
        if config.name == app_module or config.label == app_module:
            return config.label if isinstance(config, TapPluginConfig) else ""
    return ""


def _model_app_module(model_cls: type) -> str:
    from django.apps import apps

    label = model_cls._meta.app_label  # type: ignore[attr-defined]
    return str(apps.get_app_config(label).name)


def _edge_slugs(catalog: dict[str, dict[str, str]]) -> set[str]:
    from tap_grid.constraints import list_registered_edge_types

    return set(list_registered_edge_types()) | {slug for slug, row in catalog.items() if row["kind"] == "edge"}


def _summary(slug: str, kind: str, catalog: dict[str, dict[str, str]], model_cls: type | None = None) -> dict[str, str]:
    row = catalog.get(slug)
    if row is not None:
        app_module = row["plugin_name"]
        name, description = row["name"], row["description"]
    else:
        app_module = _model_app_module(model_cls) if model_cls is not None else ""
        name, description = slug, ""
    if not description and model_cls is not None:
        description = " ".join((model_cls.__doc__ or "").split())
    return {
        "slug": slug,
        "kind": kind,
        "name": name or slug,
        "description": description,
        "plugin": _plugin_slug(app_module),
    }


@requires_capability(DISCOVER_CAPABILITY, operation="list_type_catalog")
def list_type_catalog(*, caller_context: CallerContext | None = None) -> list[dict[str, str]]:
    """Every registered node and edge type, with its kind, description and owning plugin.

    Returns:
        One dict per type, sorted by slug: ``slug``, ``kind`` (``node`` or ``edge``), ``name``,
        ``description`` and ``plugin`` (the plugin's slug; empty for a core type).
    """
    from tap_grid.models import Edge
    from tap_grid.registry import get_model_class, list_entity_types

    catalog = _catalog_rows()
    edges = _edge_slugs(catalog)
    out = [_summary(slug, "edge", catalog) for slug in edges]
    for slug in list_entity_types():
        model_cls = get_model_class(slug)
        # The edge spine registers as an entity type of its own; it is not a node type.
        if slug not in edges and not issubclass(model_cls, Edge):
            out.append(_summary(slug, "node", catalog, model_cls))
    return sorted(out, key=lambda t: t["slug"])


def _field_description(model_cls: type, name: str, declared: dict[str, Any]) -> str:
    """A field's description: the declared schema's, else the Django field's help text, else empty."""
    text = declared.get("description")
    if isinstance(text, str) and text.strip():
        return text
    try:
        help_text = model_cls._meta.get_field(name).help_text  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 — a declared field with no model field (a computed one) has no help text
        return ""
    return str(help_text or "")


def _natural_key(model_cls: type) -> dict[str, Any]:
    """The type's identity declaration: its key fields, or keyless with the stated reason."""
    from tap_grid.natural_key import Keyless

    key = getattr(model_cls, "NATURAL_KEY", None)
    if isinstance(key, Keyless):
        return {"keyless": True, "fields": [], "reason": str(getattr(model_cls, "NATURAL_KEY_REASON", ""))}
    return {"keyless": False, "fields": list(key or ()), "reason": ""}


@requires_capability(DISCOVER_CAPABILITY, operation="describe_type")
def describe_type(type_slug: str, *, caller_context: CallerContext | None = None) -> dict[str, Any]:
    """One registered type's declaration: fields, identity, edges and default dimensions.

    For a node type: each declared field (name, JSON type, description, whether a create requires
    it), its natural key, the edge types it may send and receive, and its default dimensions. For an
    edge type: its allowed source and target types (``unconstrained`` when it registers none) and
    its property schema.

    Raises:
        ServiceNotFoundError: ``type_slug`` is neither a registered node type nor an edge type.
    """
    from tap_grid.constraints import WILDCARD, get_constraints, get_edge_property_schema, get_edge_type_constraints
    from tap_grid.registry import get_model_class

    catalog = _catalog_rows()

    def _endpoints(val: Any) -> list[str] | str:
        if val is WILDCARD or val is None:
            return UNCONSTRAINED
        return sorted(val)

    if type_slug in _edge_slugs(catalog):
        constraints = get_edge_type_constraints(type_slug)
        return {
            **_summary(type_slug, "edge", catalog),
            "allowed_sources": _endpoints(constraints.sources) if constraints else UNCONSTRAINED,
            "allowed_targets": _endpoints(constraints.targets) if constraints else UNCONSTRAINED,
            "property_schema": get_edge_property_schema(type_slug),
        }

    try:
        model_cls = get_model_class(type_slug)
    except KeyError as exc:
        raise ServiceNotFoundError(f"Unknown entity or edge type: '{type_slug}'.") from exc

    declared: dict[str, dict[str, Any]] = dict(getattr(model_cls, "FIELD_CRUD_SCHEMA", {}) or {})
    required = set(getattr(model_cls, "CREATE_REQUIRED", []) or [])
    fields = [
        {
            "name": name,
            "type": schema.get("type", ""),
            "description": _field_description(model_cls, name, schema),
            "required": name in required,
        }
        for name, schema in sorted(declared.items())
    ]
    node_constraints = get_constraints(type_slug)
    return {
        **_summary(type_slug, "node", catalog, model_cls),
        "fields": fields,
        "natural_key": _natural_key(model_cls),
        "outbound_edge_types": (
            sorted(node_constraints.outbound) if node_constraints and node_constraints.outbound else []
        ),
        "inbound_edge_types": sorted(node_constraints.inbound) if node_constraints and node_constraints.inbound else [],
        "default_dimensions": dict(getattr(model_cls, "DEFAULT_DIMENSIONS", {}) or {}),
    }
