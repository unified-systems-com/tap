# Grid Node Specification

## Philosophy

Nodes are the typed participants of the grid. Each node type is a concrete `BaseModel` subclass that pairs a type-specific table with a row on the entity spine. The `BaseModel` pattern provides the machinery that makes a plain Django model a first-class graph citizen — spine attachment, type registration, constraint declaration, and dimension defaults — without requiring plugin authors to know the internals.

## Goals

|    |               |                                                                                                  |
| :---: | ---        | ---                                                                                              |
| 1. | Typed         | Nodes declare a type slug (`ENTITY_TYPE`) that identifies their role in the graph               |
| 2. | Extensible    | Adding a new node type requires only a `BaseModel` subclass; no framework changes are needed    |
| 3. | First-Class   | Nodes are entities: each node instance has a backing `Entity` row on the spine                  |


## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-grid-node-model | [Node Model Declaration](#node-model-declaration) | Implemented | `BaseModel` provides the abstract pattern all node types inherit |
| req-grid-node-display | [Node Display Name](#node-display-name) | Implemented | `get_display_name()` produces the label stored on the backing Entity at creation time |
| req-grid-node-service | [Node Service Layer](#node-service-layer) | Deprecated | Retired (Issue# 957 - tap): `create_entity()`, `update_entity()` and `delete_entity()` wrote the spine outside the write pipeline and were removed; node writes go through `create_node`, `patch_node`, `replace_node` and `delete_node` |
| req-grid-node-constraints | [Node Constraint Declaration](#node-constraint-declaration) | Implemented | `OUTBOUND_EDGES` / `INBOUND_EDGES` declared on node types; registered at class-definition time |
| req-grid-node-observation | [Field Observation Semantics](#field-observation-semantics) | Approved for Development | `null` = unobserved, concrete-empty = observed-empty, declared per-field via `x-tap-absence`; FLIP distinguishes known vs unknown unknown. Phase 2 (Codd's not-applicable, via extended FLIP) reserved |
| req-grid-node-reserved-prefix | [Reserved Field Prefix `tap_`](#reserved-field-prefix-tap_) | Proposed | Both directions: a `tap_` field on a grid model is allowed only as a field a core mixin supplies, unchanged, and a new field core contributes to plugin-extensible models must be `tap_`-prefixed; one checker, at boot (`tap_grid.E008`) and in `validate_plugin` (owner ruling 2026-12-18, Q238b; owner's spec review item 4) |
| req-grid-node-naming | [Naming Conventions For Grid Models](#naming-conventions-for-grid-models) | Proposed | One table for class, type and table, reverse relation, plugin data, new and existing shared fields, queries and display; no blanket rename |


## Explanation

Nodes in the grid are typed objects. Concretely, a node is any instance of a concrete `BaseModel` subclass — `Concept`, `Precept`, `Dimension`, `Character`, etc. The `BaseModel` pattern ensures:

1. Every node instance has a corresponding `Entity` row on the spine (the canonical reference).
2. Every node type declares an `ENTITY_TYPE` slug, registered in the model registry at class-definition time.
3. Node creation is atomic with Entity creation — no partial state enters the graph.
4. Edge constraints are declared on the node type and enforced at the service layer when edges are created.

Nodes are distinct from edges (which model relationships between nodes) and from `Entity` (the spine record that backs them). The entity spec (`spec-grid-entity.md`) covers Entity-centric concerns: spine structure, type declaration, auto-creation machinery, and resolution. This spec covers node-centric concerns: the `BaseModel` pattern itself, how a new node type is declared, the display name convention, and the service API for node instances.


### Node Model Declaration
----
RID: `req-grid-node-model`

Status: `Implemented`

`BaseModel` is the abstract Django model that every node type inherits from. It provides the common fields, the spine attachment machinery, and the class-definition hooks that register the type in the model registry and constraint system.

#### Status Details
Implemented in `tap_grid/models.py` as `class BaseModel(models.Model)`. Retroactively specified here.

#### Implementation
**Fields inherited by every node type:**

| Field | Type | Notes |
| --- | --- | --- |
| `entity` | OneToOneField → Entity, CASCADE | The backing spine record. Auto-created on first save if not set. |
| `flip_map` | JSONField(default=dict) | FLIP: which batch last set each provenance-tracked field (`req-grid-flip-map-3`). |
| `spine_deleted_at`, `spine_dimensions` | DateTimeField / JSONField, not editable | Copies of `Entity.deleted_at` and `Entity.dimensions`, kept by database triggers (`req-grid-entity-spine-copies`). |

The typed row carries no batch id. The batch that last changed a row and the latest batch that wrote or re-observed it are the spine pointers `Entity.last_changed_batch_id` and `Entity.last_observed_batch_id` (`req-grid-entity-batch-pointers`), and each history row names the batch that produced it in its own `batch_id` column (`HistoricalBatchRecord`, `tap_grid/history.py`). The typed `batch_id` this table used to list was removed with the base-model release (Issue# 1288 - tap; spine version 2).

`originating_grid_id`, `created_at`, and `updated_at` live on `Entity` — the authoritative source of record. `BaseModel.save()` touches `entity.updated_at` on every typed-model save so the Entity timestamp stays current.

`BaseModel.Meta` sets `abstract = True` — no `tap_basemodel` table is created.

**`__init_subclass__` hooks** (fire at class-definition time, before any request):

| Hook | Effect |
| --- | --- |
| Model registry | If the subclass declares `ENTITY_TYPE` in its own `__dict__`, calls `register_entity_type()` in `tap_grid/registry.py`. Abstract subclasses that omit `ENTITY_TYPE` are skipped. |
| Constraint registration | If the subclass declares `OUTBOUND_EDGES` or `INBOUND_EDGES`, calls `register_constraints()` in `tap_grid/constraints.py`. |
| FLIP config | Calls `get_model_flip_config()` to cache the subclass's FLIP configuration at class-definition time. |
| Table-classification guard | Rejects any `GRID_TABLE_ROLE` declaration in the subclass body with `ImproperlyConfigured` — grid-table classification is inherited from `BaseModel` (`"domain"`), never declared by a subclass; spine is core-only. See `req-grid-table-classification.sec` (spec-grid-security.md). |

**Grid table classification (`GRID_TABLE_ROLE`)** — `BaseModel` carries `GRID_TABLE_ROLE =
"domain"`, inherited by every concrete subclass: being a BaseModel IS being a grid domain
table, and the security consumers (ORM read backstop, search-role DB grant) derive their
table sets from this classification. A subclass — core or plugin — MUST NOT declare
`GRID_TABLE_ROLE` in its own body; the `__init_subclass__` guard fails the class at import.
The full contract, including the core-only `"spine"` value and the fail-closed derivation
rules, is owned by `req-grid-table-classification.sec` in `spec-grid-security.md`.

A minimal concrete node type declaration:

```python
class Concept(BaseModel):
    ENTITY_TYPE: ClassVar[str] = "concept"
    summary = models.TextField(blank=True, default="")

    class Meta(BaseModel.Meta):
        db_table = "core_examples_concept"
```

Creating an instance auto-creates the backing Entity:

```python
concept = Concept.objects.create(summary="Separation of Concerns")
# concept.entity is now a persisted Entity row with entity_type="concept"
```

#### Development

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-node-model-1 | BaseModel Is Abstract | Implemented | `BaseModel` sets `Meta.abstract = True`; no `tap_basemodel` table exists in the schema. | |
| req-grid-node-model-2 | Common Fields Present | Implemented | Every concrete `BaseModel` subclass inherits `entity`, `flip_map`, `spine_deleted_at` and `spine_dimensions`, and no typed `batch_id`. Timestamps, grid ID and the batch pointers live on the backing Entity. | Originally `entity` and `batch_id`; the typed `batch_id` was removed with the base-model release (Issue# 1288 - tap), and its question is answered by the spine pointers and the history row's `batch_id`. |
| req-grid-node-model-3 | Registry Hook | Implemented | `__init_subclass__` registers the subclass in `_ENTITY_MODEL_REGISTRY` when `ENTITY_TYPE` is declared in the subclass's own `__dict__`. Abstract subclasses that omit `ENTITY_TYPE` are not registered. | |
| req-grid-node-model-4 | Constraint Hook | Implemented | `__init_subclass__` calls `register_constraints()` when `OUTBOUND_EDGES` or `INBOUND_EDGES` is present on the subclass. | |
| req-grid-node-model-5 | FLIP Hook | Implemented | `__init_subclass__` calls `get_model_flip_config()` to cache FLIP config for the subclass at class-definition time. | |

#### Future
Consider a Django system check that validates all registered `ENTITY_TYPE` values against the `EntityType` table at startup to surface misconfigured plugins early or a more clever way to automagically assign names that won't risk namespace pollution.  
Settled by the base-model release (Issue# 1288 - tap): the typed `batch_id` left the typed row, the batches that last changed and last observed a row moved to `Entity` (`last_changed_batch_id`, `last_observed_batch_id`), and the history row keeps its own `batch_id`. FLIP's per-field provenance stays in `flip_map` on the typed row.


### Node Display Name
----
RID: `req-grid-node-display`

Status: `Implemented`

`BaseModel` is the source of truth for a node's display name; `Entity.name` is a subordinate materialized projection that the framework keeps current on every model save. The projection exists because spine-level queries (search, gryphon, badge counts, edge envelopes) need a name that's reachable without resolving the typed model — but the value is always derived from the typed model, never authored directly on the spine.

#### Source-Of-Truth Contract

- The typed `BaseModel` subclass owns the name. The canonical accessor is `BaseModel.get_name()`, which subclasses override to project from whichever field(s) make sense (typically `self.name`).
- `Entity.name` is a materialized projection of `get_name()` for cross-type query efficiency. It is read by anything that walks the spine; it is **not** a separate authority.
- Outside of (a) the create path, (b) the per-save sync described below, and (c) the GRIFT importer's envelope-driven spine sync (see [spec-grid-import-grift.md](spec-grid-import-grift.md) `req-grid-import-grift-batch` "Spine Sync For Replaced Entities"), nothing should write to `Entity.name`. Direct writes will be silently overwritten on the next `BaseModel.save()`.

This is a deliberate sub-service-layer construct: the service layer (`patch_node`, `replace_node`, `create_node`) keeps its "model fields only" contract, and the spine projection follows automatically from the model write. Callers do not need to remember to call a `sync_display_name()` helper, and there is no escape hatch by which model and spine can diverge through normal save paths.

**A projection must never be written from an unset source.** The sync is unconditional: whatever `get_name()` returns *wins*, including `""`. So a creator that sets `Entity.name` directly and then saves the typed model without giving the model a name has not set a name — it has scheduled its own erasure, one statement later, silently. This is the shape that produced `req-grid-service-batch-metadata-7`: `_ensure_batch` created the Entity with a name, created the `Batch` without one, and the sync blanked the Entity. The rule that follows: set the name on the **typed model**, and let the projection carry it to the spine. A creation path that writes `Entity.name` and the model's name field from two different values, or from only one of them, is a defect even though both fields are populated afterwards — presence is not correctness.

#### Implementation
`BaseModel` defines:

```python
def get_name(self) -> str:
    """Return the name for the auto-created Entity.

    Defaults to empty string. Subclasses may override to project a
    meaningful label without requiring callers to set it explicitly.
    The returned value is stored as Entity.name (a materialized projection
    for cross-type query efficiency).
    """
    return ""
```

`BaseModel.save()` writes the projection on **both** code paths:

1. **Create path** — when `entity_id` is None, `Entity.objects.create(name=self.get_name(), ...)` materializes the spine projection alongside the auto-created Entity row.
2. **Update path** — when `entity_id` is already set, after `super().save(...)` returns, the same `.update()` call that bumps `Entity.updated_at` and `Entity.version` also re-materializes `name` whenever `self.entity.name != self.get_name()`. The projection cannot drift past a single save.

The default `get_name()` returns an empty string. Subclasses override it to produce a meaningful label from their own fields:

```python
class Concept(BaseModel):
    def get_name(self) -> str:
        return self.summary[:80] if self.summary else ""
```

`Edge` overrides `get_name()` to produce a structural label: `"{from_entity_id} --[{edge_type}]--> {to_entity_id}"`.

#### History And Signal Behavior

The per-save spine sync uses `Entity.objects.filter(pk=self.entity_id).update(**spine_updates)` — a Django ORM `.update()` query, **not** `entity.save()`. This has two relevant properties for the history subsystem:

- `Entity` is `models.Model` (not `BaseModel`) and has no `HistoricalRecords` declaration. There is no per-Entity history table, so there is no Entity-side history record to write under any code path.
- Even hypothetically, `.update()` bypasses Django pre/post-save signals entirely, so a `simple_history` `post_save` hook would not fire. Belt-and-suspenders.

Net effect: every `BaseModel.save()` writes exactly one history row (on the typed model's history table, via `simple_history`'s `post_save` on the model itself) and zero on the spine. The spine sync is a pure projection refresh and is invisible to history consumers.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-node-display-1 | Default Returns Empty String | Implemented | `BaseModel.get_name()` returns `""` by default. | |
| req-grid-node-display-2 | Stored On Create | Implemented | `BaseModel.save()` passes `get_name()` to `Entity.objects.create()` on the create path. | |
| req-grid-node-display-3 | Subclass Override | Implemented | Subclasses may override `get_name()` to project a meaningful label without requiring callers to set it. | `Edge`, `Finding`, `Concept`, etc. |
| req-grid-node-display-4 | Synced On Save | Implemented | `BaseModel.save()` re-materializes `Entity.name` from `get_name()` whenever it has drifted. Folded into the existing `updated_at`/`version` `.update()`; no extra round trip. | Drift can only persist for the duration of one save. |
| req-grid-node-display-5 | No Entity History Side-Effect | Implemented | The spine sync is a `.update()` query that bypasses signals, and `Entity` has no `HistoricalRecords`. No history row is written for the Entity row when the projection refreshes. | History rows continue to be written on the typed model's history table (one per save). |
| req-grid-node-display-6 | Source-Of-Truth Direction | Implemented | `BaseModel` writes flow into `Entity.name`; the reverse direction is not supported by normal write paths and direct writes to `Entity.name` are overwritten on the next model save. | The GRIFT importer's spine-sync post-pass is the documented exception, scoped to envelope-declared values during import. |


### Node Service Layer
----
RID: `req-grid-node-service`

Status: `Deprecated`

#### Status Details
Deprecated (Issue# 957 - tap, ruled 2026-10-04). `create_entity()`, `update_entity()` and `delete_entity()` were Entity-level helpers that wrote the spine directly. They passed the `grid.write` / `grid.delete` gate, then skipped the write pipeline: no batch, no provenance event, no history, no tombstone, and none of the per-type gates. `delete_entity()` was a hard delete that cascaded to the typed row, every attached edge and, for a batch, its events. They were reachable from the REST API and from nothing else in production, and they were removed with it.

Node writes go through the pipeline verbs: `create_node`, `patch_node`, `replace_node` and `delete_node` (`spec-grid-service-*`). A batch's own spine row is the batch subsystem's (`tap_grid/batch.py`). Rebuilding the guard so a gated helper can no longer write past the pipeline is Issue# 959 - tap.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-node-service-1 | create_entity Creates Spine Record | Deprecated | `create_entity()` creates and returns an `Entity` with the given `entity_type` and optional `display_name`. | Removed, Issue# 957 - tap. |
| req-grid-node-service-2 | update_entity Uses update_fields | Deprecated | `update_entity()` calls `entity.save(update_fields=[...] + ["updated_at"])` to avoid clobbering unrelated fields. | Removed, Issue# 957 - tap. |
| req-grid-node-service-3 | delete_entity Cascades | Deprecated | `delete_entity()` deletes the Entity; the DB cascade removes the domain model row and all referencing edges. | Removed, Issue# 957 - tap: a hard delete outside the pipeline. |


### Node Constraint Declaration
----
RID: `req-grid-node-constraints`

Status: `Implemented`

Node types declare their edge participation rules via `OUTBOUND_EDGES` and `INBOUND_EDGES` class variables. These declarations are registered at class-definition time and consumed by the edge constraint validation system. The full validation semantics — Permission Union, explicit blocks, and edge-type constraints — live in `spec-grid-edge.md` under `req-grid-edge-constraints`.

#### Status Details
Implemented in `tap_grid/models.py` (`BaseModel.__init_subclass__`) and `tap_grid/constraints.py` (`register_constraints()`). Retroactively specified here.

#### Implementation
Node types optionally declare:

```python
class Concept(BaseModel):
    OUTBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {
            "nodes": [{"type": "concept"}, {"type": "precept"}],
            "edges": [{"type": "APPLIES_TO"}],
        },
        {
            "nodes": [{"type": "concept"}],
            "edges": [{"type": "DEPENDS_ON"}],
        },
    ]
    INBOUND_EDGES: ClassVar[list[dict[str, Any]]] = [
        {
            "nodes": [{"type": "concept"}],
            "edges": [{"type": "APPLIES_TO"}, {"type": "DEPENDS_ON"}],
        },
    ]
```

Declaration rules:

| Declaration | Meaning |
| --- | --- |
| Entry with `"nodes"` key | This edge type may connect to/from only the listed node types |
| Entry without `"nodes"` key | Wildcard — this edge type may connect to/from any node type |
| `OUTBOUND_EDGES = []` | Explicit block-all — this node cannot create any outbound edges |
| `INBOUND_EDGES = []` | Explicit block-all — this node cannot receive any inbound edges |
| Attribute omitted entirely | Unconstrained — the node has not expressed a preference; edge-type constraints still apply |

`BaseModel.__init_subclass__` calls `register_constraints(entity_type, outbound, inbound)` which parses the declaration and stores it in `_NODE_REGISTRY` in `tap_grid/constraints.py`.

#### Development

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-node-constraints-1 | OUTBOUND_EDGES Registered | Implemented | When a subclass declares `OUTBOUND_EDGES`, `__init_subclass__` calls `register_constraints()` to store the parsed outbound rules in `_NODE_REGISTRY`. | |
| req-grid-node-constraints-2 | INBOUND_EDGES Registered | Implemented | When a subclass declares `INBOUND_EDGES`, `__init_subclass__` calls `register_constraints()` to store the parsed inbound rules in `_NODE_REGISTRY`. | |
| req-grid-node-constraints-3 | Empty List Is Explicit Block | Implemented | `OUTBOUND_EDGES = []` or `INBOUND_EDGES = []` registers a block-all that cannot be overridden by edge-type constraints. | |
| req-grid-node-constraints-4 | Omitted Attribute Is Unconstrained | Implemented | A node type that omits `OUTBOUND_EDGES` or `INBOUND_EDGES` has no registered constraint for that direction; the constraint system treats it as unconstrained. | |
| req-grid-node-constraints-5 | Wildcard Via Omitting Nodes Key | Implemented | Omitting `"nodes"` from an entry in `OUTBOUND_EDGES` or `INBOUND_EDGES` results in a wildcard — any node type is allowed for those edge types in that direction. | |

#### Future
Consider a management command that audits registered node constraints against the entity type registry to detect mismatched type slugs in constraint declarations at startup.


### Field Observation Semantics
----
RID: `req-grid-node-observation`

Status: `Approved for Development`

TAP is an observation graph: a node's field value records *what a source observed*, not merely *what is true*. The difference between "we never observed this," "we observed it to be empty," and "this can't apply here" is first-class information, not an implementation accident — and it must be **declared on the field**, discoverable by external readers, writers, the API, and the Gryphon traversal layer, rather than buried in a code comment that only a human reading the source can see.

This requirement is staged:

- **Phase 1 (this requirement, Approved for Development).** The stored-value taxonomy (`null` = unobserved, concrete-empty = observed-empty, value = observed), the known-vs-unknown-unknown distinction via FLIP, the declarative `x-tap-absence` field annotation, and the inbound write-intent boundary.
- **Phase 2 (reserved, deferred — see Future).** Codd's *not-applicable* third state, represented out-of-band by **extending FLIP** so provenance covers applicability rather than standing up a parallel mechanism. Declared in `x-tap-absence` now; not consumed yet.

Phase 1 introduces no new *storage* — the substrate (nullable columns, the FLIP map, the field schema) already exists. Both halves are now realized: the static half (the stored-value taxonomy) in the column, and the dynamic half (explicit-null clears a field and stamps FLIP; an omitted field touches neither) in the write pipeline via `spec-grid-service-write.md` `req-grid-service-write-observation`.

#### The Three States (Phase 1)

For a column-backed field, the stored value carries observational meaning:

| Stored value | Meaning | Example |
| --- | --- | --- |
| `null` | **Unobserved** — unknown, not-yet-seen, or not-applicable. No source has asserted a value. | A scanner sees a `network_interface` by name but never captures its hardware address → `mac_address = null`. |
| `""` (or `[]`, `{}`) | **Observed-empty** — a source looked and the value is genuinely empty. | A source confirms an interface has no description → `description = ""`. |
| a value | **Observed value** — a source captured a concrete value. | The MAC was captured → `mac_address = "00:11:22:33:44:55"`. |

Observed-empty is a **container-type** state, not a universal one. Container-like fields — strings (`""`), lists (`[]`), maps (`{}`) — carry three states (`null` / empty / value); **scalar** fields (integer, float, boolean, datetime, UUID, FK) have *no empty form* and carry two (`null` / value). Inventing an empty for a scalar — "empty int = 0", "empty bool = false" — is exactly the "null island" failure mode the convention forbids: an unobserved value is `null`, never a sentinel like `0`, `0.0`, `(0,0)`, `9999-12-31`, or `"unknown"`. The per-field `x-tap-absence.empty_is_meaningful` flag is the discriminator — it declares whether a field even *has* an observed-empty state, so consumers (and the future Gryphon `IS EMPTY` predicate) know whether to test for it. (Note: a collection's empty state is self-reporting *only when it is a column*; an empty *edge set* — zero edges of a type — is not self-reporting and is handled by dimensions/perspectives, not this convention.)

Phase 1 reads `null` as **unobserved**. It does *not* try to express Codd's *not-applicable* in the column — that distinction is deferred to Phase 2 and represented out-of-band (below), never by a second column value or an in-band sentinel. We do not adopt Codd's two-mark four-valued logic; we keep one `NULL` and recover the lost axes (responsibility now, applicability in Phase 2) through FLIP. **No shadow columns.**

**The dimensions map (unified-systems-com/tap#714).** The same three states hold per key of
`Entity.dimensions`: a missing key is unobserved (unasserted), a key whose `v` is `""` is observed
empty, and a key with a value is observed. `null` is never stored for a key: a patch that sets a key
to null removes it. On a replace the envelope is authoritative and `{}` clears the map. Each stored
value also records how it got there (`src`). The write rules are `req-grid-dimension-reference-7` in
`spec-grid-dimension.md`.

#### Declared Absence Semantics (`x-tap-absence`)

The meaning of a field's absence is **declared in the field's `FIELD_CRUD_SCHEMA` entry**, not in a code comment. Because `_build_service_schemas` copies each field's schema dict wholesale into the published `SERVICE_CRUD_SCHEMA` (create/patch/replace), the annotation is automatically available to every consumer of the registry-backed schema surface — external readers and writers, the API, and schema-driven tooling — with no extra plumbing. It is a non-validating *annotation* keyword (JSON Schema treats unknown keywords as annotations, not assertions; the `x-` prefix follows the OpenAPI extension convention), so stock validators pass it through untouched while semantic consumers read it. (Publication makes the semantics *discoverable*; acting on them in queries — Gryphon's `IS UNOBSERVED`-style predicates — is a separate, Future concern.)

```jsonc
"mac_address": {
  "type": ["string", "null"],
  "x-tap-absence": {
    "null_default": "unobserved",           // Phase 1 reading of a stored null
    "empty_is_meaningful": false,           // is "" a distinct observed-empty state here?
    "convention": "req-grid-node-observation",
    "description": "Null = no source has captured a hardware address for this interface.",
    "not_applicable": {                     // Phase 2, reserved — declared, not yet consumed
      "permitted": true,
      "means": "Interface has no hardware address by nature (e.g. loopback/virtual)."
    }
  }
}
```

- `null_default` — the Phase-1 meaning of a stored `null` for this field. Effectively always `"unobserved"` under this convention; carried explicitly so the field is self-describing to a reader who doesn't know the convention.
- `empty_is_meaningful` — whether `""`/`[]`/`{}` is a distinct observed-empty state for this field (false for `mac_address`: a MAC is captured or it isn't).
- `description` — **required** (per the standing "JSON structures require descriptions" discipline); the human/AI gloss the code comment used to carry, now structured and flowing into the published schema.
- `not_applicable` — **Phase 2, reserved.** Declares whether N/A is *permitted* for this field and what it *means*. Present so the shape is fixed and external readers see the concept; not consumed until Phase 2 (Future). `permitted: false` is the default, under which a future per-cell N/A assertion is a validation error (FHIR's "absence channel must not bypass a binding" guard).

`x-tap-absence` is the source of truth for field absence-semantics; the `# noqa: DJ001` comment degrades to a pure lint-silencer (below).

#### The FLIP Hinge — Known vs Unknown Unknown

A bare `null` cannot, by itself, distinguish *"a source looked and asserts nothing is known"* from *"nobody has looked."* FLIP supplies the missing bit at zero additional cost, because an explicit write already earns a FLIP entry while an untouched field does not (see `spec-grid-flip.md` `req-grid-flip-default`, especially the patch semantics in `req-grid-flip-default-4`):

| Stored | FLIP entry for the field path | Interpretation |
| --- | --- | --- |
| `null` | **present** | **Known unknown** — a batch/actor explicitly asserted "unobserved." Someone looked and recorded the absence. |
| `null` | **absent** | **Unknown unknown** — no batch has ever touched this field. Open-world "no assertion," not a positive record. |

By design, an explicit `null` in a write payload is a *touched* field — stamped like any other value — while an omitted field is *untouched* and leaves both the column and its FLIP entry alone. This needs no new storage; FLIP is the already-built answer to the "horrific extra column" the responsibility axis would otherwise demand. The write pipeline realizes it (`req-grid-service-write-observation`): an explicit null is preserved (where the field permits null), clears the column, and is FLIP-stamped; FLIP is scoped to the touched fields, so an omitted field keeps its prior entry (or none). Absence of a FLIP entry is an open-world non-assertion, consistent with RDF's open-world assumption — it is never read as a positive "false."

#### The Inbound Write-Intent Boundary

Although a non-string column stores only two states, the *write boundary* must distinguish inbound *intent*, and the import/write path must preserve that intent long enough to apply it. Following FHIR's model — the writer declares absence-with-intent rather than the system inferring it from the stored value — intent is captured at the boundary, never reconstructed from the value:

| Inbound intent | Action |
| --- | --- |
| Field **absent** from the payload | Leave the prior stored value untouched (no clobber); do not stamp FLIP. |
| Field present and **explicitly `null`** | Set the column to `null` (assert unobserved) **and** stamp FLIP — recording that a source asserted the absence. |
| Field present with a value or `""` | Set the column and stamp FLIP. |
| **(Phase 2)** Field asserted **not-applicable** | Stored as `null`; the N/A flavor recorded out-of-band via extended FLIP (Future). Requires `x-tap-absence.not_applicable.permitted`. |

The GRIFT/import path (`spec-grid-import-grift.md`) and serializers must not flatten `absent` into `null` (or vice versa) on ingestion — doing so erases the known-vs-unknown distinction before the rule can act. `absent-in-batch ≠ observed-null`. Capturing intent explicitly at the boundary is also what lets Phase 2 distinguish an N/A assertion from a plain unobserved-null without overloading the value: the boundary carries the intent; the column stays `null`.

#### Not-Applicable — Codd's Third State (Phase 2, deferred)

Codd's *inapplicable* mark — an attribute with no meaningful value for an entity (a loopback interface's hardware MAC; a maiden name for someone never married) — is real and load-bearing (FHIR, SDMX, and DDI all found "missing" splits into at least *unobserved* vs *not-applicable*). TAP handles it in two layers:

- **Class-level inapplicability → the type system.** If an attribute is inapplicable to a whole kind of node, it is simply *not a column on that type* (or the node is a different type). An out-of-schema attribute on write is rejected by `additionalProperties: false`, not stored as a null. So class-level N/A never reaches a column — the type system absorbs Codd's I-mark for the common case. (Note also that nodes whose *identity is their value* — a Port's number, an IP's address — can never be N/A: the node would not exist without it.)
- **Instance-level inapplicability → out-of-band reason (Phase 2).** When N/A varies *within* a type — a loopback `network_interface` has no MAC while `eth0` does — the column stores `null` and the *not-applicable flavor* is recorded out-of-band. **The chosen direction is to extend FLIP** so a field's provenance entry carries applicability alongside the responsible batch: provenance grows to explain *why* the value is absent, rather than applicability becoming a separate parallel structure. (A dedicated `absence_map` column is rejected in favor of the FLIP extension; an in-band sentinel value is rejected outright — see Prior Art.)

Until Phase 2, `null` reads as unobserved everywhere; an instance that is genuinely N/A is indistinguishable from unobserved at the column level. That is an accepted Phase-1 limitation, not a defect.

#### The DJ001 Lint Deviation

Django's ruff rule `DJ001` forbids `null=True` on string-based model fields. TAP deliberately deviates where a string field's unobserved state is meaningful under this convention. The **declared `x-tap-absence` annotation is the authoritative justification**; the inline `# noqa: DJ001  (<RID>)` is only the lint-silencer ruff itself can see:

```python
mac_address = models.CharField(  # noqa: DJ001  (req-example-interface-1)
    max_length=17, blank=True, null=True
)
```

The `(<RID>)` cites the authorizing requirement (this convention, or a domain requirement that cites it), mirroring TAP's per-call-site justification tokens (`TAP-LOG-ID`, `TAP-AUTHZ-COV`): a narrow, auditable escape hatch, **not** a global rule-disable in `pyproject.toml`. The durable enforcement is a class-definition invariant (deferred — see Future): a nullable **service-writeable** field must carry `x-tap-absence`, and vice versa. The invariant is scoped to the observation surface (fields in `FIELD_CRUD_SCHEMA`/`SERVICE_CRUD_SCHEMA`); non-observation nulls — lifecycle (`closed_at=null` = still open), system actor (`actor=null` = system/deletion), control/pagination — are out of scope, and a service-writeable field that is genuinely a non-observation null may opt out with an explicit marker rather than be forced to declare absence semantics. A bare `# noqa: DJ001` with no RID should be rejected in review.

#### Prior Art

Every mature partial-data system keeps unobserved distinct from observed-empty, declares the *meaning* of absence as discoverable metadata, and represents that meaning *out-of-band* — never as an in-band sentinel. The cautionary tales come from collapsing distinctions or smuggling meaning into the value domain:

- **Cypher / property graphs** — `null` is a missing property; `""` is a real value. Adopt wholesale: `IS NULL`/`IS NOT NULL` as the unobserved predicates, `OPTIONAL`-style match to avoid silent drops, `coalesce` for explicit defaults.
- **HL7 FHIR `dataAbsentReason`** — the strongest direct hit: the value is absent and a *sibling element* carries a flat, opt-in reason code (`unknown`, `not-asked`, `masked`, `not-applicable`, …). Per-element, published, discoverable; the writer declares intent at the boundary; the reason lives out-of-band, never in the value. Two guards we adopt: (1) the absence channel must not bypass a value-set binding (if the domain already has an "unknown" member, use it); (2) present-but-blank must be a defined state, not an accident.
- **HL7 v3 / ISO 21090 `nullFlavor` — the cautionary tale.** The same codes, but a *mandatory hierarchical* code system requiring subsumption reasoning; widely judged unimplementable. FHIR's fix — flatten, make opt-in, rename honestly, forbid binding-bypass — is the sizing lesson: keep any flavor vocabulary small and flat.
- **SDMX `OBS_STATUS` ⟂ `CONF_STATUS`** — missing-ness is an out-of-band observation attribute on its *own axis*, separate from confidentiality, so one observation can be simultaneously missing and confidential. The reason TAP keeps absence-reason out of the value — here, folded into provenance — rather than overloading the stored value.
- **ISO/IEC 11179** — register each code's *Value Meaning* once and reuse it; the discipline behind `x-tap-absence.description` and its `convention` RID pointer.
- **Codd's relational model** — distinguished applicable-vs-inapplicable; SQL flattened them to one `NULL`. We re-derive the I-mark as Phase-2 N/A but represent it out-of-band (extended FLIP), not as Codd's second physical null.
- **SAS special missing (`.A`–`.Z`), Apache Arrow validity bitmap, `xsi:nil`** — every successful "kinds of missing" mechanism makes missing **structurally distinct** from the value domain (a reserved type-space, a bit beside the value, a type marker). The lesson that kills the in-band sentinel: **improbability ≠ structural distinctness** — a "weird value" (even a GUID) is still in the value domain, so it leaks to naive readers and can form false correlations; and it is *string-only* (an integer `port_number` or a boolean has no room for it), so it can never be the grid-wide rule.
- **RDF / open-world assumption** — absence means *unknown*, never *false*; the grounding for "no FLIP entry = open-world non-assertion."
- **Protobuf3** — *removed* field presence, then spent years re-adding `optional`; scar tissue for the asymmetric-cost argument that collapsing unobserved into a default is one-way data loss.
- **Prometheus / OpenTelemetry** — a hard structural line between "no sample" and "a sample of 0" (staleness markers) so an alert does not go silent when an exporter dies.
- **JSON Schema / OpenAPI** — unknown keywords are annotations, not errors (the `x-tap-absence` delivery mechanism); OpenAPI dropped the bare `nullable` boolean in 3.1 — a one-bit flag is too weak to carry meaning, which is why our annotation is a structured object. JSON Merge Patch's "null = delete" is the anti-pattern.
- **NetBox** (direct domain hit) — moved MAC from a string attribute to a first-class object (cardinality-zero = no MAC), and enforces the CMDB reconciliation rule that a discovery source which did not observe a field must not null out a prior value.

#### Status Details
Convention decided 2026-06-30 in design discussion, grounded in the prior-art pass above and staged into Phase 1 (here) / Phase 2 (extended-FLIP N/A, deferred). First adopted by `computing_core` (`mac_address`, `port_number`), which carry the `x-tap-absence` annotation. There is no central `BaseModel` enforcement of the annotation yet; grid-wide rollout is incremental, field by field, as node types are written or revised. This requirement documents the standing convention so adopters cite a single canonical home rather than re-deriving it per plugin.

**Dynamic-half realization (closed 2026-06-30).** The write-path enablement is now built in `spec-grid-service-write.md` `req-grid-service-write-observation` (`tap_grid/services.py` + `BaseModel.save`): (1) an explicit `null` is preserved where the field permits null, clearing the column and stamping FLIP; (2) FLIP is scoped to the touched fields via an explicit `flip_changed_fields` signal, so an omitted field is left alone; (3) create stamps only provided fields. The previously-named gaps (blanket `None`-strip; full-surface stamping; unspecified create semantics) are closed; `req-grid-node-observation-3`/`-4`/`-7` are Implemented. (The GRIFT node lane still sends full-object payloads routed through `replace_node`, so import-side "absent means no clobber" remains future reconciliation work — see Future.)

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-node-observation-1 | Null Means Unobserved | Approved for Development | A column-backed field stores `null` to mean unobserved/unknown/not-applicable — never a sentinel value. | Cures "null island". |
| req-grid-node-observation-2 | Concrete-Empty Means Observed-Empty | Approved for Development | `""`/`[]`/`{}` mean a source observed the value to be empty, distinct from `null`. Non-string fields with no meaningful empty form are `null`-or-value only. | String fields are three-state; numeric two-state. |
| req-grid-node-observation-3 | FLIP Entry Distinguishes Known vs Unknown Unknown | Implemented | A `null` with a FLIP entry for that field path is a known unknown (a batch asserted the absence); a `null` with no FLIP entry is an unknown unknown (untouched). | Realized by `req-grid-service-write-observation`: explicit-null writes stamp FLIP; omitted fields do not. |
| req-grid-node-observation-4 | Three-State Inbound Write Boundary | Implemented | The write/import boundary distinguishes absent (leave prior, no clobber), explicit-null (clear + stamp FLIP), and present-value (set + stamp FLIP); ingestion must not flatten absent↔null. | Realized by `req-grid-service-write-observation` (absent / explicit-null / value at the pipeline boundary). |
| req-grid-node-observation-5 | DJ001 Deviation Carries A RID | Approved for Development | A string field using `null=True` under this convention carries `# noqa: DJ001  (<RID>)` citing the authorizing requirement — not a global rule-disable. | Mirrors `TAP-LOG-ID` / `TAP-AUTHZ-COV` annotation discipline; not yet machine-enforced (see Future). |
| req-grid-node-observation-6 | Absence Semantics Are Declared, Not Commented | Implemented | A field's absence meaning is declared in its `FIELD_CRUD_SCHEMA` entry via `x-tap-absence` (`null_default`, `empty_is_meaningful`, required `description`, `convention` RID), which auto-publishes through `SERVICE_CRUD_SCHEMA` to schema consumers. | Carrier is the existing field schema; no new plumbing. Non-validating annotation keyword. Acting on it in queries is Future (Gryphon). |
| req-grid-node-observation-7 | Inbound Write-Intent Captured At Boundary | Implemented | The write boundary captures intent (absent / explicit-null / value) explicitly rather than inferring it from the stored value, preserving absent-vs-null through ingestion. | FHIR-style; enables the Phase-2 N/A assertion. Write-path dependency. |
| req-grid-node-observation-8 | Not-Applicable Reserved For Phase 2 Via Extended FLIP | Proposed | Codd's not-applicable third state is declared in `x-tap-absence.not_applicable` and, when built, represented out-of-band by extending FLIP (provenance covers applicability) — never an in-band sentinel or a parallel column. Class-level N/A is absorbed by the type system. | Deferred; biased to extending FLIP per design decision. |

#### Future
Downstream dependencies are named here as deliberate considerations and left unbuilt (don't-overbuild filter); each belongs to a different spec and should be specified there when its surface is next worked:

- **Phase 2 — Not-Applicable via extended FLIP.** Resolve Codd's third state by extending FLIP's entry so a field path's provenance carries the absence *flavor* (e.g. `not-applicable`, `withheld`) alongside the responsible batch id, rather than standing up a parallel `absence_map`. Provenance thereby explains *why* a value is absent — applicability becomes part of provenance, not a separate concern (design decision, 2026-06-30). Consumes `x-tap-absence.not_applicable` and the inbound write-intent boundary. Touches `spec-grid-flip.md` (entry shape) and the write path. Biased direction, not yet specified.

- **Write-path enablement — DONE (2026-06-30).** Realized in `spec-grid-service-write.md` `req-grid-service-write-observation` (explicit-null preservation, FLIP scoped to touched fields, create-time semantics). Retained here only as the dependency pointer for the items below, which sit on top of it. Import-side reconciliation (no-clobber) remains future work (next bullet).
- **Query three-valued logic (traversal).** Once `null`-as-unobserved exists, the universal footgun is that *unknown silently behaves like false* in filters (SQL's `WHERE`/`NOT IN`/aggregate traps), so valid data vanishes from results. TAP's traversal (`spec-grid-traversal.md` / `spec-grid-traversal-language.md`) must specify how a predicate over an unobserved field resolves and ship first-class predicates — `IS UNOBSERVED` / `IS OBSERVED-EMPTY` / `IS KNOWN-UNKNOWN` (Phase 1, reading the column + FLIP) and `IS NOT-APPLICABLE` (Phase 2, reading the extended FLIP entry) — so nobody reconstructs them with fragile double-negatives. Gryphon reads `x-tap-absence` from the registry to surface these. Adopt Cypher's operators as the base.
- **Reconciliation no-clobber (import/write path) — built for existing entities (2026-10-28, `unified-systems-com/tap#1128`; `req-grid-import-grift-ordering-8`, `req-grid-service-write-keepabsent`).** The paragraph below is the original statement of the gap.  `absent-in-batch ≠ observed-null`: a partial batch that did not observe a field must not overwrite a prior observed value with `null`. Collectors run live GRIFT batches today, so this is the dependency with present-day data-integrity teeth — flagged loudly for the owner of `spec-grid-import-grift.md` / the write path, deferred and tracked, not yet specified here.
- **Class-definition invariant (annotation + DJ001 enforcement).** Replace the noqa-scanner idea with a `BaseModel.__init_subclass__` invariant, mirroring the existing `_enforce_field_crud_schema` / `_enforce_field_validation_schema` class-definition checks: a nullable **service-writeable** field (one in `FIELD_CRUD_SCHEMA`) must carry an `x-tap-absence` entry and vice versa, and a `null=True` string field in that surface must carry the `# noqa: DJ001  (<RID>)` silencer. The invariant is deliberately scoped to the observation surface — lifecycle/system/control nulls (`closed_at`, `actor`, pagination) are not service-writeable observation fields and are excluded; a service-writeable field that is a genuine non-observation null opts out via an explicit `x-tap-absence` marker (e.g. `{"kind": "non-observation"}`) rather than declaring a flavor. This makes the declared annotation the machine-enforced source of truth and lets a bare/undocumented suppression fail at import. Requires auditing existing nullable fields across plugins, so deferred. Named, not built.

### Reserved Field Prefix `tap_`
----
RID: `req-grid-node-reserved-prefix`

Status: `Proposed`

A field whose name starts with `tap_` on a grid model (a concrete `BaseModel` subclass: a node type or an edge type, core's or a plugin's) is a field **core supplies**. A model may carry one only because it inherits the core mixin that supplies it, and only as that mixin defined it. Any other `tap_` field is refused, so a clash between a plugin's vocabulary and a core field fails loudly at boot instead of being resolved silently in either direction (owner ruling 2026-12-18, Q238b).

**The rule works in both directions** (owner's spec review, 2026-12-18, item 4):

> New public fields that core contributes to plugin-extensible grid models must use the reserved `tap_` prefix. Core must declare the field and its supplying base or mixin. A model opts into behavior through a declared contract; a field's spelling, type or presence in a natural key never opts the model in. Existing unprefixed fields remain owned by their declaring base or mixin, scoped to its inheritors.

A *shared contribution* is a field that a core abstract base or mixin gives to models a plugin may declare. Examples are `BaseModel` (including any field it gains in future), `RunMixin`, `ParentLinkMixin`, `RunMinted`, and any core mixin added later. The ordinary fields of a concrete core model, such as `Edge`, `Dimension`, `Search` or `Batch`, are local to that model and outside this rule. The naming convention as a whole is `req-grid-node-naming` below.

#### Rationale

Core adds fields to plugin-declared models through mixins: today `RunMixin`'s fields on a run node, and from `req-tap-cares-run-id` the `tap_run_id` that `RunMinted` supplies to every run-minted type. When core's name and a plugin's name are the same word, two things go wrong. Core may read the plugin's field as its own: it inferred "run-minted" from any field named `run_id`, and on an install where a plugin's `run_id` was a vendor's integer run number, `cares.run.inspect` failed for every job (Issue# 2043 - tap). Or the plugin's field may be lost: django-simple-history overwrites a field that shares a name with one of its own and says nothing (`req-grid-history-fields`).

Reserving a prefix rather than listing names means core can add the next field without auditing every plugin first, and a plugin author can tell from the name alone that a field is not theirs to declare. The prior art for this shape, and for choosing `tap_` over a leading `_`, is in *Prior Art: Platform-Owned Fields* below.

#### Prior Art: Platform-Owned Fields

For the run stamp (`req-tap-cares-run-id`) and the reserved prefix (`req-grid-node-reserved-prefix`), owner rulings 2026-12-18, Q231a and Q238. Read from each project's own documentation on 2026-12-18; no code copied. The question asked of each: what does the platform put into the user's namespace, how does it mark it, and what happens when a user's own name collides with it.

| System | What it reserves | On a clash | Marker |
| --- | --- | --- | --- |
| Airbyte destinations | Metadata columns `_airbyte_raw_id`, `_airbyte_extracted_at`, `_airbyte_loaded_at`, `_airbyte_generation_id`, `_airbyte_meta` on every destination table ([metadata fields](https://docs.airbyte.com/platform/understanding-airbyte/airbyte-metadata-fields)) | Not documented | Leading `_` plus the platform's name |
| Fivetran | System columns `_fivetran_synced`, `_fivetran_deleted`, `_fivetran_id`, `_fivetran_index`, and history-mode `_fivetran_active`, `_fivetran_start`, `_fivetran_end` ([system columns](https://fivetran.com/docs/core-concepts/system-columns-and-tables)) | Not documented | Leading `_` plus the platform's name |
| Stitch (Singer) | `_sdc_*` columns: `_sdc_extracted_at`, `_sdc_batched_at`, `_sdc_sequence`, `_sdc_table_version` and others, one generated key spelled `__sdc_primary_key` ([system tables and columns](https://www.stitchdata.com/docs/replication/loading/system-tables-columns)) | Not documented; the page warns only that "removing or blocking access to system columns will cause replication issues" | Leading `_` plus a short platform code |
| dbt snapshots | `dbt_valid_from`, `dbt_valid_to`, `dbt_scd_id`, `dbt_updated_at`, `dbt_is_deleted` ([snapshots](https://docs.getdbt.com/docs/build/snapshots)) | Not documented; since dbt 1.9 every name can be changed with `snapshot_meta_column_names` ([config](https://docs.getdbt.com/reference/resource-configs/snapshot_meta_column_names)) | Platform-name prefix, no leading `_` |
| django-simple-history | `history_id`, `history_date`, `history_type`, `history_user`, `instance`, `next_record`, `prev_record`, `revert_url` and others on every historical model ([common issues](https://django-simple-history.readthedocs.io/en/latest/common_issues.html)) | **Silently dropped**: a clashing field "will not be on the historical model" | Mostly a `history_` prefix; several bare names |
| Django models | `pk` (`fields.E003`); no `__` in a name (`fields.E002`), no trailing `_` (`fields.E001`), not `check` ([system checks](https://docs.djangoproject.com/en/5.2/ref/checks/), [field name restrictions](https://docs.djangoproject.com/en/5.2/topics/db/models/)) | **Refused** by a system check, or `FieldError` when a field hides one inherited from a concrete parent. A field inherited from an *abstract* parent may be overridden or removed | None; a fixed list |
| Rails Active Record | `id`, `created_at`, `updated_at`, `lock_version`, `type` and others are "reserved by Active Record"; `type` drives single-table inheritance ([basics](https://guides.rubyonrails.org/active_record_basics.html)) | Guidance for columns; `DangerousAttributeError` is **raised** for an attribute whose name Active Record already defines as a method ([API](https://api.rubyonrails.org/classes/ActiveRecord/DangerousAttributeError.html)) | None; a fixed list |
| Kubernetes labels and annotations | The `kubernetes.io/` and `k8s.io/` key prefixes, "reserved for Kubernetes core components"; an unprefixed key is "presumed to be private to the user", and automation that labels user objects "must specify a prefix" ([labels](https://kubernetes.io/docs/concepts/overview/working-with-objects/labels/)) | Convention in general; the `NodeRestriction` admission plugin **refuses** a kubelet's writes to `node-restriction.kubernetes.io/` and `node-role.kubernetes.io/` labels and generally disallows its others under the reserved prefixes ([admission controllers](https://kubernetes.io/docs/reference/access-authn-authz/admission-controllers/)) | Owner's DNS name and `/` |
| OpenTelemetry semantic conventions | Attribute names starting `otel.` are "reserved to be defined by OpenTelemetry specification"; custom names should carry a reverse-domain or application prefix and avoid existing convention namespaces ([naming](https://opentelemetry.io/docs/specs/semconv/general/naming/)) | `MUST` for the reservation; registry ownership is enforced only inside the conventions repository; user guidance is advisory | Owner's name and `.` |
| Pydantic | Field names in `protected_namespaces`, which collide with the model's own methods. The default was `('model_',)` and was narrowed in v2.10 to `('model_validate', 'model_dump')` "to allow for fields like `model_id`, `model_name` to be used" ([config](https://pydantic.dev/docs/validation/latest/api/pydantic/config/)) | Warned at class definition | A prefix that was a generic noun, then narrowed to the method names |

The survey supports a design choice; it does not show a universal rule. What we take from it:

- **Several of these systems mark added fields with their own name, and several do not.** The ELT loaders and dbt prefix with the platform's name; Kubernetes and OpenTelemetry use the owner's domain or name. Django (`pk`), Rails (`id`, `type`) and simple-history (`instance`, `next_record`) reserve bare names. The bare names are where users get hurt. TAP already guards one of them (`req-grid-history-fields`), added after a field named `instance` was lost from history. A prefix naming the platform is one well-trodden shape, and it is the one TAP chooses: `tap_`.
- **Reserve the platform's name, not a generic noun.** Pydantic reserved `model_`, a word users reach for (`model_id`, `model_name`), and had to narrow it. `tap_` names TAP itself, so no plugin's domain vocabulary needs it. This is also why core does not reserve `run_id`: a plugin's vendor `run_id` is ordinary domain language.
- **None of the ELT loaders we read, nor dbt, documents what happens on a clash.** The ones that do define it either refuse (Django's checks, Rails, Kubernetes' admission plugin) or drop silently (simple-history). TAP refuses, at boot, by the rule "explicit over silent": a plugin field that collides with a core field is a defect to fix, not data to lose.
- **Reserve a prefix, not a list.** Lists drift (simple-history's grew; Rails' is in prose). Kubernetes and OpenTelemetry reserve a namespace, so the platform can add a field later without breaking anyone who followed the rule. `req-grid-node-reserved-prefix` reserves `tap_` so that the next core-supplied field needs no fleet audit.
- **Membership in a mixin, not a name, says what a field means.** dbt lets every meta column be renamed, which only works because dbt knows its columns by configuration, not by spelling. TAP knows a run-minted type by its `RunMinted` inheritance and reads `tap_run_id` because the mixin put it there.

**Leading `_` or `tap_`.** The warehouse loaders use a leading underscore because their columns share a SQL table with arbitrary source columns, where `_` sorts system columns together and rarely collides with a source name. TAP's fields are Python attributes on Django models first, and there the leading underscore costs more than it buys:

- Django forbids `__` (`fields.E002`) and a trailing `_` (`fields.E001`), but allows a leading `_`, so `_tap_run_id` and `_run_id` are possible names. `tap__run_id` is not.
- In Python a leading `_` means private. Ruff's `SLF001` (`private-member-access`, [rule](https://docs.astral.sh/ruff/rules/private-member-access/)) flags `node._tap_run_id` from outside the class as "a misuse of the class", yet the stamp is a public, queried key that plugins, Gryphon queries and agents read.
- Django already uses the leading-underscore space for its own instance machinery (`_state`, `_meta`, `_is_pk_set()`, [model instances](https://docs.djangoproject.com/en/5.2/ref/models/instances/)), so a TAP field there would share a namespace with the framework rather than own one.
- `tap_` matches the names TAP already owns: its `tap_*` apps and the `tap.` dimension namespace (the grid-owned `tap.time` dimension, add-model skill).

So the stamp is `tap_run_id`, and the prefix TAP reserves is `tap_`.

#### Explanation

- **What is reserved.** A field is in the reserved space when its `name`, its `attname` (a foreign key's `_id` column) or its `db_column` starts with `tap_`, compared case-insensitively. Column names are included because the clash this guards against is in the table as well as on the class.
- **What is allowed.** A core app declares each `tap_` field it supplies, naming the abstract mixin that supplies it (for example, `tap_cares` declares `tap_run_id` as supplied by `RunMinted`). The declaration is one call beside the mixin, `tap_grid.reserved_prefix.declare_supplied_field(<mixin>, "<name>")`. The declaration is made by core apps only; one made from a plugin module (the `tap_plugin` namespace, `req-tap-plugin-arch-identity`) is refused. A `tap_` field on a grid model is allowed when it is declared, the model inherits the declaring mixin, and the concrete field is unchanged from the mixin's definition (the same field class and `deconstruct()` arguments). Django lets a subclass override, or remove with `= None`, a field it inherits from an abstract parent, so "inherits the mixin" alone would not prove the field is core's.
- **Everything else is refused.** A plugin field named `tap_run_id` on a type without `RunMinted`, a field that redefines a supplied field, and an undeclared `tap_` name such as `tap_version` are each a problem, reported with the model, the field and the remedy (rename the field, or inherit the mixin that supplies it).
- **The other direction: a new shared contribution must be prefixed.** Each core abstract base or mixin that plugin models inherit declares the fields it contributes. A contributed field whose name does not start with `tap_` is allowed only if it is in the committed inventory of existing unprefixed shared fields. The inventory is one closed, committed artefact that the checker reads, listing every field of every core abstract base and mixin that plugin models inherit at the time the check ships, each under the base or mixin that owns it. It is the only list; this section and the naming table below show examples only. Examples: `BaseModel`'s `entity` and `flip_map`; `RunMixin`'s `status` and `owner_job_id` (all of its fields are listed, as `req-tap-cares-run-node` tabulates them); and `ParentLinkMixin`'s `parent_run_id` and `step_name`. `ParentLinkMixin` already exists (`tap_cares/runs.py`), so its fields are existing contributions, not new ones. The inventory is meant only to shrink, and a guard makes growth visible: the rows are frozen a second time in the guard `unprefixed-shared-fields`, which fails any inventory row the frozen set lacks, so a change cannot add an unprefixed shared field and legalize it by adding its row alone; it must also edit the guard's frozen copy, where a reviewer sees it (`-12`). The artefact is `tap_grid/data/unprefixed_shared_fields.txt`, one `<module>.<class>:<field>` per line. A new unprefixed shared contribution is a problem naming the base or mixin and the field. Existing fields keep their names: there is no blanket rename.
- **Where it is enforced.** Both directions are checked by one checker, which runs on the built models: once every model is loaded, over every registered entity type and every core base and mixin it inherits. Fields do not exist yet when `BaseModel.__init_subclass__` runs (it runs inside `ModelBase.__new__`, before fields are contributed), so the check cannot run earlier. Boot runs the checker as the system check `tap_grid.E008`, an Error, the same mechanism as `tap_grid.E007` (`req-grid-history-fields-2`). Boot runs `migrate` or `migrate_from_models` without `--skip-checks`, so a problem aborts the boot. `validate_plugin` calls the same checker for a plugin's own types before the plugin is installed. Django's own field checks and the history collision check (`req-grid-history-fields`) stay as they are.
- **What it does not cover.** Non-grid Django models (`tap_auth`'s user model carries `tap_builtin_key`) are core's own tables and are outside this rule. Dimension keys have their own grid-owned namespace (`tap.`, for example `tap.time`), which this rule does not change.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-node-reserved-prefix-1 | Undeclared Prefix Refused | Proposed | A registered grid model with a concrete field whose name, `attname` or `db_column` starts with `tap_` (in any case), and which no core app declares as supplied, is a problem naming the model and the field. | |
| req-grid-node-reserved-prefix-2 | Supplied Field Allowed Only Unchanged | Proposed | A declared `tap_` field is allowed on a model that inherits the declaring mixin and whose field has the mixin's field class and `deconstruct()` arguments. The same name on a model without the mixin, or overridden on a model with it, is a problem. What is compared is the resulting field: a redeclaration identical to the mixin's cannot be told apart from the inherited field once Django has built the class, and is accepted. A mixin field removed with `= None` is reported by the mixin's own rule (for `RunMinted`, a criterion of `req-tap-cares-run-id` that arrives with that mixin). | |
| req-grid-node-reserved-prefix-3 | Core Declares, Plugins Cannot | Proposed | Declaring a supplied `tap_` field from a module under the `tap_plugin` namespace raises `ImproperlyConfigured`, and nothing is declared. | |
| req-grid-node-reserved-prefix-4 | Boot Refuses | Proposed | The system check `tap_grid.E008` is an Error for each problem, so `manage.py check`, and the `migrate` or `migrate_from_models` that boot runs, fail. With the models core and the default plugin set install, it reports none. | Same mechanism as `req-grid-history-fields-2`. |
| req-grid-node-reserved-prefix-5 | Validator Refuses | Proposed | `validate_plugin` (loads level) fails a `reserved-prefix` check for a plugin whose node or edge type has a problem, naming it, and passes with an info line otherwise. | |
| req-grid-node-reserved-prefix-6 | Documented For Authors | Proposed | The add-model skill's field gotchas say that `tap_` names are core's, that a run-minted type inherits `RunMinted` instead of declaring a run field, and point at the checks. | |
| req-grid-node-reserved-prefix-7 | Lands With The Run Stamp | Proposed | The check ships in the release that first ships `RunMinted` (`req-tap-cares-run-id`, whose *Rollout* is the one statement of which release that is). Before that release a fleet scan reports every plugin field the check would refuse, and each is renamed in a plugin release that lands before the core release; the core release does not ship while the scan reports one. | Owner ruling 2026-12-18, Q238c. |
| req-grid-node-reserved-prefix-8 | New Shared Fields Are Prefixed | Proposed | A field contributed by a core abstract base or mixin to plugin-extensible grid models either starts with `tap_` and is declared with its supplying base or mixin, or is listed in the committed inventory of existing unprefixed shared fields under the base or mixin that owns it. A negative test adds a new unprefixed field to a core mixin and the checker reports it, naming the mixin and the field. The ordinary local fields of a concrete core model need not be prefixed, but an undeclared `tap_` name on one is still refused (`-1`, `-11`). | Owner's spec review, 2026-12-18, item 4. |
| req-grid-node-reserved-prefix-9 | One Checker, Both Directions | Proposed | `tap_grid.E008` and `validate_plugin`'s `reserved-prefix` check call one checker over the built models, and report the same problems for the same models in both directions. The name, `attname` and `db_column` checks stay case-insensitive. | Owner's spec review, 2026-12-18, item 4. |
| req-grid-node-reserved-prefix-10 | A Contract Opts In, Never A Field | Proposed | No model is opted into shared core behaviour by a field's spelling, type or key membership. A model opts in through a declared contract: a base, a mixin, or a declared attribute. Schema-driven validation and identity resolution over a model's declared fields are not opt-ins and are unaffected. A test registers a type with a field named like a contributed field (for example `run_id`, or a UUID field in its natural key) that does not inherit the contract, and core treats it as the plugin's own field. | Owner's spec review, 2026-12-18, item 4; Q231a; narrowed by owner ruling Q262. |
| req-grid-node-reserved-prefix-11 | Reserved In Name, Attname And Column | Proposed | The checker examines each concrete field's `name`, `attname` and `db_column`, compared case-insensitively. A plugin foreign key named `tap` (attname `tap_id`) and a plugin field with `db_column="TAP_x"` are each reported. | Kept from the first direction; restated so the shared checker keeps it. |
| req-grid-node-reserved-prefix-12 | The Inventory Only Shrinks | Proposed | A guard fails when the committed inventory of unprefixed shared fields has a row that the guard's own frozen copy lacks, naming the row, and fails when the frozen copy keeps a row the inventory has dropped. So the inventory file cannot grow by itself: a change that adds a row must also edit the guard's frozen copy, where a reviewer sees it. The guard reads one change and does not compare with an earlier revision, so it does not refuse a change that grows both. A test proves every inventory row names a field its abstract class defines, so a row cannot outlive its field. | Build finding from the review of PR# 2051 - tap: `-8` alone lets the allowlist grow in the same change as the field. |

### Naming Conventions For Grid Models
----
RID: `req-grid-node-naming`

Status: `Proposed`

This is the single place that says how each kind of name on a grid model is formed. The authoring guides (the add-model skill, tap-best-practices) and plugin validation messages refer to this section rather than restating it. It records what exists and what new work follows. It does not rename existing fields (owner's spec review, 2026-12-18, item 5).

| Name | Form | Owner and scope | Example |
| --- | --- | --- | --- |
| Python class | Singular PascalCase noun | The declaring app | `ScanFinding` |
| Graph type and table | Core types unqualified; a plugin node type and its table `<slug>__<name>`, with `<name>` in lower snake_case; a plugin edge type `<NAME>__<slug>` (`req-tap-plugin-type-node-prefix`, `req-tap-plugin-type-edge-suffix`) | The declaring app; slugs are unique | `example__scan_finding` |
| Reverse relation on `Entity` | Today `BaseModel.entity` uses `related_name="%(class)s"`, so two apps' classes with one name collide | Core | `entity.scanfinding` |
| Plugin data fields | Lower snake_case, the plugin's own vocabulary, any name not starting `tap_`. A vendor's own name is kept, `run_id` included. Subject to Django's field checks, the inherited-name rule and the history checks (`req-grid-history-fields`) | The declaring plugin, its type only | `run_id` (a vendor's run number) |
| New shared fields | `tap_` plus lower snake_case, declared with the core base or mixin that supplies it (`req-grid-node-reserved-prefix`) | Core; every inheritor of the supplying base or mixin | `tap_run_id` (`RunMinted`) |
| Existing shared fields | Unprefixed and unchanged; listed in the one committed inventory artefact under the base or mixin that owns them (the examples here are not the list) | Core; that base's or mixin's inheritors only | `entity`, `flip_map` (`BaseModel`); `status`, `owner_job_id` (`RunMixin`); `parent_run_id`, `step_name` (`ParentLinkMixin`) |
| Queries and display | Gryphon reads a field by its field name (`n.data.<field>`). A node's name is `get_name()`, projected to `Entity.name` | Whoever owns the field | `n.data.tap_run_id` |

The reverse-relation row records today's behaviour only. Its collisions, and Gryphon computing a typed join's accessor from the class name, are being fixed under Issue# 1892 - tap and Issue# 1946 - tap, outside this requirement.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-node-naming-1 | One Table, Referred To | Proposed | The add-model skill and the tap-best-practices skill point at this section for field and type naming, and `validate_plugin`'s `reserved-prefix` problems name it in their remedy. | |
| req-grid-node-naming-2 | No Blanket Rename | Proposed | Existing shared fields keep their names. A deliberate rename of one is versioned where its definition is recorded. A universal `BaseModel` field is versioned through the spine (`req-grid-entity-spine-version`). A field of an optional mixin bumps the model version of each type whose recorded definition changes (`req-grid-entity-model-version`). Either way the version and fingerprint are updated, whether the change ships a conversion link or a declared break, and successful-upgrade tests run only for compatible links. | Owner's second spec review, 2026-12-18, item 5. |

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
