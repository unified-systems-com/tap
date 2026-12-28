"""
Edge constraint registry and validation.

TAP supports two complementary constraint systems:

1. NODE CONSTRAINTS (on domain models):
   Defined as OUTBOUND_EDGES/INBOUND_EDGES class attributes on BaseModel subclasses.
   These specify what edges a node type can create/receive.

2. EDGE CONSTRAINTS (on edge types):
   Defined as sources/targets in edge_types entries in TapPluginConfig.
   These specify what nodes an edge type can connect.

Validation uses Permission Union: an edge is allowed if EITHER node OR edge
constraints permit it, unless explicitly blocked.

Node constraint format:
    OUTBOUND_EDGES = [
        {"nodes": [{"type": "precept"}], "edges": [{"type": "APPLIES_TO"}]},
    ]

Edge constraint format (in TapPluginConfig.edge_types):
    edge_types = [
        {"slug": "MENTORS", "sources": [{"type": "character"}], "targets": [{"type": "character"}]},
    ]

Wildcard (any type allowed): omit the "nodes", "sources", or "targets" key.
"""

import logging
from dataclasses import dataclass
from typing import Any

import jsonschema

from tap.jsonfiles import jsonschema_validate
from tap_grid.exceptions import EdgePropertyValidationError, InvalidEdgeError
from tap_grid.registry import Registry

logger = logging.getLogger(__name__)

# System-owned edge property keys (req-grid-edge-schema-required-5,
# tap_grid/specs/spec-grid-edge.md): written and validated by core machinery,
# exempt from per-type schemas, and forbidden FOR per-type schemas to redeclare
# (one shape, one owner). Today exactly `hotlink` (spec-grid-hotlink.md,
# req-grid-hotlink-edge-data); the payload shape check lives with the machinery
# in tap_grid.hotlink.
SYSTEM_EDGE_PROPERTY_KEYS: frozenset[str] = frozenset({"hotlink"})

# Fail-closed switch for req-grid-edge-schema-required-1: non-empty properties
# (net of system-owned keys) on an edge type with no registered schema. False =
# warn mode (the 0.1.x line, per the published contract "0.1.x warns, 0.2.0
# enforces"); the 0.2.0 release flips this to True in the same change that
# updates the spec's ACID statuses. Tests may monkeypatch to exercise both paths.
ENFORCE_EDGE_SCHEMA_REQUIRED: bool = False

# Sentinel for wildcard (connects to any node type)
WILDCARD = object()

# Type aliases
ConstraintEntry = dict[str, Any]  # {"nodes": [...], "edges": [...]}
ConstraintList = list[ConstraintEntry]
# Parsed: edge_type -> {node_types} or WILDCARD sentinel
ParsedConstraints = dict[str, set[str] | object]


@dataclass
class NodeConstraints:
    """Parsed constraints for a node type (from OUTBOUND_EDGES/INBOUND_EDGES)."""

    # None = no restrictions, {} = block all
    # {"EDGE_TYPE": {nodes}} = allow listed, {"EDGE_TYPE": WILDCARD} = any node
    outbound: ParsedConstraints | None = None
    inbound: ParsedConstraints | None = None


@dataclass
class EdgeTypeConstraints:
    """Constraints for an edge type (from edge_types in TapPluginConfig).

    Specifies which source and target node types this edge can connect.
    """

    # None = no constraint defined (unconstrained)
    # WILDCARD = explicitly any type allowed
    # set() = no types allowed (edge cannot be used)
    # {types} = only listed types allowed
    sources: set[str] | object | None = None
    targets: set[str] | object | None = None


# Backwards compatibility alias
EdgeConstraints = NodeConstraints


def _merge_edge_type_constraints(
    existing: EdgeTypeConstraints,
    new: EdgeTypeConstraints,
) -> EdgeTypeConstraints:
    """Merge two EdgeTypeConstraints. Used by _edge_type_registry as merge_fn.

    Called when multiple plugins register constraints for the same edge type slug.
    Wildcard takes precedence over any set; sets are unioned.
    """
    return EdgeTypeConstraints(
        sources=_merge_constraint_sets(existing.sources, new.sources),
        targets=_merge_constraint_sets(existing.targets, new.targets),
    )


