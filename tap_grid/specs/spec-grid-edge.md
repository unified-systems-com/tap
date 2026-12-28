# Grid Edge Specification

## Philosophy

Edges are the connective tissue of the grid. They model directed, typed relationships between entity instances and are themselves first-class entities on the spine. The edge model is intentionally minimal: type, direction, and optional properties. Richness comes from the entities they connect and the constraints placed on them, not from the edge itself.

## Goals

|    |               |                                                                                                |
| :---: | ---        | ---                                                                                            |
| 1. | Directed      | Edges have an explicit source (`from_entity`) and target (`to_entity`)                         |
| 2. | Typed         | Edges carry a type slug that defines the nature of the relationship                            |
| 3. | Constrained   | Edge creation is validated against configurable node and edge-type constraints                 |
| 4. | First-Class   | Edges are entities: each `Edge` instance has a backing Entity on the spine                     |


## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-grid-edge-endpoints | [Edge Endpoint Validation](#edge-endpoint-validation) | Implemented | `Edge.save()` confirms both endpoints exist in the DB before creating the backing Entity |
| req-grid-edge-model | [Edge Model Declaration](#edge-model-declaration) | Implemented | `Edge` model fields, indexes, and entity spine integration |
| req-grid-edge-constraints | [Edge Constraint Validation](#edge-constraint-validation) | Implemented | Permission Union model for node and edge-type constraints |
| req-grid-edge-service | [Edge Service Layer](#edge-service-layer) | Implemented | `create_edge()` as the canonical mutation path for edge creation |
| req-grid-edge-nono | [No Edges Between Edges](#no-edges-between-edges) | Implemented | Service-layer rule prohibiting edges whose endpoints are themselves edges |
| req-grid-edge-properties | [Edge Property Validation](#edge-property-validation) | Implemented | Optional JSON Schema validation backed by an in-memory edge property schema registry |
| req-grid-edge-schema-exposure | [Edge Property Schema Exposure](#edge-property-schema-exposure) | Proposed | **Backlog (2026-08-10).** The registry's per-type `property_schema` is enforced but invisible at the API boundary: `EdgeIn.properties` reads as free-form in OpenAPI and no edge-type discovery endpoint exists. Surface the schemas so machine callers can see what the service layer will enforce |
| req-grid-edge-schema-required | [Properties Require A Schema](#properties-require-a-schema) | Proposed | **Corrected semantics (2026-08-10).** Properties are optional; carrying them is not: writing non-empty `properties` to an edge type with no registered schema becomes a fail-closed error. Narrows the exception in `req-grid-edge-properties-6/-7`, which inadvertently allowed schema-less payloads. Transition: burn down the 9 known offenders, then flip — the write-path check needs no ratchet |
| req-grid-edge-produced-batch | [PRODUCED_BATCH Standard Edge](#produced_batch-standard-edge) | Implemented | Canonical edge from any batch producer to a `Batch` entity; replaces embedded batch-ID lists |
| req-grid-edge-identity-declaration | [Edge Identity Declaration](#edge-identity-declaration) | Proposed | Every edge type declares, on its edge definition, how a relationship of that type is found again: declared discriminators (objects with a path and a description) or keyless with a reason |
| req-grid-edge-one-live-per-source | [One Live Edge Per Source](#one-live-edge-per-source) | Proposed | Every edge type declares `at_most_one_live_per_source`, required, rolled out in three steps; a declaring type gets a second-live-edge refusal from one generic partial unique index, with a named error. No plugin type is named in core. |
| req-grid-edge-identity | [Edge Identity](#edge-identity) | Implemented | A live edge is found by (type, source id, target id, discriminator values) under the identity lock; ambiguity fails the batch; an incomplete key is rejected; no unique index; a returning edge gets a new id |
| req-grid-edge-produced-batch-claims | [PRODUCED_BATCH Claims](#produced_batch-claims) | Implemented | `PRODUCED_BATCH` is a plain key (job, batch); at most one `imported` edge per batch; a violation is a loud error recorded on the job |
| req-grid-edge-internal | [Internal-Only Edge Types](#internal-only-edge-types) | Implemented | An edge type may be declared internal-only: the generic edge verbs and GRIFT import refuse it, subsystem code writes it through a trusted-internal path, and GRIFT export leaves it out. The node rule (`req-grid-entity-internal`) applied to edges |
| req-grid-edge-compound | [Compound Edges](#compound-edges) | Implemented | A middle node per kind plus ordinary role edges, declared by `COMPOUND_EDGE` on the middle model; `<KIND>_SOURCE` / `_DESTINATION` / `_CARRIER` and `TRAVERSES_COMPONENT`; the middle node retires with a declared end in the delete walk; left out of reconcile's contradiction check; drawn as one arrow |
| req-grid-edge-type-validation | [Per-Type Validation In The Write](#per-type-validation-in-the-write) | Backlog | An edge type registers a check the write pipeline runs on create and replace, inside the transaction with the endpoints locked; a refusal rolls the batch back. First consumer: `FILE_CONTENTS` (Issue# 1237 - tap) |


## Explanation

Edges are modeled using a standard directed graph representation: a source entity, a target entity, and a type label on the connection. Because edges are backed by `BaseModel`, every edge row on `tap_edge` has a corresponding row on the entity spine. This makes edges first-class participants in the graph — they can carry dimensions, be referenced by entity ID, and be resolved via the model registry just like any other entity type.

The constraint system governs which edges are valid. Constraints can be declared by node types (what outbound/inbound edges they support) or by edge types (which source and target node types they can connect). Validation uses a Permission Union model: the edge is allowed if either constraint system permits it, but explicit blocks always win. See `req-grid-edge-constraints` for the full semantics.

Endpoint validation sits below constraint validation in the stack: it is a hard prerequisite that ensures the entities being connected actually exist before any further checks or writes proceed.


### Edge Endpoint Validation
----
RID: `req-grid-edge-endpoints`

Status: `Implemented`

Edges connect two existing entities. Before `Edge.save()` creates a backing Entity or writes to the database, it must confirm that both `from_entity` and `to_entity` reference Entity rows that actually exist. This prevents orphaned or dangling edges from entering the graph and gives `Edge.save()` the concrete entity types it needs to resolve `DEFAULT_DIMENSIONS` inheritance (see `req-grid-dimension-dc`).

#### Status Details
Implemented in `tap_grid/models.py` as `Edge.save()`. Tests in `tap_grid/tests/test_models.py` under `TestEdgeEndpointValidation`.

#### Implementation
`Edge.save()` overrides `BaseModel.save()`. At the start of the auto-creation path (when `entity_id is None`), before any write, it validates that `from_entity_id` and `to_entity_id` are set and that their rows exist:

```python
# Inside Edge.save() — fires before super().save()
if not Entity.objects.filter(pk=self.from_entity_id).exists():
    raise ValueError(
        f"Edge.from_entity {self.from_entity_id} does not exist on the spine."
    )
if not Entity.objects.filter(pk=self.to_entity_id).exists():
    raise ValueError(
        f"Edge.to_entity {self.to_entity_id} does not exist on the spine."
    )
```

The validation runs before backing Entity creation so that a failed check never leaves an orphaned Entity row on the spine.

At the service layer, `create_edge()` receives full `Entity` instances, so the caller's FK assignment implicitly sets valid IDs. The model-level check is a safety net for any path that bypasses the service layer (e.g., direct `Edge.objects.create()` in tests or migrations).

#### Development

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-edge-endpoints-1 | From Entity Validated | Implemented | `Edge.save()` raises `ValueError` if `from_entity_id` does not correspond to an existing Entity row. | |
| req-grid-edge-endpoints-2 | To Entity Validated | Implemented | `Edge.save()` raises `ValueError` if `to_entity_id` does not correspond to an existing Entity row. | |
| req-grid-edge-endpoints-3 | Validation Precedes Write | Implemented | Both endpoint checks complete before any Entity row is created or any DB write for the Edge occurs. | |
| req-grid-edge-endpoints-4 | Endpoints Are Live | Implemented | The service layer refuses to create an edge whose endpoint is tombstoned (`entity_tombstoned`), deciding on row-locked endpoints so the refusal holds under a concurrent delete; `Edge.save()`'s existence check (`-1`, `-2`) is the floor beneath it, not the whole rule. | `req-grid-service-delete-tombstone-7`; Issue# 609 - tap (ruled 2026-09-18). `tap_grid/tests/test_edge_onto_tombstone.py`. |

#### Future
Consider batching both DB checks into a single query (`Entity.objects.filter(pk__in=[from_id, to_id]).count() == 2`) to reduce round-trips under high write volume.


### Edge Model Declaration
----
RID: `req-grid-edge-model`

Status: `Implemented`

#### Status Details
Implemented as part of initial tap_grid scaffolding. Retroactively specified here.

#### Implementation
`Edge` is declared in `tap_grid/models.py` as a concrete `BaseModel` subclass with `ENTITY_TYPE = "edge"`.

Fields:

| Field | Type | Notes |
| --- | --- | --- |
| `from_entity` | ForeignKey → Entity, CASCADE | Source of the directed relationship. Reverse accessor: `edges_out` |
| `to_entity` | ForeignKey → Entity, CASCADE | Target of the directed relationship. Reverse accessor: `edges_in` |
| `edge_type` | CharField(max_length=255, db_index=True) | Type slug (e.g. `MENTORS`, `APPLIES_TO`). No FK — decoupled for speed |
| `properties` | JSONField(default=dict, blank=True) | JSON payload for this edge instance; may be any valid JSON unless constrained by `property_schema` |

Inherited from `BaseModel`: `entity` (OneToOneField to spine), `flip_map`, and the spine copies `spine_deleted_at` and `spine_dimensions` (`req-grid-entity-spine-copies`). `originating_grid_id`, `created_at`, `updated_at` and the batch pointers (`last_changed_batch_id`, `last_observed_batch_id`, `req-grid-entity-batch-pointers`) live on the edge's backing `Entity`; the typed `batch_id` was removed with the base-model release (Issue# 1288 - tap), and each history row names its batch in its own `batch_id`.

Compound indexes on `(from_entity, edge_type)` and `(to_entity, edge_type)` support the primary traversal patterns — "all edges of type X leaving node A" and "all edges of type X arriving at node B" — without full table scans.

`get_display_name()` returns a human-readable label: `"{from_entity_id} --[{edge_type}]--> {to_entity_id}"`.

Because `Edge` extends `BaseModel`, every `Edge` has a backing Entity on the spine. Edges can carry dimensions, be resolved by entity ID, and be deleted by cascading from their backing Entity.

#### Development

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-edge-model-1 | Edge BaseModel Subclass | Implemented | `Edge` is a concrete `BaseModel` subclass with `ENTITY_TYPE = "edge"` declared in `tap_grid/models.py`. | |
| req-grid-edge-model-2 | Endpoint Foreign Keys | Implemented | `from_entity` and `to_entity` are ForeignKeys to `Entity` with `on_delete=CASCADE` and reverse accessors `edges_out` / `edges_in`. | |
| req-grid-edge-model-3 | Edge Type Field | Implemented | `edge_type` is a `CharField(max_length=255, db_index=True)`. | |
| req-grid-edge-model-4 | Properties Field | Implemented | `properties` is a `JSONField(default=dict, blank=True)` for arbitrary edge metadata. | |
| req-grid-edge-model-5 | Traversal Indexes | Implemented | Compound indexes on `(from_entity, edge_type)` and `(to_entity, edge_type)` are defined in `Edge.Meta.indexes`. | Required for performant traversal queries. |
| req-grid-edge-model-6 | Entity Spine Integration | Implemented | Every `Edge` has a backing `Entity` row auto-created by `BaseModel.save()`. Edges can carry dimensions, be resolved by entity ID, and cascade-deleted from their Entity. | |

#### Future


### Edge Constraint Validation
----
RID: `req-grid-edge-constraints`

Status: `Implemented`

#### Status Details
Implemented in `tap_grid/constraints.py`. Retroactively specified here.

#### Implementation
Two constraint systems operate in parallel. An edge is permitted if either system allows it. Explicit blocks always reject.

**Node constraints** (declared on `BaseModel` subclasses as `OUTBOUND_EDGES` / `INBOUND_EDGES`):

```python
OUTBOUND_EDGES = [
    {"nodes": [{"type": "precept"}], "edges": [{"type": "APPLIES_TO"}]},
]
```

- `OUTBOUND_EDGES` — edge types and target node types this node can create outbound edges to
- `INBOUND_EDGES` — edge types and source node types this node can receive
- Omitting `"nodes"` key = wildcard: any target/source node type is allowed for that edge type
- `OUTBOUND_EDGES = []` or `INBOUND_EDGES = []` = explicit block-all — no edge-type constraint can override it
- Registered in `_NODE_REGISTRY` at class-definition time via `BaseModel.__init_subclass__`

**Edge type constraints** (declared in registered app `edge_types` definitions, including core apps and plugins):

```python
edge_types = [
    {"slug": "MENTORS", "sources": [{"type": "character"}], "targets": [{"type": "character"}]},
]
```

- `sources` — which source node types this edge type can connect from
- `targets` — which target node types this edge type can connect to
- Omitting `sources` or `targets` = wildcard for that side
- Multiple apps can register the same edge type; sets are unioned
- Registered in `_EDGE_TYPE_REGISTRY` via `register_edge_type_constraints()`

**Permission Union**: `validate_edge(from_type, to_type, edge_type)` in `tap_grid/constraints.py` applies the union logic and raises `InvalidEdgeError` with a descriptive message if the edge is not permitted. `create_edge()` calls `validate_edge()` before any DB write.

#### Development
The two-system model gives app authors flexibility. A model can declare what edges its node type supports (node constraints) or an edge type declaration can define what nodes it can connect — either is sufficient to permit an edge. Explicit blocks are intentionally stronger than permission grants so a node that declares itself fully closed cannot be bypassed by a permissive edge type.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-edge-constraints-1 | Node Constraint Registration | Implemented | `OUTBOUND_EDGES` and `INBOUND_EDGES` on a `BaseModel` subclass are parsed and registered in `_NODE_REGISTRY` at class-definition time via `__init_subclass__`. | |
| req-grid-edge-constraints-2 | Edge Type Constraint Registration | Implemented | Registered app `edge_types` entries with `sources`/`targets` are registered in `_EDGE_TYPE_REGISTRY` via `register_edge_type_constraints()`. | |
| req-grid-edge-constraints-3 | Permission Union | Implemented | An edge is allowed if node constraints permit it OR edge-type constraints permit it. Either is sufficient. | |
| req-grid-edge-constraints-4 | Explicit Block Wins | Implemented | `OUTBOUND_EDGES = []` or `INBOUND_EDGES = []` blocks all edges unconditionally; edge-type constraints cannot override an explicit block. | |
| req-grid-edge-constraints-5 | InvalidEdgeError Raised | Implemented | `validate_edge()` raises `InvalidEdgeError` with a descriptive message when constraints are violated. | |
| req-grid-edge-constraints-6 | Validated Before Write | Implemented | `create_edge()` calls `validate_edge()` before any DB write; `InvalidEdgeError` propagates to the caller with no DB side effects. | |

#### Future
Consider a management command that audits registered node and edge-type constraints against the entity type registry to surface configuration errors at startup.


### Edge Service Layer
----
RID: `req-grid-edge-service`

Status: `Implemented`

#### Status Details
Implemented in `tap_grid/services.py`. The `create_edge()` function was updated to remove manual Entity pre-creation in favor of `Edge.save()` auto-creation per `req-grid-entity-base-5`. Retroactively specified here.

#### Implementation
`tap_grid/services` is the canonical mutation API for edges. Every edge write goes through the write pipeline (`write_batch` and the verbs built on it), never a direct ORM call, so constraint validation, the batch, provenance and history are guaranteed.

**`create_edge(from_entity, to_entity, edge_type, properties=None, *, caller_context=None, batch_name=None, batch_description=None)`**:
1. Calls `validate_edge(from_entity.entity_type, to_entity.entity_type, edge_type)` — raises `InvalidEdgeError` on violation.
2. Writes the edge through `write_batch` (the `create_edge` verb); `Edge.save()` auto-creates the backing Entity, named from the endpoints and the type.
3. Returns the created `Edge` instance.

`create_edge()` takes full `Entity` instances (not IDs) so that `entity_type` is available for constraint validation without an extra DB query. Edge updates and deletes are the pipeline verbs `patch_edge`, `replace_edge` and `delete_edge_by_entity` (a tombstone with a reason, `spec-grid-service-delete`).

The `display_name` override and the object-taking `delete_edge(edge)` were removed (Issue# 957 - tap). An edge's name is derived today and re-synced on every save, so the override never survived the next save, and setting it meant a second write outside the batch. A declared edge name that survives is Issue# 743 - tap, and would ride the pipeline's own write. `delete_edge(edge)` hard-deleted the row outside the pipeline.

#### Development

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-edge-service-1 | Validates Before Write | Implemented | `create_edge()` calls `validate_edge()` before any DB write; `InvalidEdgeError` propagates to the caller with no DB side effects. | |
| req-grid-edge-service-2 | Returns Created Edge | Implemented | `create_edge()` returns the `Edge` instance with its backing Entity populated. | |
| req-grid-edge-service-3 | Display Name Override | Deprecated | If `display_name` is provided to `create_edge()`, the backing Entity's `display_name` is updated after creation. | Removed, Issue# 957 - tap: an edge's name is derived (`Edge.get_name`) and re-synced on every save, so the override did not survive, and it was a second write outside the batch. A declared edge name is Issue# 743 - tap. |
| req-grid-edge-service-4 | delete_edge Cascades via Entity | Deprecated | `delete_edge()` deletes through `edge.entity.delete()`, which cascades to the Edge row. | Removed, Issue# 957 - tap: a hard delete outside the pipeline. Edges are tombstoned by `delete_edge_by_entity`. |

#### Future
Edge writes record provenance through the pipeline. Property updates are `patch_edge` / `replace_edge`.


### No Edges Between Edges
----
RID: `req-grid-edge-nono`

Status: `Implemented`

Edges model relationships between things, not between relationships. Allowing edges whose endpoints are themselves edges collapses the model into a hypergraph with significantly higher traversal complexity. This rule keeps the graph semantically flat.

#### Status Details
Implemented in `tap_grid/services.py` as a guard at the top of `create_edge()`. Tests in `tap_grid/tests/test_services.py` under `TestNoEdgesBetweenEdges`.

#### Implementation
`create_edge()` in `tap_grid/services.py` raises `InvalidEdgeError` if either endpoint's `entity_type` is `"edge"`. This check runs before constraint validation.

```python
# Inside create_edge(), before validate_edge()
if from_entity.entity_type == "edge":
    raise InvalidEdgeError("Edges cannot have other edges as endpoints (from_entity is an edge).")
if to_entity.entity_type == "edge":
    raise InvalidEdgeError("Edges cannot have other edges as endpoints (to_entity is an edge).")
```

This is a service-layer rule only. The database schema does not enforce it — `from_entity` and `to_entity` are plain ForeignKeys to `Entity` with no check constraint on `entity_type`. A connection created by bypassing the service layer will be accepted by the DB.

#### Development

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-edge-nono-1 | Source Cannot Be Edge | Implemented | `create_edge()` raises `InvalidEdgeError` if `from_entity.entity_type == "edge"`. | |
| req-grid-edge-nono-2 | Target Cannot Be Edge | Implemented | `create_edge()` raises `InvalidEdgeError` if `to_entity.entity_type == "edge"`. | |
| req-grid-edge-nono-3 | Check Precedes Constraint Validation | Implemented | The entity type checks fire before `validate_edge()` is called. | |
| req-grid-edge-nono-4 | Schema Does Not Enforce | Implemented | The database schema does not constrain this; enforcement is service-layer only. | Intentional. |

#### Future
If graph query patterns ever require edges-on-edges (e.g., for annotation or provenance edges on graph structure itself), revisit this rule before lifting it — the traversal implications are significant.


### Edge Property Validation
----
RID: `req-grid-edge-properties`

Status: `Implemented`

Edge types may define a `property_schema` JSON Schema in registered app `edge_types` declarations (including core apps and plugins). When defined, this schema is used every time edge properties are created or updated. If no `property_schema` is defined for an edge type, no property validation is performed.

This schema lives in registered `edge_types` declarations and is not sourced from `EntityType` storage.

#### Status Details
Implemented in `tap_grid/constraints.py` (`_EDGE_PROPERTY_SCHEMA_REGISTRY`, `register_edge_property_schema`, `get_edge_property_schema`, `validate_edge_properties`), `tap_grid/models.py` (`Edge.save()`), the write pipeline's edge update path (`patch_edge` / `replace_edge`; `update_edge_properties()` was removed, Issue# 957 - tap), and `tap_plugins/base.py` (`_register_edge_constraints()`). Tests in `tap_grid/tests/test_constraints.py` under `TestEdgePropertySchemaRegistry` and `TestValidateEdgeProperties`, `tap_grid/tests/test_models.py` under `TestEdgePropertyValidation`, and `tap_grid/tests/test_services.py` under `TestUpdateEdgeProperties` (now through `patch_edge` / `replace_edge`).

#### Implementation
**Schema declaration source**
- `property_schema` is declared on edge type definitions in registered app `edge_types`.
- At app startup, declared schemas are loaded into an in-memory registry in `tap_grid/constraints.py`, patterned after `_EDGE_TYPE_REGISTRY`.

**In-memory registry design**
- Registry name: `_EDGE_PROPERTY_SCHEMA_REGISTRY`.
- Key: `edge_type` slug (`str`).
- Value: JSON Schema object (`dict[str, Any]`) used to validate `Edge.properties`.
- Accessors:
  - `register_edge_property_schema(edge_type, property_schema)` for startup registration.
  - `get_edge_property_schema(edge_type)` for runtime lookup during create/update.
- Lifecycle:
  - Populated during app registration from all registered app `edge_types` declarations (core apps and plugins).
  - Read-only during request handling; writes happen only during startup/registration.
- Conflict policy:
  - If a schema is already registered for an `edge_type`, any additional schema registration for that same `edge_type` raises a configuration error.
  - No merge behavior is allowed for property schemas (unlike constraint union), to prevent silent drift/overwrite.

Example:

```python
edge_types = [
    {
        "slug": "USES_PANEL",
        "sources": [{"type": "page"}],
        "targets": [{"type": "panel"}],
        "property_schema": {
            "type": "object",
            "required": ["id"],
            "properties": {
                "id": {"type": "string", "pattern": "^[a-z][a-z0-9-]*$"},
            },
        },
    },
]
```

**Validation scope**
- Validation runs on every edge creation.
- Validation runs on every edge property update.
- This includes any canonical service-layer mutation path and direct model save paths that change `properties`.

**Validation behavior**
- Runtime validation resolves schema via `get_edge_property_schema(edge_type)`.
- If schema exists, validate `properties` against that schema.
- If schema is missing, skip property validation entirely.
- When schema is missing, any JSON value is accepted for `properties`.
- Schema strictness (including `additionalProperties`) is fully controlled by schema authors.

**Error behavior**
- Property schema validation failures raise a dedicated error type: `EdgePropertyValidationError`.
- Validation failure blocks persistence of invalid properties.

#### Development
Property validation should be implemented as a standalone validation step that composes with existing edge constraint checks (`validate_edge`) but remains logically separate from topology permission checks.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-edge-properties-1 | Schema Defined in edge_types | Implemented | `property_schema` may be declared on registered app `edge_types` entries and is used as the runtime source for property validation. | Not sourced from `EntityType`. |
| req-grid-edge-properties-2 | In-Memory Registry Stores Schemas | Implemented | Startup registration loads declared schemas into `_EDGE_PROPERTY_SCHEMA_REGISTRY`, keyed by edge type slug. | Patterned after constraints registries. |
| req-grid-edge-properties-3 | Registry Duplicate Is Error | Implemented | Registering a second schema for an already-registered edge type raises a configuration error. | No merge or overwrite behavior. |
| req-grid-edge-properties-4 | Validate on Create | Implemented | Edge property payloads are validated against registry-provided schema on every edge creation when a schema is defined for the edge type. | |
| req-grid-edge-properties-5 | Validate on Update | Implemented | Edge property payloads are validated against registry-provided schema on every edge property update when a schema is defined for the edge type. | |
| req-grid-edge-properties-6 | Missing Schema Skips Validation | Implemented | If an edge type has no registered schema, property validation is not executed. | To be narrowed by `req-grid-edge-schema-required`: skip-validation will apply only to edges carrying no properties. |
| req-grid-edge-properties-7 | Any JSON Allowed Without Schema | Implemented | When no schema is registered for an edge type, `properties` may be any valid JSON value. | To be superseded by `req-grid-edge-schema-required`: non-empty `properties` without a schema becomes an error. |
| req-grid-edge-properties-8 | Dedicated Validation Error | Implemented | Schema validation failures raise `EdgePropertyValidationError` rather than `InvalidEdgeError`. | `create_edge` raises it; through the pipeline verbs (`patch_edge`, `replace_edge`, `write_batch`) the failure is reported as `validation_error`, not as an unhandled `internal_error` (Issue# 957 - tap). `tap_grid/tests/test_services.py::TestUpdateEdgeProperties::test_invalid_properties_are_refused`. |
| req-grid-edge-properties-9 | Schema Author Controls Strictness | Implemented | The system does not impose default `additionalProperties`; strictness is determined by each schema definition. | |

#### Future
Define a shared helper for schema lookup and validation so create/update paths cannot drift and all property mutations enforce identical behavior.

### Properties Require A Schema

RID: `req-grid-edge-schema-required`

Status: `Proposed`

**The corrected reading of the original exception** (identified 2026-08-10). The intent
behind optional `property_schema` was "an edge type need not carry properties at all" —
not "an edge type may carry unvalidated properties." `req-grid-edge-properties-6/-7` as
implemented allow the latter, and the live grid shows the consequence: of 13 edge types
carrying non-empty properties in the reference instance, 9 have no schema — including the
trust-semantics edges (`TRUSTS_ISSUER__identity_core`, `IDENTITY_VOUCHED_BY__sigstore_core`,
`SCOPED_TO_COMPLIANCE_BOUNDARY__compliance_core`, `FEDERATES_VIA__github_core`) whose
payloads the compliance story reads. The security-relevant edges skewed *toward* the
unvalidated set, not away from it.

The corrected rule: **properties are optional; carrying them is not.**

- An edge type with no registered schema may exist and be used freely — with empty
  `properties` only.
- Writing non-empty `properties` to an edge type with no registered schema is a
  fail-closed error (same error family as `EdgePropertyValidationError`), at the same
  enforcement points as schema validation (service layer + `Edge.save()`).
- Equivalently: registering a schema is the act that *enables* the `properties` field for
  that edge type.
- **System-owned property keys are a separate lane** (clarified 2026-08-10). Keys written
  and validated by core machinery — today exactly `hotlink`
  (spec-grid-hotlink.md, `req-grid-hotlink-edge-data`: shape checked at class-definition
  time, semantics validated by the service layer) — are exempt from the per-type schema
  requirement and are validated by their owning system, once, centrally. The
  mandatory-schema rule applies to the payload *net of* system-owned keys; per-type
  schemas MUST NOT redeclare system-owned keys (one shape, one owner). An edge type whose
  properties are hotlink-only needs no schema at all.

#### Transition (burn down, then flip — no ratchet)

The write path itself is the enforcement point, so no CI ratchet is needed: once the rule
is live, every mutation in every environment hits the check. The interim is a burn-down,
not a guard-building exercise:

1. **Burn down the true offender set, data- and writer-code-informed.** After the
   system-owned lane is subtracted, the observed 9 reduce sharply: `USES_ARRANGEMENT`,
   `USES_ELEVATION`, `USES_DEFAULT_ELEVATION`, and `IDENTITY_VOUCHED_BY__sigstore_core`
   are hotlink-only — covered by the hotlink machinery, nothing to author. What remains:
   `TRUSTS_ISSUER__identity_core` + `FEDERATES_VIA__github_core` (the shared
   `{link_rule, matched_value}` provenance shape — one schema constant owned by
   identity_core, referenced by github_core) and `SCOPED_TO_COMPLIANCE_BOUNDARY__compliance_core`
   (decided 2026-08-10: schema the field **as-is** — the `kludge` name stays, honestly
   marking the v0 auto-membership rule; the real boundary-membership management design is
   tracked as a revisit note in the aws_core spec, and renaming waits for that design). `USES_SEARCH`'s `search-id`
   and `USES_LAYOUT`'s 2 legacy `layout-id` rows are **deleted, not schema'd**
   (investigated 2026-08-10): they are v0 layout-definition binding remnants — read by
   no code, binding into a steps pipeline superseded by the v1 dual-mode definition whose
   reference binding rides hotlink (`req-viz-layout-dual-mode`; future step-to-search
   composition binds the same way, see spec-viz-system.md). Remove from the
   `tap_web/data/*.grift.json` seeds and clean existing rows by data migration. Derive
   the remaining schemas from writer code plus observed rows, so the flip does not strand
   live data behind a stricter-than-reality schema (existing rows stay readable —
   enforcement is on writes — but *updates* must validate).
2. **Flip runtime enforcement in core** once all 9 are schema'd. Ordering is enforced by
   the existing pin flow: the plugin releases must precede the core flip, and the
   `requires_tap` floor on those releases plus the then-current `test_all` pin bumps make the sequence
   explicit rather than hoped-for (the two-mains model). Any schema-less
   property-carrying edge type introduced *during* the burn-down window simply breaks at
   the flip and gets fixed then — which is the enforcement working, not a gap needing a
   parallel guard.

The `add-edge` skill should state the rule as mandatory-when-properties from the start.
Feeds `req-grid-edge-schema-exposure` (exposure is only as valuable as schema coverage)
and the generative-testing lane (`req-cicd-live-instance-testing`): under this rule,
every properties-carrying edge type is generatively testable by construction.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-edge-schema-required-1 | Non-Empty Properties Demand A Schema | Partial | Writing non-empty `properties` to an edge type with no registered schema raises a fail-closed error at the service layer and `Edge.save()`. | Narrows `req-grid-edge-properties-6/-7`. **Warn mode Implemented 2026-08-11** (`constraints.ENFORCE_EDGE_SCHEMA_REQUIRED = False`, log site `[d393]`) — the 0.1.x posture per the published contract. **Flip retargeted to 0.3.0 (ruled 2026-09-19, Issue# 660 - tap):** 0.2.0 was cut on the natural-key breaking change (UUIDv8 over SHA-256) before the `-3` burn-down was done, so 0.2.0 still warns; the 0.3.0 flip sets it True and completes this ACID. |
| req-grid-edge-schema-required-2 | Schema-less Types Stay Legal | Implemented | Edge types without schemas remain fully usable with empty `properties`; no registration burden is added for property-free edges. | Preserves the original exception's true intent. |
| req-grid-edge-schema-required-3 | Flip Follows Burn-Down | Proposed | Runtime enforcement lands only after the true offender set (net of the system-owned lane) is schema'd or migrated; plugin releases precede the core flip via the normal pin flow. | No interim ratchet — the write-path check is the guard. |
| req-grid-edge-schema-required-4 | Skill Teaches The Rule | Implemented | The `add-edge` skill presents `property_schema` as mandatory whenever the edge will carry properties. | Author-time enforcement of the same rule; names the system-key exception. |
| req-grid-edge-schema-required-5 | System-Owned Keys Exempt And Reserved | Implemented | The enforcement check validates system-owned keys (today: `hotlink`) via their owning machinery and applies the schema requirement to the remainder; per-type schemas may not redeclare system-owned keys. | One shape, one owner; hotlink-only edge types need no schema. Central payload check: `tap_grid.hotlink.EDGE_HOTLINK_PAYLOAD_SCHEMA` / `validate_edge_hotlink_payload`; registration rejects redeclaring schemas; `USES_PANEL` migrated off its per-type hotlink declaration in the same change. |

### Edge Property Schema Exposure

RID: `req-grid-edge-schema-exposure`

Status: `Proposed`

`req-grid-edge-properties` enforces per-edge-type JSON Schemas at the service layer — but
the enforcement is **invisible from outside**. In the live OpenAPI document (observed
2026-08-10), `EdgeIn.properties` is the API surface's only free-form object: the contract
says "any dict" while the service layer will reject payloads against a schema the caller
had no way to see. There is also no edge-type discovery endpoint parallel to the
`entity_types` router, so the registry's schemas are unreachable via the API entirely.

This is the machine-legibility doctrine (spec-ai-integration.md) applied to edges: the
named consumers are AI callers (tap_ai and external assistants composing edge writes),
generative API testing (Schemathesis can only produce schema-valid `properties` for a
type it can look up — see `req-cicd-live-instance-testing`), and any external API client.
A declared-but-undiscoverable schema is the JSONB-blobs-un-schema'd gap wearing an
API-boundary hat.

#### Implementation (sketch — refine at build time)

- An edge-type discovery lane mirroring `entity_types`: list registered edge types with
  their `property_schema` (null when none is registered — absence is honest, not hidden).
- OpenAPI honesty for `EdgeIn.properties`: a static document cannot express per-type
  conditional schemas cleanly; at minimum the field description names the validation and
  points at the discovery lane. Generating a `oneOf` over registered types at
  schema-build time is the stronger option — evaluate cost when building.
- Validation failures surface as structured 4xx responses carrying the JSON Schema error
  path, not a bare message (`EdgePropertyValidationError` → API error shape).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-edge-schema-exposure-1 | Edge-Type Discovery Endpoint | Proposed | Registered edge types are listable via the API, each carrying its `property_schema` or an explicit null. | Mirrors the `entity_types` lane. |
| req-grid-edge-schema-exposure-2 | OpenAPI Names The Validation | Proposed | The OpenAPI document for edge writes declares that `properties` is validated per edge type and where to find the schema. | Free-form-with-a-pointer minimum; generated `oneOf` stretch. |
| req-grid-edge-schema-exposure-3 | Structured Validation Errors | Proposed | `EdgePropertyValidationError` reaches API callers as a structured error with the failing schema path. | Machine-actionable, not prose-only. |


### PRODUCED_BATCH Standard Edge

RID: `req-grid-edge-produced-batch`

Status: `Implemented`

`PRODUCED_BATCH` is the **canonical, grid-standard edge** from a batch-producing entity to the `Batch` it created. Any code that generates a `Batch` — collectors, GRIFT-import callers, future ingestion or API surfaces — relates the producing record to the resulting `Batch` through a `PRODUCED_BATCH` edge rather than embedding batch entity IDs inside the producer's own fields. `Batch` is `BaseModel`-backed and therefore on the entity spine; the producer→batch relationship is a graph relationship and MUST be expressed as an edge so it is traversable (visualization, traversal language, read surfaces) instead of opaque producer-local JSON.

Endpoints and direction:

- **Direction:** producer → batch. `from_entity` is the producing record (e.g. a `CollectionJob`); `to_entity` is the `Batch`.
- **Target constraint:** `to` is always the `batch` entity type.
- **Source constraint:** open by design — any producer entity type may originate a `PRODUCED_BATCH` edge. New producers reuse the standard edge and do not amend this requirement.
- Registered by **tap_grid core** as an edge-type constraint via `register_edge_type_constraints` (not a per-plugin `edges/*.edge.json` or per-node `OUTBOUND_EDGES` declaration), so the edge is uniform everywhere and owned by the grid. The registration lives in `tap_grid/core_edges.py` (`register_core_edges()`), called from `TapCoreConfig.ready()`.

Property schema (registered via `register_edge_property_schema`):

- `disposition` (string, required): one of `imported` (the producer wrote/created this batch on this run) or `skipped` (the producer submitted this batch but the importer skipped it as already-present / idempotent). This preserves, in one traversable relationship, the information previously carried by an embedded `{"imported": [...], "skipped": [...]}` split.
- No default `additionalProperties` is imposed (per `req-grid-edge-properties-9`); producers may extend with their own validated properties.

Edges are created through the canonical `create_edge()` service path (`req-grid-edge-service`). This requirement supersedes embedded batch-ID-list patterns: a caller that previously stored `{"imported": [...], "skipped": [...]}` (e.g. `CollectionJob.grift_batches`) instead creates one `PRODUCED_BATCH` edge per batch with the appropriate `disposition`. The producer's own sole-writer / terminal-state rules govern *when* the edges are created, not whether.

**Demand signals.** Beyond replacing embedded batch-ID lists, this edge has a second, independent consumer: **relative panel resolution** (`req-web-panel-entity-resolution-relative` in `tap_web/specs/spec-web-panel-entity-resolution-v0.md`) traverses `PRODUCED_BATCH` so a dropped batch-summary panel can resolve "the batch this run produced" from a run-page URL keyed by the producing `CollectionJob`. That consumer is `Proposed` (unbuilt), but no longer *blocked*: this edge now exists, so the prerequisite it named is satisfied. The first producer of these edges is the CARES collector runtime — at terminal state the `run_collector` task body creates one `PRODUCED_BATCH` edge per produced batch (`req-tap-cares-collector-grift-import-6`); the former `CollectionJob.grift_batches` JSONField has been removed.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-edge-produced-batch-1 | Core-Registered Standard Edge | Implemented | tap_grid core registers `PRODUCED_BATCH` edge-type constraints (`to` = `batch`, open source set) plus a `disposition` property schema. Not plugin- or node-declared. | `tap_grid/core_edges.py:register_core_edges()`, called from `TapCoreConfig.ready()`. |
| req-grid-edge-produced-batch-2 | Canonical Producer Relationship | Implemented | Any entity that generates a `Batch` relates to it via a `PRODUCED_BATCH` edge created through `create_edge()`, never via embedded batch-ID fields. | First producer: `tap_cares.tasks._link_produced_batches`. |
| req-grid-edge-produced-batch-3 | Disposition Property | Implemented | Each edge carries `disposition` ∈ {`imported`, `skipped`}, distinguishing batches the run wrote from batches the importer skipped as already-present. | Enforced by the registered property schema (`disposition` required, enum). |
| req-grid-edge-produced-batch-4 | Traversable Replacement | Implemented | Producer→batch relationships are discoverable by graph traversal; consumers query the edge, not producer-local JSON. Supersedes `CollectionJob.grift_batches`. | Read via `tap_grid.batch.produced_batches[_by_producer]`; `CollectionJob.grift_batches` field removed. |

#### Future

Richer per-batch properties (counts, importer diagnostics) are additive `properties` on the same edge type; they do not require a new edge type.


### Edge Identity Declaration
----
RID: `req-grid-edge-identity-declaration`

Status: `Proposed`

An edge's `id` is an assigned UUIDv7, exactly as a node's is (`req-grid-entity-natural-key`). How a relationship is *found again* is a separate, declared thing: every edge type states it on its **edge definition**, in one optional field, `identity`. This is the edge half of the 2026-09-15 ruling in `docs/misc/doc-grid-reconcile-design.md` ("Edges — RULED": assigned ids, optional natural keys, declared discriminators); the epic is Issue# 911 - tap.

#### Status Details
Proposed; the declaration itself is built (Issue# 913 - tap): `edge-definition.schema.json` carries `identity`, `tap_grid/edge_identity.py` parses and registers it, every definition home registers it, and every core edge type declares one. Acceptance `-5` (a declaration change is a migration) is a process rule with no code yet. The importer finds ref-addressed edges by it (`req-grid-edge-identity`).

#### Implementation
**Shape.** `identity` is an object with exactly one of two members:

```json
"identity": {
  "discriminators": [
    {
      "path": "scope",
      "description": "The dependency scope exactly as the source declares it (runtime, build, test). Set by the collector from the manifest section the dependency appears in. In the key because one package can depend on another at two scopes at once."
    }
  ]
}
```

```json
"identity": {
  "keyless": { "reason": "A scheduled fire is something this grid recorded, never something it re-observes." }
}
```

`discriminators` is an array and **may be empty**: an empty array is the *plain key*, an edge identified by (type, source, target) alone, which is what 196 of the 220 edge types in the census taken for Issue# 911 - tap already are. Plain is therefore a declaration, not an absence. `keyless` says the type observes no source relationship, with a reason for a reader who is deciding whether the declaration is still right.

**A discriminator is an object, never a bare string.** `path` locates a value inside the edge's `properties`; `description` says, for a human and for a robot, what the value is, how it is set and why it is in the key. A discriminator that cannot be described that way is usually not one.

**The test for a discriminator** (2026-09-15 ruling): a property is in the key only if two edges that differ in it can be true at the same time. a dependency `scope` qualifies, because one package can depend on another at runtime and at test time at once; a state that replaces its predecessor (a permission level) does not, because `admin` and `write` cannot coexist on one pair. A discriminator changing is one fact ending and another beginning (end and mint), never a rename. The test is a judgement; it is the reason `description` is mandatory, and the reviewer of a declaration is its enforcement.

**Declare the unit of meaning first.** Two steps of one job can both use one action at one ref. A key of `{source, target, ref}` deliberately collapses them, which is right if the edge asserts "this job uses this action at this ref" and wrong if it asserts "this step invokes this action". Decide which relationship the type asserts, then choose the discriminators that separate every occurrence that assertion intends to keep apart.

**One home, no merge.** The declaration lives wherever the edge type's definition does: an `.edge.json` file for a plugin (`req-tap-plugin-manifest-v0-edge-identity`) and the registration entry for a core-registered type. It is held in an in-memory registry patterned on the property-schema registry (`req-grid-edge-properties-2`). Edge-type constraints union across plugins; an identity declaration must not, because two plugins disagreeing about what makes an edge the same edge would be silent drift. A second declaration for one type is a configuration error.

**Undeclared is not plain.** Three states, never two: plain (`discriminators: []`), keyless, and undeclared. An undeclared type is treated as neither. An edge addressed by an explicit id behaves exactly as today whatever the type declares; an edge addressed by a batch-local ref (which is how a collector stops deriving ids) needs a declaration, and a ref-addressed edge of an undeclared type fails the batch (`req-grid-edge-identity-6`), after a warn-mode period that lets producers declare first (Issue# 928 - tap). Core-registered types must all declare (`-7`); plugin types may be undeclared only until the rollout of the declarations is complete, and making the declaration mandatory for them is a later decision that this requirement does not make.

#### Development
The key an edge declares is the edge's *own* identity. It does not say which endpoint life or which perspective the edge belongs to; that binding is `req-grid-edge-identity-1`. A key is a correlation handle and carries no uniqueness constraint, as for nodes (`req-grid-entity-natural-key-3`); the corner case of a type with no key at all is `req-grid-edge-identity-5`.

Prior art converges on declaring, never inferring: TigerGraph's `DISCRIMINATOR`, Kubernetes' `list-map-keys`, Datomic's `tupleAttrs` and PG-Keys all name the discriminating properties per type, while Neo4j's `MERGE` treats whatever is in the pattern as identity, so a volatile property there mints a new edge every run.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-edge-identity-declaration-1 | Declared On The Edge Definition | Implemented | `identity` is an optional object on an edge definition with exactly one of `discriminators` (array, empty meaning the plain key) and `keyless` (an object with a non-empty `reason`). Both, neither, or any other member is invalid. | Added to `edge-definition.schema.json`; `tap_grid/edge_identity.py::parse_edge_identity`. `tap_grid/tests/test_edge_identity_declaration.py::TestTheShape`. |
| req-grid-edge-identity-declaration-2 | Discriminators Are Objects | Implemented | Each discriminator is an object with a `path` into the edge's `properties` and a non-empty `description`; a bare string is invalid, and no two discriminators of one declaration share a path. | The path grammar is the node natural key's (`req-grid-entity-natural-key-14`), read by the one parser. `tap_grid/tests/test_edge_identity_declaration.py::TestTheShape`. |
| req-grid-edge-identity-declaration-3 | A Discriminator Exists In The Property Schema | Implemented | Every discriminator path resolves through the type's `property_schema` (the check of `req-grid-entity-natural-key-17`, applied to edges). A type that declares discriminators without a `property_schema` is a configuration error. | A path that points nowhere is a configuration error, as for nodes. `tap_grid/tests/test_edge_identity_declaration.py::TestResolvesThroughThePropertySchema`. |
| req-grid-edge-identity-declaration-4 | One Declaration Per Type | Implemented | Registering a second identity declaration for an edge type raises a configuration error; declarations are not merged. | Patterned on `req-grid-edge-properties-3`. `tap_grid/tests/test_edge_identity_declaration.py::TestTheRegistry`. |
| req-grid-edge-identity-declaration-5 | A Declaration Change Is A Migration | Proposed | Changing the discriminators of an edge type that has live rows lands with a data migration; no separate version field exists. | As for nodes (`req-grid-entity-natural-key-8`). Declaring identity for a type with no rows is free. |
| req-grid-edge-identity-declaration-6 | Keyless Says Why | Implemented | A `keyless` declaration carries a non-empty `reason`. | As `req-grid-entity-natural-key-5`. `tap_grid/tests/test_edge_identity_declaration.py::TestTheShape::test_keyless_without_a_reason_is_refused`. |
| req-grid-edge-identity-declaration-7 | One Registered Value | Implemented | The declaration is readable through the edge-type registry by every consumer of identity (the importer, the removal path, validators), from the one registered value. | Derive once; no second copy. `tap_grid/edge_identity.py::get_edge_identity`; `tap_grid/tests/test_edge_identity_declaration.py::TestTheRegistry`. |


### Edge Identity
----
RID: `req-grid-edge-identity`

Status: `Implemented`

A live edge is **found** by the same mechanism a node is: a declared set of properties, a generated search over live rows, the identity lock (`req-grid-entity-identity-lock`), and an ambiguity error. No unique index.

#### Status Details
Implemented (Issue# 913 - tap): `resolve_edge_identity` in `tap_grid/services/__init__.py` and the importer's edge step (`tap_grid/grift/importer.py::_resolve_edge_identities`), with acceptance `-1` to `-13` implemented and undeclared types in warn mode until Issue# 928 - tap. Still to build: endpoints by natural key (Issue# 914 - tap) and removal by identity (Issue# 915 - tap). Today an edge is found only by an explicit id: a collector that wants re-runs to update in place derives a UUIDv5 and supplies it, and a derived id cannot coexist with a terminal tombstone (the dead end `req-grid-entity-natural-key` describes for nodes).

#### Implementation
**Identity.** The identity of a live edge is `(edge_type, from_entity_id, to_entity_id, the value at each declared discriminator path)`. It binds to the endpoints' **entity ids**: lookup first resolves each endpoint to a live entity, then searches among live edges attached to *those* ids. An edge attached to a different live row that happens to share the endpoint's natural key is never returned.

**Lookup.** Among live edges of the type between the resolved endpoints, filtered by the declared discriminator values. Zero matches: the edge is new and takes its provisional id (an assigned UUIDv7). One: that row is found and the batch's edge replaces it. More than one: the whole batch fails with nothing written, and the error names every candidate id. A tombstoned edge is never found. A relationship that returns after its edge was retired is a **new edge with a new id**; no verb restores an id (`req-grid-reconcile-terminology-2`), and the lookup being limited to live rows is what makes that safe. The existing compound indexes on `(from_entity, edge_type)` and `(to_entity, edge_type)` (`req-grid-edge-model-5`) serve the search.

**Lock.** Before it reads the grid for an edge, the importer takes the identity lock (`req-grid-entity-identity-lock`) keyed by the identity (type, endpoint ids, discriminator values), through the same helper that claims the node lock, so two writers resolving one relationship serialise and the second finds the first's row. A keyless type is locked too, on (type, source, target): it has no search, but its duplicate check reads the grid all the same, and without the lock two writers would each see no duplicate and both insert. **One order per batch** (Issue# 943 - tap): the verbs lock as they look up, in the order they meet the batch's objects, so the importer first takes every lock the batch will need, sorted. Node keys come first, since an edge's key needs its endpoints' final ids. Edge keys follow, with ref edges, keyless duplicate checks and deletes by identity together. Two batches naming the same relationships in opposite orders then take the shared locks in one order, and neither holds one while waiting for the other's. The identity lock is re-entrant, so each verb's own lock call returns at once. It is held to the end of the transaction. It is a row claim (`req-grid-entity-identity-lock`), so its lock-table cost does not grow with the number of identities a batch names. It replaced one advisory lock per identity, each of which took a slot in PostgreSQL's shared lock table, so a large enough batch exhausted it (Issue# 1348 - tap).

**An incomplete key is rejected.** A declared discriminator that is absent, `null` or empty (an empty string, object or array) makes the edge's key incomplete. The edge is **rejected**, never matched as "not found", so a thin edge cannot mint a duplicate on every run. This is deliberately **not** the node convention, where an empty string is observed-empty and is searched (`req-grid-entity-natural-key-16`): for a node the empty value is a fact about the source object; for an edge discriminator it distinguishes nothing, and the 2026-10-02 ruling is to reject it.

**Plain and keyless.** A plain type (`discriminators: []`) is found by (type, source, target); a re-sent edge finds and replaces its row. A **keyless** type has no search at all: nothing says a second submission is the same edge, so a submission whose (type, source, target) equals another edge of that type, in the same batch or already live on the grid, fails the whole batch. The check runs inside the batch first, then against the grid. An edge addressed by an id that already names itself is a replace of itself and is not a duplicate. Allowing a type to hold several identical edges on purpose, and deleting one of N duplicates, are parked until a real case exists.

**One relationship, one edge, per batch.** Two ref-addressed edges of one batch that carry the same identity fail the batch, whether or not a row exists yet: lookup runs before the batch writes, so the search alone cannot see the first of the pair. This is the edge counterpart of `req-grid-entity-natural-key-13`'s rule for nodes.

**Found edges are updates, and updates have one classification.** A found edge is written through the same write classification a found node is, so a re-observation of an unchanged edge is recorded as a re-observation and not as a change. This requirement defines no classification of its own and must not grow one: until the time-and-observation work (Issue# 886 - tap, Phase 1) ships its classification, a found edge is replaced exactly as a found node is (`replace_edge` beside `replace_node`), and when that work lands edges adopt it with nodes. The interface is one: *the write path a found row takes*.

**A lookup is a read.** Finding an edge searches the live grid on the submitter's behalf and tells it what was found (the found id, or every candidate on ambiguity). Importing (`grid.import_grift`) and writing (`grid.write`) are not reading (`grid.read`), so the importer authorises `grid.read` in the import's scope before it looks up any edge, and refuses the batch otherwise with nothing written and nothing disclosed. Node refs, which also search the grid, follow the same rule (`req-grid-import-grift-identity-5`).

**Dimensions do not participate.** As for nodes (`req-grid-entity-natural-key-10`), lookup ignores dimensions. Two perspectives sharing one edge row is the known limitation; dimension-scoped identity waits on per-run collector configuration (Issue# 907 - tap).

#### Development
Why a lookup and not a unique index: a natural key is a correlation handle (`req-grid-entity-natural-key-3`), and a database constraint on a key that perspectives will later need to share would have to be removed again. The cost is the lock and the extra lookups per edge, one of each inside the batch's transaction; the build measures it on a representative import before deciding whether a bulk path is needed.

Cut-over: edges collectors wrote under derived ids are live today. Identity lookup is therefore a search that must find them by (type, source, target, discriminators), not an id derivation, and an audit for duplicate (type, source, target) groups on each grid precedes enabling it.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-edge-identity-1 | Bound To Endpoint Entity Ids | Implemented | Lookup resolves both endpoints to live entities first and searches live edges attached to those ids; an edge attached to a different live row sharing an endpoint's natural key is not returned. | The binding invariant of the 2026-09-15 ruling. `tap_grid/edge_identity.py::find_live_edges`; `tap_grid/tests/test_grift_edge_identity.py::TestAPlainKey::test_the_same_type_between_other_endpoints_is_another_edge`. |
| req-grid-edge-identity-2 | Zero, One, Many | Implemented | No live match creates a new edge with its provisional id; one match is found and replaced; more than one fails the whole batch with nothing written and every candidate id named. | As `req-grid-entity-natural-key-9` and `-13`. `tap_grid/tests/test_grift_edge_identity.py::TestAPlainKey`, `::TestADiscriminatedKey`. |
| req-grid-edge-identity-3 | Live Rows Only | Implemented | A tombstoned edge is never found; a returning relationship is a new edge with a new id; no verb restores a tombstoned id. | `req-grid-reconcile-terminology-2`. `tap_grid/tests/test_grift_edge_identity.py::TestAPlainKey::test_a_tombstoned_edge_is_not_found_and_a_return_gets_a_new_id`. |
| req-grid-edge-identity-4 | Lock Before Reading The Grid | Implemented | Before any read of the grid for an edge (the identity search, or a keyless type's duplicate check), the importer takes the transaction-scoped identity lock (`req-grid-entity-identity-lock`) keyed by the identity, or by (type, source, target) for a keyless type; it refuses to run outside a transaction. Two concurrent writers of one edge key produce one edge, and two concurrent writers of one keyless relationship produce one edge and one failed batch. | Two-connection tests: `tap_grid/tests/test_grift_edge_identity.py::TestTwoWriters` (a plain key and a keyless type); `::TestOutsideATransaction`. All of a batch's locks are taken up front in one sorted order, nodes then edges (Issue# 943 - tap); `tap_grid/tests/test_grift_lock_order.py::TestOppositeOrders`. The lock's mechanism, a row claim under `req-grid-entity-identity-lock` (Issue# 1348 - tap), is that requirement's; this criterion held on the advisory lock before it and holds on the claim. |
| req-grid-edge-identity-5 | Keyless Duplicates Fail The Batch | Implemented | An edge of a keyless type whose (type, source, target) equals another in the same batch, or a live edge on the grid, fails the whole batch; the in-batch check runs first, and the grid check runs under the lock of `-4`. An edge addressed by its own existing id is not a duplicate of itself. | Batch first, then grid. `tap_grid/tests/test_grift_edge_identity.py::TestAKeylessType`. |
| req-grid-edge-identity-6 | Ref-Addressed Edges Need A Declaration | Implemented | A ref-addressed edge of a type with no identity declaration fails the batch as `identity_undeclared`; an id-addressed edge is unaffected by the declaration. Until the flip (Issue# 928 - tap) the importer runs in warn mode: such an edge is created as before, with no lookup, the import result is unchanged, and a warning naming the type is logged, so producers can declare their types before anything refuses them. | Warn mode until Issue# 928 - tap (ruled 2026-10-02): `tap_grid/edge_identity.py::ENFORCE_EDGE_IDENTITY_DECLARED`, log site `[9acf]`. `tap_grid/tests/test_grift_edge_identity.py::TestAnUndeclaredType`. |
| req-grid-edge-identity-7 | Core Types Declare | Implemented | Every edge type registered by tap core carries an identity declaration, and a guard fails an undeclared one. | The guard derives the core set from `CORE_EDGE_TYPES` and every first-party app's `edge_types`. `tap_grid/tests/test_edge_identity_declaration.py::TestCoreTypesDeclare`. |
| req-grid-edge-identity-8 | Incomplete Key Rejected | Implemented | An edge whose declared discriminator is absent, `null` or empty is rejected with a code naming the path (`incomplete_edge_key`); it is never matched as "not found" and never written. | Differs from node `-16` on the empty string; ruled 2026-10-02. `tap_grid/tests/test_grift_edge_identity.py::TestADiscriminatedKey::test_an_absent_null_or_empty_discriminator_is_rejected`. |
| req-grid-edge-identity-9 | One Edge Per Key Per Batch | Implemented | Two ref-addressed edges of one batch with the same identity fail the batch as `duplicate_edge`, whether or not a row exists. | Counterpart of `req-grid-entity-natural-key-13`, including a ref beside an explicitly addressed edge of the same relationship. `tap_grid/tests/test_grift_edge_identity.py::TestAPlainKey`. |
| req-grid-edge-identity-10 | Found Edges Take The Node Write Path | Implemented | A found edge is written through the same write classification as a found node and no other; this requirement defines none. | The one interface with Issue# 886 - tap. A found edge's id replaces the provisional one, so the importer routes it to `replace_edge`, as a found node goes to `replace_node`. `tap_grid/tests/test_grift_edge_identity.py::TestAPlainKey::test_a_resent_ref_edge_finds_its_edge_and_replaces_it`. |
| req-grid-edge-identity-11 | Dimensions Ignored By Lookup | Implemented | Edge lookup matches on identity alone; no dimension participates. | As `req-grid-entity-natural-key-10`. `tap_grid/tests/test_grift_edge_identity.py::TestAPlainKey::test_dimensions_do_not_participate`. |
| req-grid-edge-identity-12 | Lookup Is Index-Backed | Implemented | The edge search is served by the existing endpoint-and-type indexes; the build records the per-edge lookup and lock cost on a representative import. | Measured, not planned (a plan assertion rides planner tie-breaks, Issue# 925 - tap): one identity-lock statement and one bounded search (`LIMIT 11`) per looked-up edge, the lock first. `tap_grid/tests/test_grift_edge_identity.py::TestTheVerb::test_each_looked_up_edge_costs_a_fixed_number_of_queries`. |
| req-grid-edge-identity-13 | A Lookup Is A Read | Implemented | The importer authorises `grid.read` in the import's scope before looking up any edge; an actor without it is refused with nothing written and no id disclosed. | Enforced twice: the importer asks once per batch that reads the grid (an undeclared type's ref in warn mode reads nothing and asks nothing), and `resolve_edge_identity` is itself gated on `grid.read` as well as `grid.write`, so no caller can skip it. Node refs: `req-grid-import-grift-identity-5`. `tap_grid/tests/test_grift_edge_identity.py::TestALookupIsARead`. |


### PRODUCED_BATCH Claims
----
RID: `req-grid-edge-produced-batch-claims`

Status: `Implemented`

Refines `req-grid-edge-produced-batch` (ruled 2026-10-02) and leaves its text as it stands. A batch is produced by one job, so the job-to-batch relationship is singular, but a *job* may mention a batch it did not produce.

#### Status Details
Implemented. The claims path is built (Issue# 918 - tap): criteria 1 to 4. Criterion 5 holds the rule against every other writer by making `PRODUCED_BATCH` internal-only (Issue# 948 - tap, `req-grid-edge-internal`), so the claims path is its only writer. The claims path is `tap_cares/tasks.py::_link_produced_batches`, which the task body now calls just before its terminal write, on both terminal paths, so a refused claim is recorded by that write. Before this, the edges were created after the job's results were persisted, by a step that only logged, and a document submitted twice within one run could yield two edges for one (job, batch) pair. Tests: `tap_cares/tests/test_produced_batch_claims.py`.

#### Implementation
`PRODUCED_BATCH` is a **plain key** (`discriminators: []`): its identity is (job, batch). It is not keyless. `disposition` is a defined and consumed property (`req-grid-edge-produced-batch-3`; the batch read helpers and the cold-boot gate read it), so a later job holding a `skipped` edge to a batch it did not produce is designed behaviour and not an error: `skipped` means "submitted, and the importer found it already present", so it claims no creation.

A repeat submission of one batch within one job collapses to one edge, and `imported` beats `skipped`. The one invariant is that **at most one job holds an `imported` edge to a given batch**. A second `imported` claim is a loud error, **recorded on the job** (persisted, not merely logged); the job's status does not change, because its data has already committed.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-edge-produced-batch-claims-1 | A Plain Key | Implemented | `PRODUCED_BATCH` declares `discriminators: []`, so its identity is (job, batch). | `tap_grid/core_edges.py::PRODUCED_BATCH_IDENTITY`. `tap_grid/tests/test_edge_identity_declaration.py::TestCoreTypesDeclare::test_produced_batch_is_a_plain_key`. |
| req-grid-edge-produced-batch-claims-2 | A Repeat Collapses | Implemented | A batch submitted more than once within one job yields one edge, and `imported` wins over `skipped`. | Claims collapse per batch (`_collapse_claims`), and the edge is found by identity before one is created, so linking again adds none and an `imported` claim upgrades this job's `skipped` edge. `::test_a_batch_submitted_twice_in_one_run_is_one_imported_edge`, `::test_linking_again_makes_no_second_edge_and_imported_upgrades_skipped`. |
| req-grid-edge-produced-batch-claims-3 | A Later Job May Skip | Implemented | A job may hold a `skipped` edge to a batch it did not produce without error. | The disposition semantics already in force. `::test_a_later_job_skipping_a_batch_it_did_not_produce_is_fine`. |
| req-grid-edge-produced-batch-claims-4 | A Conflicting Claim Is Refused | Implemented | A job's `imported` claim on a batch another job already holds as `imported` is checked and written atomically, with the batch row locked: it writes no edge, and it is a loud error recorded on the job; the job's status is unchanged. | The batch row is locked and `imported_by` read in one savepoint per `imported` claim, in batch-id order so two jobs never wait on each other; a refused claim logs `[d812]` and is recorded in the job's `results.error` as `PRODUCED_BATCH_CONFLICT` by the terminal write (a claim that fails otherwise is `PRODUCED_BATCH_LINK_FAILED`). `::test_a_second_imported_claim_is_refused_and_recorded_on_the_job`, `::test_a_failed_run_records_a_refused_claim_too`, `::test_two_jobs_claiming_the_same_batches_in_opposite_orders_do_not_deadlock`. |
| req-grid-edge-produced-batch-claims-5 | No Writer Adds A Second Imported Holder | Implemented | At most one job holds an `imported` edge to one batch, whatever writes it: a generic edge write or a GRIFT import that would add a second `imported` holder is refused. | Issue# 948 - tap: `PRODUCED_BATCH` is internal-only (`req-grid-edge-internal`), so the generic verbs and GRIFT refuse every write of it, and the claims path (criterion 4) is the one writer. `tap_grid/tests/test_edge_internal.py::TestTheGenericVerbsRefuse`, `::TestGriftRefuses`. |


### One Live Edge Per Source
----
RID: `req-grid-edge-one-live-per-source`

Status: `Proposed`

A pointer is an edge that says "this source currently points at that target", and a source may hold only one such edge at a time. Today core cannot enforce that: an edge's identity is `(type, source, target)` plus declared discriminators, so two writers that each create the first pointer both succeed (`req-grid-edge-identity`). This requirement adds a declaration an edge type makes once, and a core mechanism that enforces it for any type that makes it, with no plugin type named in core.

#### Status Details
Proposed. Decided by the owner on 2026-12-23: Q328a "a yes" to the generic declaration, enforced by core; Q329a "a yes" to a required key, rolled out in three steps; Q329b "no" to an optional key. Q330 "yes" sets the floor rule below. No code is written yet.

#### Implementation
**Declaration.** The edge definition carries one top-level boolean, `at_most_one_live_per_source`. `true` declares the constraint for that edge type; `false` declares it unconstrained. The value is registered once per type, alongside the identity declaration, and every consumer reads it from that one registry entry.

The key is **required** on every edge definition. A definition without it fails to load, loudly, naming the type. No absence is ever read as a choice (`explicit over silent defaults`, the owner's standing rule Q85c). An optional key, where absence means unconstrained, was considered and rejected.

**Rollout, in three steps.** The required key reaches the fleet in this order, and no step is skipped:

1. **Tap accepts the key.** `edge-definition.schema.json` admits `at_most_one_live_per_source`. A definition that omits it still loads during this step, and its type is recorded as **undeclared** (a declared state of its own, see the mechanism): its rows are stamped `NULL`, a third state that is never read as `false`. An omitted key is never read as "unconstrained" (`explicit over silent defaults`, Q85c), including during this step.
2. **Every plugin adds the key.** The fleet update is batched on the housekeeping epic (tap#1760), each plugin declaring `true` or `false` explicitly for every edge type it defines.
3. **Tap requires the key.** Only after step 2, a definition without the key fails to load.

**Mechanism.** Four additions to the edge table and the database, all generic:

1. A nullable tri-state column `one_live_per_source`: `true` (declared constrained), `false` (declared unconstrained), `NULL` (the row's type is undeclared). No payload may name it; the write guard refuses one that does.
2. A **declaration table**, `tap_edge_type_declaration`, with **one row for every registered edge type**. Its value is explicit and one of three: `true`, `false`, or `undeclared`. `undeclared` is a declared state of its own: a definition that omits the key is recorded as `undeclared`, never inferred from a missing row or read as `false` (`explicit over silent defaults`, Q85c). Each row also records `declared_by_version`, the version of the plugin whose definition wrote the value (the authority rule under Transitions). Boot writes every row, in the same transaction as the transitions below, so no registered type lacks a row.
3. **The database sets the stamp.** A row-level trigger, on insert and on update of `edge_type`, `spine_deleted_at` or `one_live_per_source`, sets the stamp from the type's declaration row (`true` to `true`, `false` to `false`, `undeclared` to `NULL`), whatever the writer sent for the column. A stale or wrong value in a write is overwritten, so no write can leave a live row outside the index. The trigger takes no lock of its own: every writer of an edge takes the declaration row first, under the lock order below. Every registered type has a row, and an insert for a type with no row is refused. A writer never chooses the stamp: not the service, not the GRIFT importer, and not an old process still holding an older definition in memory. An update that clears `spine_deleted_at` (a revival) is refused: a deleted edge is never made live again, and a returning edge is a new edge with a new ID (`req-grid-edge-identity`; the owner's ruling, Q346, that deleted things always come back with a new id).
4. One partial unique index, `uq_tap_edge_one_live_per_source`, on `(from_entity_id, edge_type)` where `spine_deleted_at IS NULL` and `one_live_per_source IS TRUE`. `NULL` and `false` rows are outside it. `spine_deleted_at` is the database-kept copy of the source-independent liveness of the edge (`BaseModel`, the spine copies), so the index needs no join and the database enforces it under concurrency.

Because the index is restricted to rows the flag marks, it constrains only the types that declare it. Types that do not declare it are unaffected, and core names none of them.

**Violation.** A write that would create a second live flagged edge from a source fails with the error code `edge_one_live_per_source_violated`, naming the edge type and the source. The batch is refused as a whole: no part of it is applied (`req-grid-service-batch-occ`, the atomic batch). A violation is never silently ignored or converted into an update. A write from a process that predates the constraint and hits the index receives the database refusal instead of the named error; it is still refused, never accepted.

**Lock order.** One order everywhere: the declaration row is locked before any edge row. Every boot decision takes the declaration row `FOR UPDATE` before it reads the stored value or version it decides from (see Transitions). Every writer of an edge of a type takes that type's declaration row `FOR SHARE` before its own INSERT or UPDATE of that edge. Adoption and the transitions take the declaration row `FOR UPDATE` and then restamp edge rows, which is the same order. No path takes an edge row and then waits for a declaration row, so two paths cannot wait on each other, and a deadlock between the write path and boot cannot arise.

**Adoption.** A transition that makes a type constrained (`false` or `undeclared` to `true`) runs in one transaction, and in that transaction only:

1. It locks the type's declaration row exclusively. Writers that are inserting rows of that type hold the shared lock until they commit, so this step waits for them. It is lock ordering inside the database, not a wait, timeout or retry that core adds.
2. It lists every source with more than one live edge of that type, whatever the rows' stamps (`NULL`, `false` or `true`). If any exist it refuses, naming each source and its edges, and nothing is changed.
3. Otherwise it sets the declaration row to `true` and restamps every live row of the type to `true`. The unique index now covers them, so any duplicate that a concurrent writer could still add would fail this same transaction, not be left behind.

Retiring a duplicate is an operator's act; core does not choose which one to keep.

**Deploy precondition: none needed for correctness.** No writer's stamp is trusted: the trigger sets it from the declaration table, and the index refuses a duplicate from any writer, old or new. An old writer that still knows only the old declaration cannot leave an unflagged live row of a constrained type after adoption, because its rows are stamped from the table. The adoption transaction is the only point where the declaration changes, so no ordering of deploy steps can create an unconstrained window. The precondition that remains is operational only: an old writer's refused write is a database error for that writer to report, and core does not promise that the old code reports it well.

**Transitions.** Each registered type's declared value is compared with the declaration table at boot, after migrate and before any write is served. Each comparison takes the type's declaration row `FOR UPDATE` first and reads the stored value and version under that lock, so an older boot and a newer boot serialise. Only a differing transition runs, and it runs again on every plugin upgrade that changes a declaration. When the two agree nothing happens, so the step is idempotent.

**Seed before the first comparison.** On the first boot that carries this mechanism, a registered type with no declaration row gets an `undeclared` row, in the same transaction and before any comparison runs. A type that already has live edges therefore enters the comparison with a row, and its rows are then carried by the transition the loaded definition calls for (an explicit `true` adopts; an omitted key stays `undeclared`, stamp `NULL`). Without the seed, a first boot would find no row to compare and would leave pre-existing live edges unstamped for a declared type.

**Authority.** Each declaration row records `declared_by_version`, the plugin version whose definition wrote its value. A boot whose loaded definition carries an **older** version than the row's recorded version refuses to change the value, naming both versions and the type, and changes nothing. A boot at the same or a newer version applies its transition as above. A same-or-newer boot that agrees with the stored value advances `declared_by_version` to its own version without changing the value, so an older boot that later disagrees is refused. An older-version boot that agrees with the row's value has nothing to change, is not refused, and does not change the version. This keeps a rolled-back or stale process from re-flipping a declaration that a newer plugin set.

- **false or undeclared to true:** the adoption step above runs. If duplicates exist, boot refuses, naming each source; no flag is set and nothing is cleared. The `NULL` rows of an undeclared type are restamped like any other live row, so the step-3 rollout needs no separate rule.
- **true to false:** in the same transaction, the declaration row is set to `false`, and the stamp is cleared on that type's live rows (`one_live_per_source` set false). The constraint then no longer applies to them. The count of rows cleared is written to the boot log, so the change is visible, never silent.
- **true to undeclared, before step 3:** a loaded definition of a `true` type that now omits the key is recorded as `undeclared`. In the same transaction the declaration row is set to `undeclared` and the stamp is set to `NULL` on that type's live rows, so existing rows and new inserts agree again (an inserted row takes its stamp from the table, so no live `true` row can sit beside `NULL` inserts). The count of rows re-marked is written to the boot log.
- **undeclared to false, before step 3:** a loaded definition that now declares `false` for a type recorded `undeclared` sets the declaration row to `false` and re-marks that type's live rows `false`, in one transaction, and logs the count. No duplicate check is needed: `false` rows are outside the index.
- **false to undeclared, before step 3:** a loaded definition that now omits the key for a type recorded `false` sets the row to `undeclared` and re-marks its live rows `NULL`, in one transaction, and logs the count.
- **A declared type whose definition drops the key (step 3 onward):** a `true` or `false` declaration that a loaded definition no longer carries is a mismatch. Boot refuses, naming the type; the value is never guessed or cleared on absence. The true-to-undeclared transition above does not apply from step 3, because an omitted key no longer loads.
- **A plugin upgrade that flips the value** re-runs whichever of the transitions above applies, at the boot that loads the new definition.
- **Rows of a type no loaded definition declares (step 3 onward):** are not cleared and not adopted: boot refuses, naming the type and its count of **live** rows (`spine_deleted_at IS NULL`); tombstoned rows are not counted. The recovery is an operator's act, one of two: restore the declaration, or retire the type's live rows (tombstone them). The next boot then proceeds. A type is never unflagged by disappearing: declaration rows are never deleted, so the last recorded value keeps stamping. Both refusals in this section apply only from step 3. Before step 3, a definition that omits the key is `undeclared`: it loads, its row records `undeclared`, and nothing is refused for it.

**Floor.** `edge-definition.schema.json` is closed (`additionalProperties: false`), so a tap without this key rejects a definition that uses it. A plugin that emits the key, with either value (`true` or `false`), therefore raises its `requires_tap` floor to the tap release that ships the key. A plugin that emits nothing is still in step 1 and loads on any tap that accepts the key. That is a breaking minor by the fleet's convention, ruled by the owner under Q330 ("yes").

#### Development
The constraint is on the relationship *from a source*, not on the pair (source, target). Two different targets from one source are refused, which is the point: a pointer has one target at a time. Moving a pointer is a compare-and-swap of its live edge in one batch (`req-grid-service-batch-occ`), never two live edges briefly. The flag lives on the row, not in the type registry, so the index needs no list of plugin types and a migration never has to be re-run when a plugin adds the declaration.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-edge-one-live-per-source-1 | Declared On The Edge Definition | Proposed | `at_most_one_live_per_source` is a boolean on every edge definition, required once step 3 of the rollout has run; `false` means unconstrained. During step 1 an omitted key makes the type undeclared (stamp `NULL`), never unconstrained. A definition without it fails to load, naming the type, once step 3 has run. | Schema change in `edge-definition.schema.json`. Three-step rollout (accept, plugins add, require); Q329a. |
| req-grid-edge-one-live-per-source-2 | Stamped By The Database | Proposed | On insert, and on update of `edge_type`, `spine_deleted_at` or `one_live_per_source`, a database trigger sets the stamp from the type's declaration row (`true`, `false`, or `undeclared`, which stamps `NULL`), whatever the writer sent, and takes no lock of its own. Every registered type has a row, and an insert for a type with no row is refused. No writer chooses the stamp, and a payload naming the column is refused. | Callers never set the column; the trigger is the single source. |
| req-grid-edge-one-live-per-source-3 | One Partial Unique Index | Proposed | `uq_tap_edge_one_live_per_source` is unique on `(from_entity_id, edge_type)` where `spine_deleted_at IS NULL` and `one_live_per_source`. No plugin type appears in core. | Generic; new types need no migration. |
| req-grid-edge-one-live-per-source-4 | A Second Live Edge Is Refused Loudly | Proposed | A second live flagged edge from one source fails the batch with `edge_one_live_per_source_violated`, naming type and source; nothing in the batch is applied. | Atomic batch, as `req-grid-service-batch-occ`. |
| req-grid-edge-one-live-per-source-5 | Adoption Checks Every Live Row | Proposed | Adopting the declaration for a type locks its declaration row, refuses on any source with more than one live edge whatever the rows' stamps, naming each, and otherwise restamps all live rows true in the same transaction. | Never chooses which edge to keep. No timeout or retry is added. |
| req-grid-edge-one-live-per-source-6 | Retired Edges Do Not Count | Proposed | A tombstoned flagged edge does not occupy the source's slot; a new live edge may then be created from that source. An update that clears a tombstone (a revival) is refused; the returning edge is a new edge with a new ID. | The index's `spine_deleted_at IS NULL` term; the identity rule `req-grid-edge-identity`, Q346. |
| req-grid-edge-one-live-per-source-7 | Declaration Transitions Are Carried At Boot | Proposed | At boot, each type's declared value is compared with the declaration table, under that type's declaration row `FOR UPDATE`, and only a differing transition runs, in one transaction. A registered type with no row is seeded `undeclared` first, before the comparison. False or undeclared to true adopts (ACID-5); true to false clears the live stamps and logs the count; true to undeclared, before step 3, re-marks the live rows `NULL` and logs the count; undeclared to false and false to undeclared, before step 3, each re-mark the live rows in one transaction and log the count; from step 3, a live row of a type no loaded definition declares refuses boot, counted over live rows only, and a `true` or `false` declaration whose definition drops the key refuses boot. Idempotent. | Runs after migrate, before any write is served; re-runs on a plugin upgrade that flips a value. |
| req-grid-edge-one-live-per-source-8 | Declaration Records Its Writer's Version | Proposed | Each declaration row records `declared_by_version`. A boot whose definition carries an older version than the row's recorded version refuses to change the row's value, naming the type and both versions, and changes nothing. A same-or-newer boot applies its transition, and one that agrees advances the recorded version without changing the value, so an older boot that later disagrees is refused. An older boot that agrees with the stored value is not refused. | Keeps a stale process from re-flipping a declaration a newer plugin set. |
| req-grid-edge-one-live-per-source-9 | One Lock Order | Proposed | The declaration row is locked before any edge row. Every boot decision takes it `FOR UPDATE` before reading the stored value or version. Every writer of an edge of a type takes that type's declaration row `FOR SHARE` before its own INSERT or UPDATE. No path takes an edge row and then waits for a declaration row. | Prevents a deadlock between the write path and boot, and a version race between boots. |

### Internal-Only Edge Types
----
RID: `req-grid-edge-internal`

Status: `Implemented`

Some edge types are bookkeeping that one subsystem writes about its own work: which job produced a batch, which collector a job ran for, which schedule fired and what the fire started. Nobody else has a reason to write them, and a generic write of one could break a rule the owning subsystem holds (at most one job holds an `imported` claim to a batch, `req-grid-edge-produced-batch-claims`). Such a type is declared **internal-only**, the edge counterpart of an `INTERNAL_ONLY` node type (`req-grid-entity-internal`).

#### Status Details
Implemented (Issue# 948 - tap, ruled 2026-10-04). The declaration is `internal_only` on the edge definition (`edge-definition.schema.json`), registered in `tap_grid/constraints.py` (`register_edge_internal_only`, read by `is_internal_edge_type`) from a plugin's `edge_types` list or manifest entry, and by `tap_grid/core_edges.py` for core types. The gate is `tap_grid/services/_impl.py::_refuse_internal_edge_type`, called on `create_edge` and on `patch_edge` / `replace_edge` / `delete_edge` after the edge is loaded. The trusted-internal path is `_create_edge_internal` and `_replace_edge_internal` in `tap_grid/services/__init__.py`. Tests: `tap_grid/tests/test_edge_internal.py`.

#### Implementation
Four types are internal-only: `PRODUCED_BATCH` (core, written by the claims path in `tap_cares/tasks.py`), and tap_cares' `HAS_COLLECTION_JOB` (`run_collection`), `HAS_FIRED` and `TRIGGERED_JOB` (the scheduler). `SCHEDULED_TARGET` is not: a schedule and its target are authored in GRIFT.

The generic edge verbs refuse an internal-only type with `ServiceUnsupportedOperationError`, the error the node gate raises. GRIFT import writes through those verbs, so an import carrying one fails its batch. The trusted-internal path is the same pipeline with the gate lifted: the same validation, provenance and batch, behind the same bypass the node path uses, which `write_batch` grants a program actor only. GRIFT export leaves internal-only edges out and records each in its skip ledger, as it does internal-only nodes.

Deleting a node ends every edge attached to it by one bulk update, not through the edge verbs, so an internal-only edge still ends with its endpoint: deleting a `Schedule` ends its `HAS_FIRED` edges. Purge is not refused either, as for nodes (`req-grid-service-purge-5`): it is a deliberate, DEBUG-only hard delete, not a generic write.

As for nodes, this is a tripwire against accidental writes, not a wall against in-process code, which can call the `_`-prefixed path. The boundary that matters is the network one, where neither the generic verbs nor GRIFT reach these types.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-edge-internal-1 | Declared On The Edge Definition | Implemented | An edge definition may carry `internal_only: true`; the default is false. The flag is read from a plugin's `edge_types` list and from its manifest, and a core type registers it in code. | `tap_grid/constraints.py::register_edge_internal_only`, `::is_internal_edge_type`. `tap_grid/tests/test_edge_internal.py::TestTheDeclaration`. |
| req-grid-edge-internal-2 | The Four Bookkeeping Types | Implemented | `PRODUCED_BATCH`, `HAS_COLLECTION_JOB`, `HAS_FIRED` and `TRIGGERED_JOB` are internal-only; `SCHEDULED_TARGET` is not. | Ruled 2026-10-04. `tap_grid/tests/test_edge_internal.py::TestTheDeclaration`. |
| req-grid-edge-internal-3 | Generic Verbs Refuse | Implemented | `create_edge`, `patch_edge`, `replace_edge` and `delete_edge` refuse an internal-only type with `ServiceUnsupportedOperationError` and write nothing. | `tap_grid/tests/test_edge_internal.py::TestTheGenericVerbsRefuse`. |
| req-grid-edge-internal-4 | GRIFT Import Refuses | Implemented | A GRIFT import carrying an edge of an internal-only type fails its batch with nothing written. | It writes through the generic verbs. `tap_grid/tests/test_edge_internal.py::TestGriftRefuses`. |
| req-grid-edge-internal-5 | A Trusted-Internal Path | Implemented | `_create_edge_internal` and `_replace_edge_internal` write an internal-only type through the full pipeline minus the gate, for a program actor only. | The node bypass, reused. `tap_grid/tests/test_edge_internal.py::TestTheTrustedInternalPath`. |
| req-grid-edge-internal-6 | Export Leaves Them Out | Implemented | GRIFT export does not emit an internal-only edge and records it in the skip ledger as `internal_only_entity_type`. | `tap_grid/grift/exporter.py`. `tap_grid/tests/test_edge_internal.py::TestExportLeavesThemOut`. |
| req-grid-edge-internal-7 | They End With Their Endpoint | Implemented | Deleting an endpoint node ends its internal-only edges as it ends any other edge. | `tap_grid/tests/test_edge_internal.py::TestTheyEndWithTheirEndpoint`. |


### Per-Type Validation In The Write
----
RID: `req-grid-edge-type-validation`

Status: `Backlog`

An edge type cannot today refuse a write that breaks a rule of its own. The pipeline checks endpoint
type permission (`req-grid-edge-constraints`) and the property schema (`req-grid-edge-properties`),
and nothing else: a type's `sources` and `targets` grant and never refuse on their own, and there is
no rule for how many edges of a type a node may have, no cycle rule, and no place to compare a
property with a field of an endpoint. A rule like that can only be kept by a subsystem that is the
type's sole writer, which is what internal-only types are for (`req-grid-edge-internal`). An
ordinary edge, written in anyone's batch, has no such keeper.

The need, recorded for design later (ruled 2026-11-17, Issue# 1237 - tap): an edge type registers a
check that the pipeline calls for `create_edge` and `replace_edge`, after the endpoint rows are
locked and inside the write's transaction, with the endpoints and the proposed properties; a refusal
is an ordinary validation error and rolls the batch back.

**First consumer.** The file store's `FILE_CONTENTS` (`specs/spec-tap-file-store.md`,
`req-tap-files-format-record`): an ordinary edge plugins write in their own batch, which should be
refused from anything but a `tap_file`, when a second one leaves the same file, and when its `sha256`
property differs from the file's current digest. Until this exists those three are detected by the
file store's check rather than prevented.

### Compound Edges
----
RID: `req-grid-edge-compound`

Status: `Implemented`

A **compound edge** records a fact one binary edge cannot carry: a sender, a thing in the middle with an identity of its own, and a receiver. It is stored as a **middle node** plus ordinary binary edges, never as one edge with several ends, so `req-grid-edge-nono` and every other edge rule hold unchanged. Each kind of compound edge has its own middle-node type, owned by the plugin that owns the concept, and the middle-node model says that it is one with a `COMPOUND_EDGE` declaration. Core contributes the declaration, its checks, the retire rule in the delete walk and the viz runtime that draws it (`tap_viz/specs/spec-viz-compound-edge.md`); it adds no base type.

#### Status Details
Promoted from the proposed shape recorded here on 2026-10-13 (PR# 1021 - tap), with every open decision ruled by the maintainer on Issue# 1261 - tap. This is the core half. The first two kinds adopt the declaration in their own plugin PRs: computing_core's `application_flow` (its proposed "deleted with either end" rule, in computing_core's own spec, is this requirement's `-5`) and aws_core's Inspector network-reachability finding (aws-core-tap#261), whose destination will be the network interface and whose source a closed list of gateway types. The issue closes when one of them is written by its plugin and drawn.

#### The problem
An edge joins two nodes, and an edge may not join an edge (`req-grid-edge-nono`). The grid records *where things are and how they are placed* (an ALB resides in a subnet, a role trusts an account). Some facts are not that: they involve a sender, a thing that happens, and a receiver. A backup process sends data to a vault; a customer's computer opens a TCP session to a load balancer; a scanner finds a port reachable from the internet. A single binary edge cannot carry the thing in the middle: it has no identity of its own, nothing else can attach to it, and it cannot sit above or below another such fact.

#### Implementation
**The shape.** A compound edge is a middle node and up to four roles of ordinary edge:

| Role | Direction | Count | Retires the middle node? |
| --- | --- | --- | --- |
| `source` | sender → middle node. The sender is always the **initiator**, as for any edge. | required | when `retires_with` names it |
| `destination` | middle node → receiver | required | when `retires_with` names it |
| `carrier` | middle node → the compound edge one level down that carries it | optional | never (undecided, below) |
| `path` | middle node → a component the traffic passes through | optional | never: a reference |

Because the middle is a node it has its own identity, fields and dimensions, and other nodes and edges can attach to it (a region can contain it; a finding's severity is a field on it). Its required fields are its kind's own. Data that flows from destination to source (a pull) is a property of the kind, never a `_FROM` on a role edge.

**The declaration** sits on the middle-node model, beside `CONTAINMENT_EDGES`, and defaults to `None`:

```python
COMPOUND_EDGE: ClassVar[dict[str, Any] | None] = {
    "source": "REACHABILITY_SOURCE__aws_core",
    "destination": "REACHABILITY_DESTINATION__aws_core",
    "carrier": None,
    "path": "TRAVERSES_COMPONENT__aws_core",
    "retires_with": ("source", "destination"),
}
```

It is a dict literal so the author-time reader (`tap.edge_declarations`) can read it without importing the model. One parser, `tap_grid.compound_edges.parse_compound_edge`, checks it at class creation and at every read, so a declaration set any other way (a test's monkeypatch) meets the same rules: exactly the keys above; `source`, `destination` and `retires_with` present; each role an edge-type slug, or `None` for the two optional ones; `retires_with` a list of distinct ends. A role edge may not also be one of the model's `CONTAINMENT_EDGES`: a contained cascade from the middle node must never retire its receiver, a lower layer or a component.

**Role edge names: the one official exception to `<ACTION>_<OBJECT>`.** The middle node carries the action, so its edges name roles, following the precedent computing_core set with `APPLICATION_FLOW_SOURCE` and `APPLICATION_FLOW_DESTINATION`: `<KIND>_SOURCE`, `<KIND>_DESTINATION` and `<KIND>_CARRIER`, one kind and one owning plugin for all three. The path role is always named `TRAVERSES_COMPONENT`, which is a real `<ACTION>_<OBJECT>`. The parser refuses any other name, so the exception exists only for the role edges of a declared compound edge (`tap_grid/skills/add-edge/SKILL.md`; `req-tap-plugin-edge-naming-5`). These names already pass the structural naming check.

**Role edges resolve and reach the middle node.** `COMPOUND_EDGE` is one of the declaration attributes the boot check `tap_grid.E004` and `validate_plugin`'s `edge-declarations` check resolve (`req-grid-service-delete-cascade-17`). The boot check `tap_grid.E006` adds what resolution cannot see: under the permission union (`req-grid-edge-constraints`) each role edge must be writable onto the middle node, admitted at the middle node's end by the edge definition (listed or open) or by the middle model's own `INBOUND_EDGES` / `OUTBOUND_EDGES`, and the middle node must not block that direction outright.

**Retirement.** When a declared end retires, the middle node retires too, whether the end went by a plain `delete_node` (the default `cascade="none"`, which every GRIFT delete and reconcile retirement also rides) or by a contained cascade. It is built into the delete walk itself (`_discover_closure` and `_closure_under_locks` in `tap_grid/services/_impl.py`), not added beside it: the middle node is discovered in the same breadth-first pass as contained children, counted against the same `TAP_CASCADE_MAX_CLOSURE`, locked in the same global order (`req-grid-service-delete-cascade-19`), re-discovered under the locks (`-6`, `-7`), and retired through the same pipeline, with the same records: reason `cascaded`, `consequence_of` the end that took it, `cascade_root` and `root_reason`, plus `compound_end` (`source` or `destination`) saying which end. Its own edges end with it, recorded as the walk records any edge. A middle node reachable from both ends of one walk is retired once. A plain delete that retires no middle node keeps its pre-existing records exactly. Which ends retire is per kind: `retires_with` may name both ends, one, or none (a kind whose middle node should outlive an end).

**What never retires anything.** A path edge and a carrier edge are references in both directions: deleting a component or a lower layer ends the edge and leaves the middle node; deleting the middle node ends its edges and leaves its ends, components and lower layers. An end that `retires_with` does not name behaves the same way. The rule is read only through the declared role edge and only onto the declared middle type, so an open-ended role edge that points at some other type never retires it.

**The closure read shows it.** `contained_closure` (and its locked form) is the delete walk's own discovery offered as a read, so what a delete takes with it is derived once (`req-grid-service-delete-cascade-6`). It includes the middle nodes by default; `compound_dependents=False` asks for containment alone. A full plan before apply remains `req-grid-service-delete-cascade-plan` (Backlog).

**Reconcile leaves middle nodes out of its contradiction check.** A candidate is refused as contradicted when its contained closure holds a node the same run observed live (`req-grid-reconcile-candidates-6`, `req-grid-reconcile-verb-9`). Both checks read the closure with `compound_dependents=False`. A middle node is a consequence of its end retiring, not something the end contains, and it is usually observed by a different source on a different clock (an Inspector finding can be twelve hours old when the EC2 listing that dropped its interface is fresh), so it is not evidence against the end's retirement. The cascade that follows still retires it, with reason `cascaded`.

**History stays on.** A middle node is an ordinary `BaseModel` and keeps its history like any other (`req-grid-history-optout` is the type owner's choice, and nothing here makes it). A kind that is re-observed on a schedule records its source's own observation times as typed fields of its own; the general convention for observation time belongs to the time-and-observation work (Issue# 886 - tap), not to compound edges.

**Gone versus not seen.** Only a real retirement of an end retires a middle node. An end that a run merely did not see is not retired unless reconciliation authority retires it (`req-grid-reconcile-verb-2`), and then through this same walk. Whether a middle node is a standing fact or a dated observation is the kind's to say: a reachability finding is a dated observation of a standing, falsifiable condition, keyed by its finding id and re-observed by upsert.

**Drawn as one arrow.** `tap_viz/static/tap_viz/js/runtime/compound-edge.js` hides the middle node and its role edges and draws one synthetic arrow from sender to receiver, expandable on tap (`req-viz-compound-edge`). The graph panel reads the role edges from the declaration through the display lane (`req-viz-system-display-hints-11`), so no layout restates them.

#### Development
**Still undecided, deliberately.** A **compound stack** is a set of compound edges linked vertically, each riding on the one below (an application exchange over a TCP session over IP traffic). The maintainer's inclination is that deleting a lower compound edge retires the ones above it and deleting an upper one leaves the lower alone, and that a stack's closure is bounded by the cascade cap. Until that is ruled, a carrier edge retires nothing and `retires_with` refuses to name it. Also undecided: whether deleting a role edge by itself (not its end) should retire the middle node; today it ends that edge only. Whether computing_core's `host`, `ip_address`, `port`, `network_interface` and `tcp_connection` are the lower layers of a stack was asked by Issue# 1261 - tap and answered for the first kind only: a reachability is a possibility, not a session, so it has no lower layer, and those types need natural keys before anything can ride on them.

**Plugins mint compound edges, not flow edges.** A plugin does not mint an ad hoc edge to stand for a flow or an action. An arrow that needs one is a compound edge, declared as above in the plugin that owns the concept; if a build seems to need something else, stop and bring it to the maintainer.

**The name.** "Compound edge" was chosen by the maintainer over the alternatives considered: *flow edge* (misleading: the middle is a node, and ArchiMate already uses "Flow" for a plain edge), *intermediate node* (Neo4j's term), *association* (UML, PROV-O), *activity* (PROV-O, OCSF) and *reified relation* (W3C). It was also called *hyperedge*, which sounds cool, and was set aside: a hyperedge is one edge with many ends, and the grid does not store that; the plain name says what is stored. Collisions checked (searched 2026-10-13, secondary sources for the first two):

- **Cytoscape.js "compound nodes"** mean nesting. TAP's nested projection deliberately does not use them (`spec-viz-nested-projection.md`, `req-viz-nested-projection-bounded-layer-1`, "No Compound Parents"). A compound edge is a grid concept and has nothing to do with Cytoscape compound parents.
- **Graphviz** `compound=true` lets an edge attach to a cluster (`lhead`, `ltail`). Unrelated.
- **Same meaning:** a patent family titled "Representing compound relationships in a graph database" (US 9,378,303; EP 3144826) uses "compound" for an n-ary relationship held by a hub node. Read as search snippets only; the assignee, claims and status were not checked, and this is not a legal view.
- No standard graph-theory meaning of "compound edge" was found.

**Prior art for the shape.** The reified-relation idea is old and common; these were read as summaries, not as full specifications, except where marked.

- STIX 2.1 `network-traffic` (the OASIS TC JSON schema, read for Issue# 1261 - tap): `src_ref`, `dst_ref`, `protocols`, and `encapsulates_refs` / `encapsulated_by_ref` for layering — a middle object with a source, a destination and a vertical link, which is this shape's source, destination and carrier.
- OCSF Network Activity (class 4001): `src_endpoint` is "the initiator", which is why the source role is always the initiator.
- W3C Note, [Defining N-ary Relations on the Semantic Web](https://www.w3.org/TR/swbp-n-aryRelations/) (2006): the relation among several individuals becomes an individual.
- Neo4j GraphAcademy, [Intermediate Nodes](https://graphacademy.neo4j.com/courses/modeling-fundamentals/8-adding-intermediate-nodes/1-intermediate-nodes): a hyperedge "is impossible in Neo4j", so a node stands in the middle.
- [TypeDB](https://typedb.com/docs/use-cases/hypergraph/index.md): relations with typed role players as n-ary hyperedges (vendor material).
- W3C [PROV-O](https://www.w3.org/blog/2012/the-prov-ontology-an-update): an Activity that `used` inputs, `wasGeneratedBy` outputs and `wasAssociatedWith` an agent.
- [OpenLineage](https://apxml.com/courses/data-governance-quality-observability-production/chapter-4-data-lineage-metadata-management/openlineage-standard): a Job (definition) and a Run (one execution) between input and output datasets.
- IPFIX flow (a set of packets sharing properties at an observation point; early [draft wording](https://potaroo.net/ietf/all-ids/draft-ietf-ipfix-data-00.txt), RFC 7011 itself not read).
- UML association classes and ORM objectification, where Halpin cautions the move needs judgement ([Objectification of Relationships](https://www.academia.edu/122927300/Objectification_of_Relationships)).

**Related.** The edge types whose ambiguity prompted this are being split into specific ones: unified-systems-com/aws-core-tap#93 (`ROUTES_TRAFFIC`) and unified-systems-com/aws-core-tap#92 (`WRITES_LOGS`). Those cover structural facts; compound edges are for the flows that remain.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-edge-compound-1 | A middle-node type per kind | Implemented | A compound edge's middle node is a type of its own kind, owned by the plugin that owns the concept, and is marked by `COMPOUND_EDGE` on its model; `BaseModel.COMPOUND_EDGE` defaults to `None` and core defines no compound-edge base type. | `tap_grid/tests/test_compound_edge.py::TestDeclaration` |
| req-grid-edge-compound-2 | The declaration is checked | Implemented | One parser checks every `COMPOUND_EDGE`, at class creation and at every read: known keys only; `source`, `destination` and `retires_with` present; slugs for the roles; `retires_with` a list of distinct ends; and, at class creation, no role edge among the model's `CONTAINMENT_EDGES`. A malformed declaration is `ImproperlyConfigured`. | `TestDeclaration` |
| req-grid-edge-compound-3 | Role edges resolve and reach the middle node | Implemented | Every role edge resolves (`tap_grid.E004`, and `validate_plugin`'s static reader), and every role edge is writable onto the middle node under the permission union, or the stack refuses to boot with `tap_grid.E006`, which also reports a declaration that no longer parses. | `TestRoleEdgesResolve` |
| req-grid-edge-compound-4 | Role names are the official exception | Implemented | The source, destination and carrier role edges are named `<KIND>_SOURCE`, `<KIND>_DESTINATION` and `<KIND>_CARRIER` for one kind and one owning plugin; the path role edge is named `TRAVERSES_COMPONENT`; the source is the initiator; any other name is refused by the parser. | `TestDeclaration`; `req-tap-plugin-edge-naming-5` |
| req-grid-edge-compound-5 | The middle node retires with a declared end | Implemented | When an end that `retires_with` names retires, by a plain delete or a contained cascade, its middle nodes retire in the same transaction, inside the walk's cap, lock order and closure-under-locks, each recorded with reason `cascaded`, `consequence_of` the end, the root, the root's reason and `compound_end`; a middle node reached twice retires once; over the cap the delete is refused whole; a plain delete that retires no middle node records exactly what it did before. | `TestRetireWithAnEnd`; cascade corpus family `compound` |
| req-grid-edge-compound-6 | The closure read shows the middle nodes | Implemented | `contained_closure` and `contained_closure_locked` return the middle nodes a delete from the target would retire, by default, from the delete walk's own discovery; `compound_dependents=False` returns containment alone. | `TestClosureAndReconcile` |
| req-grid-edge-compound-7 | Reconcile's contradiction check leaves middle nodes out | Implemented | Candidate derivation and the reconcile verb's apply fence read the closure with `compound_dependents=False`: a middle node observed by the run, or written after the candidate record, never contradicts its end's retirement; the cascade still retires it. | `TestClosureAndReconcile` |
| req-grid-edge-compound-8 | Path and carrier edges retire nothing | Implemented | Deleting a path component or a lower layer ends that edge and leaves the middle node live; deleting the middle node ends its edges and leaves its ends, components and lower layers live. | `TestRetireWithAnEnd` |


## Status Vocabulary

| Status States |  |
| --- | --- |
| Proposed |  |
| Approved for Development | Requirement is accepted and ready to be implemented |
| In Development |  |
| Implemented |  |
| Verified |  |
| Refactoring |  |
| Deprecating |  |
| Deprecated | Not part of the current architecture and should not be implemented |

## RID Format

`req-<application>-<specification>-<feature>-<sub-feature>`

## Requirements Format

`RID: \`...\``
`Status: \`...\``

| Sub-Sections | (as needed) |
| --- | --- |
| Status Details |  |
| Implementation |  |
| Development |  |
| Acceptance Criteria |  |
| Future |  |