# Node constraint registry: entity_type -> NodeConstraints
_node_registry: Registry[NodeConstraints] = Registry(
    "node_constraints",
    title="Node Constraints",
    description="Per-entity-type constraints for valid node edge configurations.",
)

# Edge type constraint registry: edge_type -> EdgeTypeConstraints
# merge_fn allows multiple plugins to cooperatively extend the same edge type.
_edge_type_registry: Registry[EdgeTypeConstraints] = Registry(
    "edge_constraints",
    merge_fn=_merge_edge_type_constraints,
    title="Edge Type Constraints",
    description="Allowed source/target combinations per edge type, merged across plugins.",
)

# Edge property schema registry: edge_type -> JSON Schema dict
_edge_property_schema_registry: Registry[dict[str, Any]] = Registry(
    "edge_property_schemas",
    title="Edge Property Schemas",
    description="JSON schemas for validating edge properties per edge type.",
)

# Edge default dimensions registry: edge_type -> dimensions dict
_edge_default_dimensions_registry: Registry[dict[str, str]] = Registry(
    "edge_default_dimensions",
    title="Edge Default Dimensions",
    description="Default visual dimension values per edge type.",
)

# Internal-only edge types: edge_type -> True (req-grid-edge-internal). The edge counterpart of a
# node model's INTERNAL_ONLY: the generic write path refuses the type, and subsystem code writes
# it through the trusted-internal path.
_edge_internal_only_registry: Registry[bool] = Registry(
    "edge_internal_only",
    title="Internal-Only Edge Types",
    description="Edge types the generic service layer and GRIFT refuse to write; written only by subsystem code.",
)

# Backward compatibility aliases (legacy names still importable)
_NODE_REGISTRY = _node_registry
_EDGE_TYPE_REGISTRY = _edge_type_registry
_EDGE_PROPERTY_SCHEMA_REGISTRY = _edge_property_schema_registry
_EDGE_DEFAULT_DIMENSIONS_REGISTRY = _edge_default_dimensions_registry
_REGISTRY = _node_registry


def _parse_constraint_list(constraint_list: ConstraintList) -> ParsedConstraints:
    """Parse [{nodes: [...], edges: [...]}] into {edge_type: {node_types} | WILDCARD}.

    Input:  [{"nodes": [{"type": "precept"}], "edges": [{"type": "APPLIES_TO"}]}]
    Output: {"APPLIES_TO": {"precept"}}

    If "nodes" key is absent, the edge type maps to WILDCARD (any node allowed).
    """
    result: ParsedConstraints = {}
    for entry in constraint_list:
        # Extract edge types from objects
        edge_types = [e["type"] for e in entry["edges"]]

        # Check for wildcard (nodes key absent)
        if "nodes" not in entry:
            for edge_type in edge_types:
                result[edge_type] = WILDCARD
        else:
            # Extract node types from objects
            nodes = {n["type"] for n in entry["nodes"]}
            for edge_type in edge_types:
                if edge_type in result:
                    if result[edge_type] is WILDCARD:
                        pass  # Wildcard already set, keep it
                    else:
                        result[edge_type] |= nodes  # type: ignore[operator]
                else:
                    result[edge_type] = nodes.copy()
    return result


def register_constraints(
    entity_type: str,
    outbound: ConstraintList | None,
    inbound: ConstraintList | None,
) -> None:
    """Register node constraints for an entity type.

    Called automatically by BaseModel.__init_subclass__ when a domain model
    defines OUTBOUND_EDGES or INBOUND_EDGES.
    """
    _node_registry.register(
        entity_type,
        NodeConstraints(
            outbound=_parse_constraint_list(outbound) if outbound is not None else None,
            inbound=_parse_constraint_list(inbound) if inbound is not None else None,
        ),
    )


def register_edge_type_constraints(
    edge_type: str,
    sources: list[dict[str, str]] | None,
    targets: list[dict[str, str]] | None,
) -> None:
    """Register constraints for an edge type.

    Called by TapPluginConfig._register_types() when a plugin defines
    sources/targets in its edge_types.

    Multiple plugins may register constraints for the same edge type — the
    registry's merge_fn unions the sources/targets sets automatically.

    Args:
        edge_type: The edge type slug (e.g., "MENTORS")
        sources: List of source node type dicts, or None for wildcard
        targets: List of target node type dicts, or None for wildcard
    """
    # Parse sources
    if sources is None:
        parsed_sources: set[str] | object | None = WILDCARD
    elif not sources:
        parsed_sources = set()  # Empty list = block
    else:
        parsed_sources = {s["type"] for s in sources}

    # Parse targets
    if targets is None:
        parsed_targets: set[str] | object | None = WILDCARD
    elif not targets:
        parsed_targets = set()
    else:
        parsed_targets = {t["type"] for t in targets}

    # Registry handles merging via merge_fn when edge_type is already registered.
    _edge_type_registry.register(
        edge_type,
        EdgeTypeConstraints(sources=parsed_sources, targets=parsed_targets),
    )


def _merge_constraint_sets(
    existing: set[str] | object | None,
    new: set[str] | object | None,
) -> set[str] | object | None:
    """Merge two constraint sets. Wildcard takes precedence."""
    if existing is WILDCARD or new is WILDCARD:
        return WILDCARD
    if existing is None:
        return new
    if new is None:
        return existing
    # Both are sets, union them
    assert isinstance(existing, set) and isinstance(new, set)
    return existing | new


def list_registered_edge_types() -> list[str]:
    """Return a sorted list of all registered edge type slugs."""
    return _edge_type_registry.keys()


def get_constraints(entity_type: str) -> NodeConstraints | None:
    """Get node constraints for an entity type, if registered."""
    return _node_registry.get_optional(entity_type)


def get_edge_type_constraints(edge_type: str) -> EdgeTypeConstraints | None:
    """Get constraints for an edge type, if registered."""
    return _edge_type_registry.get_optional(edge_type)


def register_edge_property_schema(edge_type: str, schema: dict[str, Any]) -> None:
    """Register a JSON Schema for an edge type's properties.

    Called by TapPluginConfig._register_edge_constraints() when a plugin defines
    property_schema on an edge_types entry.

    Raises ImproperlyConfigured if a schema is already registered for this edge_type.
    No merge behavior: property schemas must be unique per edge type to prevent
    silent drift between plugins that share an edge type slug.

    Args:
        edge_type: The edge type slug (e.g., "USES_PANEL").
        schema: A JSON Schema dict used to validate Edge.properties.
    """
    declared = set(schema.get("properties", {})) | set(schema.get("required", []))
    redeclared = declared & SYSTEM_EDGE_PROPERTY_KEYS
    if redeclared:
        from django.core.exceptions import ImproperlyConfigured

        raise ImproperlyConfigured(
            f"Edge type '{edge_type}' property_schema redeclares system-owned key(s) "
            f"{sorted(redeclared)} — those payloads are validated by their owning machinery, "
            f"once, centrally (req-grid-edge-schema-required-5). Declare only type-authored keys."
        )
    _edge_property_schema_registry.register(edge_type, schema)


def get_edge_property_schema(edge_type: str) -> dict[str, Any] | None:
    """Return the registered JSON Schema for an edge type, or None if not defined."""
    return _edge_property_schema_registry.get_optional(edge_type)


def register_edge_default_dimensions(edge_type: str, dimensions: dict[str, str]) -> None:
    """Register default dimensions for an edge type.

    Called by TapPluginConfig._register_edge_constraints() when a plugin declares
    default_dimensions on an edge_types entry.

    Raises ImproperlyConfigured if dimensions are already registered for this edge_type.
    No merge behavior: default dimension declarations must be unique per edge type.

    Args:
        edge_type: The edge type slug (e.g., "USES_PANEL").
        dimensions: A dict of dimension key/value pairs to apply to the edge's backing Entity.
    """
    _edge_default_dimensions_registry.register(edge_type, dict(dimensions))


def register_edge_internal_only(edge_type: str) -> None:
    """Mark an edge type internal-only (req-grid-edge-internal).

    Called for an edge definition that declares ``internal_only: true``. The generic write path
    (``create_edge``, ``replace_edge``, ``patch_edge``, ``delete_edge_by_entity``, ``write_batch``,
    and so GRIFT import) then refuses the type; subsystem code writes it through
    ``_create_edge_internal`` / ``_replace_edge_internal``.

    Raises ImproperlyConfigured if the type is already registered.
    """
    _edge_internal_only_registry.register(edge_type, True)


def is_internal_edge_type(edge_type: str) -> bool:
    """True when ``edge_type`` is internal-only (req-grid-edge-internal).

    TAP-IMPLEMENTS: req-grid-edge-internal@3947d5d8c25a/9fb8f5fc16f4 (derivation) — the one place
        the declaration is read: every gate and the exporter ask here, never a list of their own.
    """
    return _edge_internal_only_registry.get_optional(edge_type) is True


# At-most-one-live-per-source declarations (req-grid-edge-one-live-per-source-1). True and False are
# explicit declarations; a type with no key is `undeclared`, an explicit state that is never read as
# false. The rollout's step 1 accepts both; step 3 (a required key) is breaking and not built here.
_ONE_LIVE_PER_SOURCE: dict[str, bool] = {}
_ONE_LIVE_UNDECLARED: set[str] = set()


def register_edge_one_live_per_source(edge_type: str, value: bool) -> None:
    """Record an edge type's explicit ``at_most_one_live_per_source`` declaration.

    Re-registering the same value is a no-op; a different value raises ImproperlyConfigured.
    """
    from django.core.exceptions import ImproperlyConfigured

    existing = _ONE_LIVE_PER_SOURCE.get(edge_type)
    if existing is not None and existing != bool(value):
        raise ImproperlyConfigured(f"edge type {edge_type!r} declares at_most_one_live_per_source twice")
    _ONE_LIVE_UNDECLARED.discard(edge_type)
    _ONE_LIVE_PER_SOURCE[edge_type] = bool(value)


def register_edge_one_live_undeclared(edge_type: str) -> None:
    """Record that an edge definition omitted the key (req-grid-edge-one-live-per-source-1, step 1)."""
    if edge_type not in _ONE_LIVE_PER_SOURCE:
        _ONE_LIVE_UNDECLARED.add(edge_type)


def is_one_live_per_source(edge_type: str) -> bool:
    """True only when the type explicitly declares true. Undeclared and false are both False here."""
    return _ONE_LIVE_PER_SOURCE.get(edge_type) is True


def undeclared_one_live_types() -> list[str]:
    """Edge types registered without the key, sorted, for the boot log."""
    return sorted(_ONE_LIVE_UNDECLARED)


def true_one_live_types() -> list[str]:
    """Edge types that declare true, sorted."""
    return sorted(t for t, v in _ONE_LIVE_PER_SOURCE.items() if v is True)


def get_edge_default_dimensions(edge_type: str) -> dict[str, str]:
    """Return the registered default dimensions for an edge type, or {} if not defined."""
    result = _edge_default_dimensions_registry.get_optional(edge_type)
    return dict(result) if result is not None else {}


def validate_edge_properties(edge_type: str, properties: Any) -> None:
    """Validate edge properties: system-owned lane first, then the type schema.

    TAP-IMPLEMENTS: req-grid-edge-schema-required@6866b00bcc19/e9990d4ce135 (enforcement) — the one
        enforcement point for "properties are optional, carrying them is not": every edge
        write reaches it through ``Edge.save()``, so the service layer and any model-level
        write hit the same check rather than re-deriving the rule.

    Two lanes (req-grid-edge-schema-required, spec-grid-edge.md):

    1. System-owned keys (today: ``hotlink``) validate against their owning
       machinery's payload schema — once, centrally — and are then subtracted.
    2. The remainder validates against the type's registered schema. A type
       with no schema may carry NO remainder: properties are optional, but
       carrying them requires a schema (req-grid-edge-schema-required-1).
       Warn mode through 0.2.x; ``ENFORCE_EDGE_SCHEMA_REQUIRED`` flips
       fail-closed at 0.3.0 (retargeted from 0.2.0, Issue# 660 - tap).

    Schema strictness (e.g., additionalProperties) is fully controlled by the
    schema author; the schema never sees system-owned keys.

    Raises EdgePropertyValidationError on any validation failure.

    Args:
        edge_type: The edge type slug.
        properties: The Edge.properties value to validate.
    """
    if isinstance(properties, dict) and "hotlink" in properties:
        from tap_grid.hotlink import validate_edge_hotlink_payload

        validate_edge_hotlink_payload(edge_type, properties["hotlink"])
    net = (
        {k: v for k, v in properties.items() if k not in SYSTEM_EDGE_PROPERTY_KEYS}
        if isinstance(properties, dict)
        else properties
    )
    schema = _edge_property_schema_registry.get_optional(edge_type)
    if schema is None:
        if net:
            message = (
                f"Edge type '{edge_type}' carries properties {sorted(net) if isinstance(net, dict) else type(net).__name__} "
                f"with no registered property_schema — properties are optional, carrying them is not "
                f"(req-grid-edge-schema-required-1). Register a property_schema on the edge_types declaration."
            )
            if ENFORCE_EDGE_SCHEMA_REQUIRED:
                raise EdgePropertyValidationError(message)
            logger.warning("[d393] %s (warn mode; fail-closed in 0.2.0)", message)
        return
    # A system-only payload leaves net == {} here, which still validates against
    # the type schema: a schema requiring type-authored keys rejects it, correctly.
    try:
        jsonschema_validate(net, schema)
    except jsonschema.ValidationError as exc:
        raise EdgePropertyValidationError(
            f"Edge properties for '{edge_type}' failed schema validation: {exc.message}"
        ) from exc


def _is_explicitly_blocked_outbound(node_type: str) -> bool:
    """Check if node has OUTBOUND_EDGES = [] (explicit block all)."""
    constraints = _node_registry.get_optional(node_type)
    if constraints is None:
        return False
    return constraints.outbound is not None and constraints.outbound == {}


def _is_explicitly_blocked_inbound(node_type: str) -> bool:
    """Check if node has INBOUND_EDGES = [] (explicit block all)."""
    constraints = _node_registry.get_optional(node_type)
    if constraints is None:
        return False
    return constraints.inbound is not None and constraints.inbound == {}


def _node_allows_outbound(from_type: str, to_type: str, edge_type: str) -> bool:
    """Check if node's OUTBOUND_EDGES allows this edge.

    Returns True if:
    - Node has no constraints (unconstrained)
    - Node's constraints allow this edge_type to this to_type
    - Node's constraints have wildcard for this edge_type
    """
    constraints = _node_registry.get_optional(from_type)
    if constraints is None:
        return True  # Unconstrained node allows everything

    if constraints.outbound is None:
        return True  # No outbound constraints = allow all

    if not constraints.outbound:
        return False  # Empty dict = block all

    if edge_type not in constraints.outbound:
        return False  # Edge type not in allowed list

    allowed_targets = constraints.outbound[edge_type]
    if allowed_targets is WILDCARD:
        return True

    assert isinstance(allowed_targets, set)
    return to_type in allowed_targets


def _node_allows_inbound(to_type: str, from_type: str, edge_type: str) -> bool:
    """Check if node's INBOUND_EDGES allows this edge."""
    constraints = _node_registry.get_optional(to_type)
    if constraints is None:
        return True  # Unconstrained node allows everything

    if constraints.inbound is None:
        return True

    if not constraints.inbound:
        return False  # Empty dict = block all

    if edge_type not in constraints.inbound:
        return False

    allowed_sources = constraints.inbound[edge_type]
    if allowed_sources is WILDCARD:
        return True

    assert isinstance(allowed_sources, set)
    return from_type in allowed_sources


def _edge_allows_source(from_type: str, edge_type: str) -> bool:
    """Check if edge type constraint allows this source node type."""
    constraints = _edge_type_registry.get_optional(edge_type)
    if constraints is None:
        return False  # No edge constraint = no additional permission

    if constraints.sources is None:
        return False  # None = not defined, no permission granted

    if constraints.sources is WILDCARD:
        return True

    assert isinstance(constraints.sources, set)
    return from_type in constraints.sources


def _edge_allows_target(to_type: str, edge_type: str) -> bool:
    """Check if edge type constraint allows this target node type."""
    constraints = _edge_type_registry.get_optional(edge_type)
    if constraints is None:
        return False

    if constraints.targets is None:
        return False

    if constraints.targets is WILDCARD:
        return True

    assert isinstance(constraints.targets, set)
    return to_type in constraints.targets


def validate_edge(from_type: str, to_type: str, edge_type: str) -> None:
    """Validate edge creation against node and edge type constraints.

    Uses Permission Union: an edge is allowed if EITHER node OR edge type
    constraints permit it, unless explicitly blocked by the node.

    Raises InvalidEdgeError if the edge violates constraints.
    """
    # Phase 1: Check explicit blocks (these always fail, edge constraints can't override)
    if _is_explicitly_blocked_outbound(from_type):
        raise InvalidEdgeError(f"{from_type} cannot create any outbound edges")
    if _is_explicitly_blocked_inbound(to_type):
        raise InvalidEdgeError(f"{to_type} cannot receive any inbound edges")

    # Phase 2: Check source permission (node OR edge constraint)
    source_allowed_by_node = _node_allows_outbound(from_type, to_type, edge_type)
    source_allowed_by_edge = _edge_allows_source(from_type, edge_type)

    if not (source_allowed_by_node or source_allowed_by_edge):
        # Build helpful error message
        constraints = _node_registry.get_optional(from_type)
        if constraints is not None:
            if constraints.outbound and edge_type in constraints.outbound:
                allowed_targets = constraints.outbound[edge_type]
                raise InvalidEdgeError(
                    f"{from_type} cannot create '{edge_type}' edge to {to_type}. " f"Allowed targets: {allowed_targets}"
                )
            elif constraints.outbound:
                raise InvalidEdgeError(
                    f"{from_type} cannot create '{edge_type}' edges. " f"Allowed: {set(constraints.outbound.keys())}"
                )
        raise InvalidEdgeError(f"{from_type} cannot create '{edge_type}' edge to {to_type}")

    # Phase 3: Check target permission (node OR edge constraint)
    target_allowed_by_node = _node_allows_inbound(to_type, from_type, edge_type)
    target_allowed_by_edge = _edge_allows_target(to_type, edge_type)

    if not (target_allowed_by_node or target_allowed_by_edge):
        # Build helpful error message
        constraints = _node_registry.get_optional(to_type)
        if constraints is not None:
            if constraints.inbound and edge_type in constraints.inbound:
                allowed_sources = constraints.inbound[edge_type]
                raise InvalidEdgeError(
                    f"{to_type} cannot receive '{edge_type}' edge from {from_type}. "
                    f"Allowed sources: {allowed_sources}"
                )
            elif constraints.inbound:
                raise InvalidEdgeError(
                    f"{to_type} cannot receive '{edge_type}' edges. " f"Allowed: {set(constraints.inbound.keys())}"
                )
        raise InvalidEdgeError(f"{to_type} cannot receive '{edge_type}' edge from {from_type}")
