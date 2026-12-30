# Grid Dimension Specification

## Philosophy

Entities are the base node of the grid / graph and the place where data about a thing is defined and resides. Dimensionality extends that core model by giving entities a formal way to describe the contexts, namespaces, and perspectives they occupy without losing the coherence of the base entity spine.

## Goals

|    |                    |                                                                                           |
| :---: | ---             | ---                                                                                       |
| 1. | Multi-Dimensional  | Entities can exist in multiple dimensions and contain the metadata to explain how / where |
| 2. | Hierarchical       | Dimensions can be nested via dot notation to form sub-namespaces                          |
| 3. | Accessible         | Entity dimensions are easily found, queried, indexed and will be leveraged lots of ways   |


## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-grid-dimension-em | [Dimensions on Entity Model](#dimensions-on-entity-model) | Implemented | Adds the dimensions field to the canonical entity record |
| req-grid-dimension-dc | [Default Dimension Application](#default-dimension-application) | Implemented | Applies declared default dimensions when an entity is created |
| req-grid-dimension-query-form | [Querying a Dimension Key](#querying-a-dimension-key) | Implemented | A dimension key is addressed in Gryphon by bracket, `n.dimensions["tap.cloud"]`; a dotted path into `dimensions` is refused with an error naming that form, never reinterpreted |
| req-grid-dimension-dn | [Dimension Node](#dimension-node) | Implemented | Introduces a first-class node for dimension definitions |
| req-grid-dimension-node-identity | [Dimension Node Identity](#dimension-node-identity) | Approved for Development | A dimension's identity is an assigned UUIDv7; the dotted name becomes a mutable label. Extends `req-grid-dimension-dn` |
| req-grid-dimension-no-edges | [Nothing Draws an Edge to a Dimension Node](#nothing-draws-an-edge-to-a-dimension-node) | Approved for Development | `INBOUND_EDGES = []` / `OUTBOUND_EDGES = []`. Supersedes the `req-grid-dimension-dn` Future note that allowed any edge |
| req-grid-dimension-reference | [Entities Reference Dimensions by Id, With Provenance](#entities-reference-dimensions-by-id-with-provenance) | Implemented | Map shape `{<uuid>: {v, src}}`, ruled final 2026-11-12 (aws-build Q44b). Amends `req-grid-dimension-em` (flat object / string values) |
| req-grid-dimension-names | [Dimension Names at the Edges](#dimension-names-at-the-edges) | Implemented | One resolver maps a dimension name to its stored key and a stored map to a name-keyed view; every reader goes through it, so the storage flip changes no query text or payload |
| req-grid-dimension-knobs | [Dimension Knobs](#dimension-knobs) | Implemented | The Dimension node carries its settings as named fields: `values` (bounded or open) and `usable_in_keys`. Further knobs arrive as fields of their own |
| req-grid-dimension-core-vocabulary | [Core Dimension Vocabulary](#core-dimension-vocabulary) | Implemented | Core declares the dimension keys it stamps (`tap.meta`, `tap.graph`, `tap.cares`) in a seed with fixed ids |
| req-grid-dimension-lifecycle | [Dimension Lifecycle Rides Node History](#dimension-lifecycle-rides-node-history) | Approved for Development | Rename and deprecation are the node's history; entity membership is the entity's history — two reads |
| req-grid-dimension-tabled | [Deliberately Tabled Dimension Capabilities](#deliberately-tabled-dimension-capabilities) | Proposed | Records four decisions to defer — mandate, delete-by-dimension, namespace reservation, second map |


## Explanation
#### The Why
The concept of dimensionality is essential to the grid data model. The ability to formally establish a dimension for an entity, and for that entity to occupy multiple dimensions simultaneously, is what opens up a huge amount of optionality while maintaining coherence. If we're being honest here we're re-discovering namespaces and calling them something else because it sounds cooler and fits with the grid backronym of a "graphical representation of interesting dimensions".

This walks a line between configuration and convention which allows both to co-exist. The use of JSON and extensibility makes the concept of dimensions truly multi-dimensional.

Individual `Entity` instances can set whatever dimension values they need, which leans toward a tagging model in the initial implementation. Default dimensions will be applied automatically if they are defined on the entity model. This is a convenience for entity types that we know will always need a given dimension, such as web pages, which will always be on the `tap.graph: web` dimension.

#### Important Distinction: Dimensions and edges serve different purposes:

| Concept | Purpose |
| --- | --- |
| Dimensions | Stable, shared metadata used to partition, scope, index, and interpret entities across a dataset or across blended datasets |
| Edges | Graph-native relationships that model facts and links inside the dataset itself |

Dimensions should generally be closer to fixed and broadly shared. Edges should generally represent facts that can be traversed, updated, or reinterpreted over time.

**Rule of thumb**: If representing a collection would require a bajillion edges applied across a large portion of the dataset and most / all entity types, it is probably a dimension instead of an edge. Dimensions exist in part because that kind of broad, repeated scoping metadata is simpler and more coherent to represent directly than as an enormous set of repeated edges.

#### Edges have Dimensions Too
Since edges are entities they can have dimensions applied to them as well. This will be useful in situations where a `page-USES_PANEL->panel` relationship uses a `USES_PANEL` edge with the `tap.graph: web` dimension applied automatically to keep these entities in the same namespace. Edge dimensions live on the backing Entity.

Edge types declare their own `default_dimensions` in `TapPluginConfig.edge_types` entries — the same place that `property_schema` and topology constraints are declared. At app startup these are loaded into the `_EDGE_DEFAULT_DIMENSIONS_REGISTRY` in `tap_grid/constraints.py`. When an Edge is saved, `Edge.save()` looks up the edge type in that registry and applies the declared dimensions as the base for the Edge's backing Entity. Caller-supplied `_initial_dimensions` are merged on top using the same explicit-wins rule as node types.

This means a `USES_PANEL` edge carries `tap.graph: web` because the `USES_PANEL` edge type declares it — not because of anything about its source node. See `req-grid-dimension-dc` for the full merge semantics.

#### Background
My first inclination was to have this be a simple database column with the dimension as a standard, user-defined value which could possibly be extended through naming conventions ala `env.staging.xyz` where the idea of an environment was meant to support teams running a single TAP instance to cover dev / stage / prod. At the same time, there's the fundamental concept of design -> config -> operation, which is another dimension, and there are other dimensions that data may itself operate in such as employees in the human dimension, machines in the computer dimension, and the collection of humans as teams managing fleets of computers, and layout / search / panels / page entities which I want to manage as nodes and edges but don't want them to get in the way of the actual data.

The alternative to a column would be to have a dimension be a node and edges between nodes used to define which nodes point to which dimension. That would be leaning in super hard to the entity-edge paradigm, but it doesn't quite feel right. It would result in a ton of edges, which would choke up the database, and it also moves the concept of dimension out of the node itself. That distance feels wrong somehow versus having dimension directly encoded as a concept that exists slightly above the graph model itself.

After reading through how others have implemented namespaces in `JSONField`, it seems like following that pattern makes the most sense and that philosophically, dimensions exist in a different conceptual space than nodes and edges (although we'll introduce the concept of a dimension node because it's going to come in handy much sooner than I think).

#### Questions for the Future
How are dimensions and projects related? Dimension, project, grid?  
How can dimensions be leveraged in a security context?  
Projects / grid installs that make dimension nodes expected (or list a subset of preferred nodes that are security / app weight bearing)?

#### Future (idea): Dimensions as a database-enforced security gate (Postgres RLS)

One concrete answer to "how can dimensions be leveraged in a security context?" is to
push scoping down to the database with **Postgres Row-Level Security**. Today authorization
is enforced in the application: the capability backstops at the service layer, and — as of
`req-tap-auth-orm-read-backstop` — a structural read backstop at the ORM chokepoint that
fails closed when a caller reads TAP-managed rows without holding `grid.read`. That guard is
app-layer: it defends against forgotten gates in TAP's own code, not against a bypass that
sidesteps the ORM (raw SQL, a `psql` session, a future non-Django reader).

RLS is the ceiling: policies on the entity/edge tables keyed on a per-transaction session
variable (e.g. `SET LOCAL tap.dimensions = ...`, `SET LOCAL tap.capabilities = ...`) so the
database itself refuses rows outside the caller's scope. Even code that never touches the
service layer cannot read across the boundary. Because `dimensions` already lives on `Entity`
as an indexed JSONB field (`req-grid-dimension-em`), it is the natural partitioning key for
such policies.

The compelling shape is a **combination of dimension and capability down-scoping**: a policy
that admits a row only when (a) the actor holds the capability the operation requires AND
(b) the row's `dimensions` intersect the actor's granted dimension scope. That unifies the
two axes TAP already models — *what* you may do (capabilities) and *which slice* you may see
(dimensions) — into a single database-level filter, and is the natural home for the
dimension-scoped **read** authorization that `spec-tap-auth-v0.md` already reserves ("pushed
into query planning/execution, never a post-fetch filter").

Deliberately deferred, not planned: RLS is heavy to retrofit, ties authz to DB session state,
and is coarser than per-capability app logic. The sequencing note is that it becomes
compelling **once dimensions are used as a scoping boundary at all** — do RLS as the follow-on
from a "dimension as a security scope" feature, not before. Named here so the option is
recorded rather than rediscovered. See `req-tap-auth-orm-read-backstop` and the
dimension-scoped authorization note in `spec-tap-auth-v0.md`.


### Dimensions on Entity Model
----
RID: `req-grid-dimension-em`

Status: `Implemented`

#### Status Details
Implemented in `tap_grid/models.py` as a `JSONField` on `Entity` with a `GinIndex`. Tests in `tap_grid/tests/test_dimensions.py` under `TestEntityDimensionsField`.

#### Implementation
Add a `dimensions` column to the `Entity` model using Django `models.JSONField`. In Postgres this is stored as JSONB. The default value is an empty object and the field is not nullable.

A GIN index is added on the `dimensions` field to support JSONB containment queries (`@>`) without full table scans. This is required to meet the Accessible goal.

If defined, the JSON shape follows these constraints:

| Constraint | Description |
| --- | --- |
| Flat Object | Use a flat JSON object, not nested namespace objects |
| Namespaced Keys | Use namespaced keys separated by `.` |
| Lower Case | Always use lower case |
| Value Types | Allow values to be `string` |


#### Development

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-dimension-em-1 | Dimensions Column Exists | Implemented | `Entity` includes a `dimensions` JSON field with a default empty object. | |
| req-grid-dimension-em-2 | Dimensions Column Required | Implemented | The `dimensions` field is non-nullable at the model and database layer. | |
| req-grid-dimension-em-3 | GIN Index Exists | Implemented | A GIN index is defined on the `dimensions` field in `Entity.Meta.indexes`. | Required for performant containment queries. |


#### Future
Consider reserved dimensions or the ability for plugins / apps to reserve them.
Dimension validation options - can be applied at the model or service layer once use cases are understood.



### Default Dimension Application
----
RID: `req-grid-dimension-dc`

Status: `Implemented`

There will be entities that will always want to set a default dimension. The example driving the initial implementation is pages and panels on a web interface. Each will be entities so we can leverage nodes and edges, but I don't want them mucking up the data they're being used to describe.

Having pages in a separate dimension is helpful because that distinction meets our rule of thumb: all the pages and all the panels will be in a self-contained graph, with limited / no interplay with the data (beyond accessing search nodes), and the pages will never change dimensions to become data.

In order to simplify / standardize that we'll define a `DEFAULT_DIMENSIONS` field that will be applied whenever an entity is created.

#### Status Details
Implemented in `tap_grid/models.py`. `BaseModel.save()` merges `DEFAULT_DIMENSIONS` with `_initial_dimensions` on the auto-creation path. `Edge.save()` looks up the edge type in `_EDGE_DEFAULT_DIMENSIONS_REGISTRY` and applies those dimensions before delegating. `tap_grid/services.py` applies the same merge on the prespecified-entity-id create path used by GRIFT imports. Tests in `tap_grid/tests/test_dimensions.py` under `TestDefaultDimensions` and `TestEdgeDefaultDimensions`.

#### Implementation
`DEFAULT_DIMENSIONS` is a `ClassVar[dict[str, str]]` declared on a `BaseModel` subclass. It is applied during the auto-Entity creation path inside `BaseModel.save()` — the branch that fires when `entity_id` is `None`.

Merge semantics: `DEFAULT_DIMENSIONS` provides the base. Any dimensions passed explicitly by the caller are merged on top. Explicit keys win over defaults for any shared key.

```python
# Pseudocode inside BaseModel.save() auto-creation path
base = dict(getattr(self.__class__, "DEFAULT_DIMENSIONS", {}))
caller_supplied = getattr(self, "_initial_dimensions", {})
dimensions = {**base, **caller_supplied}
Entity.objects.create(..., dimensions=dimensions)
```

**Edge default dimensions**: Edge types declare `default_dimensions` in `TapPluginConfig.edge_types`. At startup, `TapPluginConfig._register_edge_constraints()` loads these into `_EDGE_DEFAULT_DIMENSIONS_REGISTRY` in `tap_grid/constraints.py`. When an Edge is created, `Edge.save()` calls `get_edge_default_dimensions(edge_type)` and merges the result with any caller-supplied `_initial_dimensions` using the same explicit-wins rule.

**Prespecified-entity-id create path**: the TAP service layer also supports creating nodes and edges with caller-specified `entity_id` values (used by GRIFT imports). `WriteOperation.dimensions` carries caller-supplied dimensions into this path. `tap_grid/services.py` merges them with the type's defaults (`DEFAULT_DIMENSIONS` for nodes, edge-type `default_dimensions` for edges) using the same explicit-wins rule before creating the Entity row. The merge result matches the auto-creation path for the same inputs.

Default dimensions applied at creation are not enforced after that point. They may be changed or removed without a validation error.

#### Development

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-dimension-dc-1 | Defaults Applied On Create | Implemented | Creating a BaseModel instance whose class defines `DEFAULT_DIMENSIONS` populates those dimensions on the new `Entity`. | |
| req-grid-dimension-dc-2 | Defaults Are Not Mandatory | Implemented | After creation, default dimensions may be changed or removed without causing a validation error. | |
| req-grid-dimension-dc-3 | Explicit Wins on Merge | Implemented | When a caller supplies dimensions at create time, explicit keys override matching keys from `DEFAULT_DIMENSIONS`. Non-overlapping keys from both are present in the result. | |
| req-grid-dimension-dc-4 | Edge Default Dimensions | Implemented | Creating an `Edge` applies the `default_dimensions` registered for its edge type in `_EDGE_DEFAULT_DIMENSIONS_REGISTRY`, with the same merge semantics. Edge types declare `default_dimensions` in `TapPluginConfig.edge_types`. | |
| req-grid-dimension-dc-5 | Prespecified-Id Path Honors Merge | Implemented | Creating a node or edge with a caller-specified `entity_id` (e.g. via GRIFT import) merges `WriteOperation.dimensions` over the type's defaults using the same explicit-wins rule as the auto-creation path. | Closes a prior gap where the prespecified-id path ignored caller dimensions and edge-type defaults. |


#### Future

TAP should move toward a stricter future where every TAP-managed type defines at least one meaningful default dimension. In that future, dimension-less models or edge types should be treated as a design error to justify explicitly rather than an acceptable default.


### Querying a Dimension Key
----
RID: `req-grid-dimension-query-form`

Status: `Implemented`

**Read this before writing any Gryphon query that filters on a dimension.**

Dimension keys contain dots by house rule (`tap.cloud`, `git.host`, `deployment.environment.staging`),
and a dot in a Gryphon property path means "one level deeper". So a key must be addressed by bracket:

```
MATCH (n) WHERE n.dimensions["deployment.environment.staging"] IS NOT NULL RETURN n   -- correct
MATCH (n) WHERE n.dimensions.deployment.environment.staging IS NOT NULL RETURN n     -- wrong
```

The dotted form reads `dimensions -> deployment -> environment -> staging`. No such nested key
exists, so before the tap#781 fix it returned **zero rows with no error**: a clean, plausible, wrong answer. That is
tap#781 (observed 2026-09-22: `n.dimensions.tap.cloud IS NOT NULL` matched 0 accounts, and the
bracketed form matched 1). Backtick quoting (``n.dimensions.`tap.cloud` ``) is not in the grammar
and fails to parse.

**Ruled 2026-09-23 (tap#781, option a):** a dotted property path into `dimensions` is refused with
an error that names the bracketed form. Gryphon never tries the dotted string as one key first. A
reinterpretation would make one query text mean two things depending on the data, and a typo would
still answer with a silent zero. The refusal landed with the tap#781 fix (tap#783); the bracketed
form is the only correct one.

The rule counts **steps, not dots**: `dimensions` is a flat map, so a second step addresses nothing
however it is spelled. `n.dimensions["tap"]["cloud"]` and `n.dimensions["tap"].cloud` are refused
exactly like the dotted form. One step is legal in either spelling (`n.dimensions.dcom`,
`n.dimensions["dcom"]`). The engine-side statement of the same rule is
`req-grid-traversal-lang-envelope-paths-9` in `spec-grid-traversal-language.md`.

**Open when the id-keyed map lands.** Under the proposed `req-grid-dimension-reference` shape
(`{<uuid>: {"v": …, "src": …}}`), a dimension's value sits one level below its key, so reaching it
takes a second step. That shape therefore needs its own addressing form (by name resolved to id,
then the value), decided with that requirement; this rule does not decide it. What carries over is
the principle: a path that addresses nothing is refused, never answered with a silent zero.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-dimension-query-form-1 | Bracketed Form Matches | Implemented | `n.dimensions["<dotted key>"]` matches an entity carrying that key, for presence and for equality. | Tests `test_bracketed_dotted_key_is_not_null`, `test_bracketed_dotted_key_equality`, `test_bracketed_dotted_key_non_matching_value_is_empty` and `test_absent_bracketed_key_is_null_not_an_error` in `tap_grid/tests/test_gryphon.py::TestGryphonDimensionsMultiStep`. |
| req-grid-dimension-query-form-2 | Dotted Path Refused | Implemented | A property path of more than one step after `dimensions` raises a Gryphon error whose message names the bracketed form; no rows are returned. This applies identically to labelled scans, chains (node or edge), and labelless spine scans. | tap#781, fixed in tap#783. Tests `test_dotted_path_raises_naming_the_bracketed_form`, `test_dotted_path_raises_on_equality_too`, `test_three_segment_dotted_path_raises`, `test_multi_step_bracket_path_also_raises`, `test_mixed_bracket_then_dot_path_raises`, `test_type_scan_site_refuses_the_dotted_path` and `test_chain_site_refuses_the_dotted_path` in `tap_grid/tests/test_gryphon.py::TestGryphonDimensionsMultiStep`; boundary pin (one step stays legal) `test_single_dot_step_dimension_key_still_works`. The original two-resolver repair missed `_bare_spine_orm_path`; 2026-10-27 repair routes that third resolver through `_json_spine_inner_path`, pinned by `TestGryphonBareDimensionsMultiStep` and `test_bare_dimension_paths_are_refused_before_sql`. Service-created positive and observed-empty controls cover the bare path too. |
| req-grid-dimension-query-form-3 | Never Reinterpreted | Implemented | No query text is evaluated both as a whole key and as a nested path; the dotted form has no fallback. | Ruled 2026-09-23. Test `test_dotted_path_is_never_reinterpreted_as_the_whole_key` in `tap_grid/tests/test_gryphon.py::TestGryphonDimensionsMultiStep`. |
| req-grid-dimension-query-form-4 | Bracketed Key Is One Literal Key | Implemented | A bracketed dimension key is matched as one literal key, whatever characters it contains, including `__` and Django lookup names (`isnull`, `contains`, `regex`, `exact`, `gt`). The key reaches the database as a bound parameter, never as part of an `__`-joined ORM lookup string, on labelled scans, chains (node or edge) and labelless spine scans, for every comparison operator and for envelope `ORDER BY`. An absent key returns no rows, not an error. | tap#1125. The three resolvers return `_LiteralKeyPath`, lowered through `KeyTransform` by `_path_q` / `_path_ref` / `_path_order` in `executor.py`. Tests in `tap_grid/tests/test_gryphon_adjacent_defects.py`. Scope: the `dimensions` spine field only; JSON sub-keys inside a `data`-lane column are a separate `ROOT-1` sub-case. |


### Dimension Node
----
RID: `req-grid-dimension-dn`

Status: `Implemented`

#### Status Details
Implemented in `tap_grid/models.py` as `class Dimension(BaseModel)`. Tests in `tap_grid/tests/test_dimensions.py` under `TestDimensionNode`.

#### Implementation
`Dimension` is declared in `tap_grid/models.py` alongside `Edge` as a fundamental graph concept. It is a concrete `BaseModel` subclass with `ENTITY_TYPE = "dimension"`, a `name` field, a `description` field, and `DEFAULT_DIMENSIONS = {"tap.meta": "dimension"}`.

#### Development

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-dimension-dn-1 | Dimension Node Exists | Implemented | A `Dimension` model is declared in `tap_grid/models.py` as a `BaseModel` subclass with `ENTITY_TYPE = "dimension"`. | |
| req-grid-dimension-dn-2 | Dimension Nodes Tagged | Implemented | `Dimension` declares `DEFAULT_DIMENSIONS = {"tap.meta": "dimension"}`. | |
| req-grid-dimension-dn-3 | Dimension Node Carries Core Fields | Implemented | `Dimension` includes `name` and `description` fields. | |

#### Future
Confirm that dimension nodes should remain optional in the initial implementation.  
~~Define whether dimension nodes should eventually constrain specific inbound or outbound edge types. For the initial implementation, allow any inbound and outbound edges.~~ **Answered 2026-09-20 by `req-grid-dimension-no-edges`: nothing draws an edge to a dimension node.** The open question is closed in the restrictive direction; re-opening it means naming one edge type and one source type, not lifting the block.


## The 2026-09-20 Redesign

The requirements that follow were ruled on 2026-09-20 as design. **Their statuses have since
diverged, and the Requirements table at the top is the authority for each.** As of 2026-11-21
`req-grid-dimension-reference`, `req-grid-dimension-names`, `req-grid-dimension-knobs` and
`req-grid-dimension-core-vocabulary` are Implemented (migration `0012_dimensions_keyed_by_node`,
released in 0.4.0); node identity, no-edges and lifecycle are Approved for Development and not
built. Prose below that still says "proposed" or "not yet ruled" about the stored map predates
that build and is marked where it stands.

The reasoning — nine prior-art sweeps, the defects each one exposed, and the argument behind
every ruling — is preserved in
[doc-grid-dimension-prior-art.md](../../docs/misc/doc-grid-dimension-prior-art.md). That doc is
the *why*; these requirements are the *what*.

**The trial is `dcom` going first, alone.** Every other dimension key in the system
(`tap_cares`, `compliance`, `tap.meta`, `tap.graph`) stays exactly as it is until the trial
says something.

**Why the original design can change without contradicting its own reasoning.** The
`Background` section above rejected dimension-as-node *because of the edges* — "it would result
in a ton of edges, which would choke up the database". `req-grid-dimension-no-edges` removes
the edges. With the edges gone the objection that produced the JSON-map design no longer
applies. The section also predicted this: "we'll introduce the concept of a dimension node
because it's going to come in handy much sooner than I think."


### Dimension Node Identity
----
RID: `req-grid-dimension-node-identity`

Status: `Approved for Development`

A dimension's identity is an **assigned UUIDv7**, minted at first sight. The dotted name is a
**mutable label** carried on the node, not the thing that identifies it.

This extends `req-grid-dimension-dn`, which established the node but left identity resting on
the name. It applies the standing entity-id ruling (ids are assigned, never derived from a hash
of the thing's facts) to the vocabulary, and it is what makes a rename an edit to one field
rather than a migration across every entity that ever carried the key.

`Dimension` already declares `NATURAL_KEY = KEYLESS` with the reason "authored, not observed: a
dimension is vocabulary TAP declares, and its identity arrives in the GRIFT document that
declares it". Assigned identity is what that declaration implies; this requirement makes the
storage shape honour it.

#### Implementation

The node carries, at minimum:

| Field | Role |
| --- | --- |
| entity id (UUIDv7) | The identity. Assigned once, never changes, never derived from the name |
| `name` | The dotted label. Mutable. Human- and AI-facing only |
| `description` | What the dimension means, for a reader who has only the node |

`name` and `description` already exist on the model. This requirement changes what `name`
*means* (a label, not an identity), not what columns exist.

**Value nodes.** A closed-value axis may publish a node per value (`dcom` ships `dcom.design`,
`dcom.configuration`, `dcom.operation` alongside the axis node `dcom`). These are the
**published expansion** — the dictionary entry a reader consults — and deliberately **not** the
storage form; see `req-grid-dimension-reference`. An open-value key (any forge hostname, say)
publishes no value nodes at all, because minting a node per observed string is the
supernode extreme `req-grid-dimension-no-edges` exists to prevent.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-dimension-node-identity-1 | Identity Is Assigned | Approved for Development | A `Dimension` node's entity id is a UUIDv7 assigned at first sight and never derived from its name or description. | Applies the standing entity-id ruling to the vocabulary. |
| req-grid-dimension-node-identity-2 | Name Is Mutable | Approved for Development | Changing a `Dimension`'s `name` leaves its entity id unchanged, and leaves every entity referencing it correct without a data migration. | The cure for the Dublin Core / `javax`→`jakarta` failure mode. |
| req-grid-dimension-node-identity-3 | Value Nodes Are Expansion, Not Storage | Approved for Development | Value nodes published for a closed-value axis are documentation. No stored entity dimension references a value node's id. | Storage shape is fixed by `req-grid-dimension-reference`. |

#### Future

Whether an axis should *declare* that it is closed-value, and whether that declaration should
be checked against the value nodes it publishes, is unaddressed. Today the distinction is
convention.


### Nothing Draws an Edge to a Dimension Node
----
RID: `req-grid-dimension-no-edges`

Status: `Approved for Development`

`Dimension` declares `INBOUND_EDGES: ClassVar[list] = []` and `OUTBOUND_EDGES: ClassVar[list] =
[]`. No edge may originate at or terminate on a dimension node.

This is the load-bearing half of the redesign. Making a dimension a node is only safe because
nothing points at it: a key held by a large fraction of the grid, modelled with an edge per
holder, is a supernode by arithmetic. It is the objection this spec's own `Background` raised
("it would result in a ton of edges, which would choke up the database") and the objection that
makes graph-modelling guidance elsewhere refuse to promote low-cardinality attributes to nodes.

**Supersedes** the `req-grid-dimension-dn` Future note that said "for the initial
implementation, allow any inbound and outbound edges."

#### Implementation

The empty list is **absolute**, and that is a property of the existing constraint engine rather
than of this requirement:

- `tap_grid/constraints.py` `validate_edge()` implements a Permission Union — an edge is
  allowed if EITHER node OR edge-type constraints permit it, *unless explicitly blocked by the
  node*.
- Phase 1 of that function calls `_is_explicitly_blocked_outbound` /
  `_is_explicitly_blocked_inbound` and raises `InvalidEdgeError` **before** any union is
  computed; edge-type constraints cannot override it.
- `_is_explicitly_blocked_inbound` returns True exactly when the registered inbound constraint
  map is `{}`, and `_parse_constraint_list([])` yields `{}`.

So the declaration is enforced by a code path, not by prose. That distinction is deliberate:
this spec's own dotted-name grammar (`req-grid-dimension-em`) is declared and **not** enforced
anywhere, and live keys already violate it (`compliance`, `dcom`; `tap_cares` did until
unified-systems-com/tap#1659 renamed it `tap.cares`). A
documentary rule is a rule that is already broken and does not say so.

Two mechanisms that could have conflicted with a blanket block, and do not:

- **Batch membership is not an edge.** The batch is recorded on the spine (`Entity.last_changed_batch_id`
  and `Entity.last_observed_batch_id`) and on each history row's `batch_id`; the core
  `PRODUCED_BATCH` edge type targets `batch`, not `dimension`. GRIFT can import dimension nodes
  into a batch with inbound edges blocked.
- **No edge type in the tree names `dimension` as a source or target** as of this writing.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-dimension-no-edges-1 | Blocks Declared | Approved for Development | `Dimension` declares both `INBOUND_EDGES = []` and `OUTBOUND_EDGES = []`. | |
| req-grid-dimension-no-edges-2 | Inbound Edge Refused | Approved for Development | Creating any edge whose target is a dimension node raises `InvalidEdgeError`, including for an edge type whose own constraints are wildcard. | Negative test must use a wildcard edge type — a constrained one would pass for the wrong reason. |
| req-grid-dimension-no-edges-3 | Outbound Edge Refused | Approved for Development | Creating any edge whose source is a dimension node raises `InvalidEdgeError`, under the same wildcard condition. | |
| req-grid-dimension-no-edges-4 | Import Unaffected | Approved for Development | A GRIFT batch containing dimension nodes imports successfully with both blocks in place. | Guards the batch-membership finding above against regression. |

#### Future

**Dimension-to-dimension edges** are a foreseeable and deliberately unopened door: broader /
narrower, successor-after-rename, and an axis grouping its own values. The useful property is
that `INBOUND_EDGES = []` opens by **replacing the empty list with a map naming one edge type
and one source type** — which opens exactly one door and no others. The reverse ordering (ship
permissive, restrict later) cannot be done at all once edges exist, because restricting means
deleting data.

The reason not to open it now is that the dotted name already carries the axis-to-value
relationship, and an edge duplicating a fact the name carries is a second copy to keep in sync.
The edge becomes worth building when it carries a fact the name **cannot** — a rename successor
being the obvious first one.


### Entities Reference Dimensions by Id, With Provenance
----
RID: `req-grid-dimension-reference`

Status: `Implemented`

**No longer provisional.** Ruled 2026-11-12 by George (aws-build Q44b): this shape lands now, as the
minimal build the network and host dimensions need, ahead of the `dcom` trial, so real use can settle
the rest. The rulings it carries: declared-only (Q48a), names or ids at the edges (Q48a, Q48c), the
wire (Q48d), trusted derivation (Q48e, Q54 D3), migration provenance (Q48b), absence (Q46) and the
knobs (Q47, Q52a).

An entity's `dimensions` map is keyed by the **dimension node's uuid**, and each value is an
object carrying the dimension's value and how it got there:

```json
{
  "01a0c057-8f3d-70cd-b07c-c7523153be64": {
    "v": "configuration",
    "src": "declared"
  }
}
```

| Key | Meaning |
| --- | --- |
| `v` | The dimension's value: a plain **string** |
| `src` | How it got here: `declared` (the caller passed it) \| `default` (applied from `DEFAULT_DIMENSIONS` or an edge type's `default_dimensions`) \| `derived` (computed by some later process) |

#### Why the value is a string and not a value-node id

Value nodes only work for **closed** value sets. An open key — a forge hostname — cannot have a
node per value without minting a node for every string anyone observes. Supporting both shapes
would force every reader, query and migration to branch, which is worse than one shape that is
imperfect for the closed case.

**The accepted cost, stated plainly:** for a closed axis like `dcom`, the stored string
`"configuration"` and the published node named `dcom.configuration` are two copies of one fact
— the shape derive-a-fact-once exists to prevent. The justification is that the node is
*published documentation* and not a second authority, and that two storage shapes are worse.
This is the first thing the `dcom` trial should be asked about.

#### Why provenance is stored before anything reads it

Nothing reads `src` today. It is stored anyway because the asymmetry runs one way: a nested key
costs nothing now and a migration over every entity on the grid costs a great deal later. The
failure being pre-empted is a named one — Terraform's `default_tags` has no property recording
whether a tag came from the global default or the resource, and as a direct consequence there
is still no way to exclude one resource from a default tag. You cannot subtract what you cannot
distinguish.

If the trial shows nobody needs it, dropping a key nothing reads is cheap. That is the right
way round.

#### Amendment to `req-grid-dimension-em`

This requirement **conflicts with two constraints that requirement declares as Implemented**,
and says so rather than contradicting them quietly:

| `req-grid-dimension-em` constraint | Status under this requirement |
| --- | --- |
| Flat Object — "use a flat JSON object, not nested namespace objects" | **Amended.** The map is one level deep: uuid → object. It is still not a nested *namespace* tree, which is what the original constraint was guarding against. |
| Value Types — "allow values to be `string`" | **Amended.** The map's values are objects; the *dimension's* value (`v`) remains a string. |
| Namespaced Keys / Lower Case | **Moved.** These now describe the node's `name` field, not the entity map's keys. The map's keys are uuids. |
| GIN index / containment queries | **Unaffected.** JSONB containment is recursive, so `@> '{"<uuid>": {"v": "configuration"}}'` still matches. Asserted from containment semantics, not measured against this schema — the trial must confirm it. |

`DEFAULT_DIMENSIONS` is typed `ClassVar[dict[str, str]]` on every model that declares one; that
type changes with this requirement, which is part of why this was the largest piece of work in
the redesign. (Written while the requirement was `Proposed`; it is Implemented, see
`req-grid-dimension-reference-0`.)

#### Collectors hardcode dimension guids

A writer that is stamping a dimension already knows, at authoring time, which axis and which
value it means. It uses the **guid**, not a name lookup: a run-time name resolution adds a
lookup, a failure mode, and a dependency on the *current* spelling — which
`req-grid-dimension-node-identity` just made mutable. Hardcoding the guid is what makes the name
safe to rename.

The trade is legibility, mitigated by a comment naming the dimension beside the guid. The
comment is documentation of a fact the guid already fixes; the guid remains the authority and
the comment cannot silently become one.

#### ANSWERED — the trial cannot half-migrate one column

**Answered 2026-11-12 by `req-grid-dimension-reference-0`: the whole map was migrated at once
(the first candidate below).** The text is kept for the reasoning.

`dcom` going first, alone, is the right size of trial for a *vocabulary*. But the entity
`dimensions` map is **one column shared by every key**, so "dcom moves, nothing else does"
produces a map with uuid-keys and name-keys side by side:

```json
{
  "01a0c057-8f3d-70cd-b07c-c7523153be64": {"v": "configuration", "src": "declared"},
  "tap.meta": "dimension"
}
```

Every reader, every containment query and every merge would then have to branch on "is this
key a uuid or a name?", and a value would be sometimes a string and sometimes an object. That
is two storage shapes in one column — the exact thing `req-grid-dimension-reference`'s own
reasoning rejects for values.

A second, sharper instance of the same problem: `Dimension` itself declares
`DEFAULT_DIMENSIONS = {"tap.meta": "dimension"}`, so under this requirement a dimension node's
own dimensions reference the uuid of the `tap.meta` dimension node — which is itself a
`Dimension`. The `tap.meta` node must exist before any dimension node can be created,
including itself.

Three candidate resolutions, none ruled:

1. **Migrate the whole map at once** and keep the *behaviour* trial scoped to dcom — the shape
   change is all-or-nothing, the learning is still dcom-only.
2. **Accept a dual-read window** with one declared reader function that normalizes both shapes,
   so exactly one place branches, plus a deadline after which the old shape is refused.
3. **Bootstrap `tap.meta` first** as a genesis node created below the normal creation path,
   the way other roots-of-trust are handled.

This had to be settled before `req-grid-dimension-reference` moved past `Proposed`, and was
(`req-grid-dimension-reference-0`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-dimension-reference-0 | Migration Shape Ruled Before Build | Implemented | Ruled 2026-11-12 (aws-build Q48b, Q50a, Q54 D1): migration `0012_dimensions_keyed_by_node` re-keys every row through the dimension declarations in the installed seed documents, read by the migration's own frozen reader (it runs before boot imports any Dimension row; the runtime table it once shared retired with `req-grid-dimension-reference-8`), `src` `default` where the value equals the type's current default and `declared` otherwise; a key no seed declares stops the migration before anything is written, naming every such key and the types carrying it (`RuntimeError: dimension keys with no declared Dimension node (seed them in their plugin's or core's dimension.grift.json; nothing is minted): 'k' on t1, t2; ...`). The one normalizing reader is `tap_grid.dimension_names.view`. **Upgrade order (aws-build Q59 D7):** the aws_core release carrying the Q56 key renames (`tap.cloud` to `tap.computing.cloud`, `aws_account` to `aws.account`, `aws_region` to `aws.region`) and computing_core's seed must be installed and migrated before this release's `migrate`, or this migration stops on the old names. | `tap_grid/migrations/0012_dimensions_keyed_by_node.py` and its tests, both deleted at the 0.6.0 reset (`req-boot-reset-baselines`): no supported database predates the re-keying. |
| req-grid-dimension-reference-1 | Keyed by Node Id | Implemented | An entity's `dimensions` map is keyed by dimension node uuid, never by dotted name. The shape is structural: `Entity.save` refuses any map whose keys are not Dimension node ids (live or retired: this is shape, not resolution, so a row stamped before its dimension retired stays writable, while a new value must resolve to a live node, `req-grid-dimension-reference-9`) or whose values are not exactly `{"v": <string>, "src": declared\|default\|derived}` (`dimension_map.refuse_unstored_shape`). | `tap_grid/dimension_map.py::stamp`, `::refuse_unstored_shape`; `tap_grid/models.py::Entity.save`; `tap_grid/tests/test_dimension_map.py::TestEntitySaveRefusesAnyOtherShape`. |
| req-grid-dimension-reference-2 | Value Is a String | Implemented | The `v` member is a plain string. No stored value is a value-node id. | `dimension_map._entry`. |
| req-grid-dimension-reference-3 | Provenance Recorded on Merge | Implemented | The merge in `req-grid-dimension-dc` records `src` per key: `default` for a key supplied by `DEFAULT_DIMENSIONS` or an edge type, `declared` for a caller-supplied key. Explicit-wins is unchanged, including an empty caller value (#712), and a caller key overriding a default records `declared`. | `dimension_map.stamp`, used by `BaseModel.save`, `Edge.save` and the service pipeline's pre-specified-id create; `test_dimension_map.py::TestProvenance`. |
| req-grid-dimension-reference-4 | Containment Query Still Works | Implemented | A containment query matches by node uuid and value: `{<uuid>: {"v": <value>}}` (`dimension_names.containment`), served by the existing GIN index on `dimensions`. | `grift/exporter.py` selection. |
| req-grid-dimension-reference-5 | Names Resolve From Live Rows, Never a Query Per Dimension Per Write | Implemented | Amended by aws-build Q48a: a declaration or caller map may key by dimension name or node uuid. Amended by unified-systems-com/tap#1188 (aws-build Q67c): a name resolves through the live vocabulary (`req-grid-dimension-reference-9`), a per-process table of the Dimension rows checked current once per scope, never a query per dimension per write, and never minted. | `tap_grid/dimension_names.py::declared`. |
| req-grid-dimension-reference-6 | The Wire | Implemented | GRIFT envelope `dimensions` take a name or uuid key with a string value (stored `declared`) or `{"v": <string>, "src": declared\|derived}`. A `src: default` entry in a document is dropped and the grid re-stamps the type's own defaults, so an export re-imports cleanly (aws-build Q59 D4); a direct service-layer caller passing `src: default` is refused. `src: derived` is kept only inside `collector_derivation_scope()`, which only the in-process collector runner enters (a source-scan test pins the one caller); from document content, the HTTP API or a portable import it is reset to `declared`. An undeclared dimension or a value outside a bounded one fails preflight. Export writes the stored shape. | `grift/importer.py` (`collector_derivation_scope`, envelope validation, `_settled_dimensions`); `tap_cares/run_context.py` (`CollectionContext.submit_grift`) enters the scope; `schemas/grift-document.schema.json`; `test_dimension_map.py::TestTheWire`. |
| req-grid-dimension-reference-7 | Absence | Implemented | The rule for the service layer. A GRIFT document, which is format "1" (format "0" is refused), follows `req-grid-flip-nested` rule 12 instead (Proposed): there a `nodes` or `edges` write removes only the keys its own source owns, a `replaces` record takes the map whole, an `updates` record removes only the keys it names in `remove`, a null key is refused, and a write with no source that would set or remove a key is refused. For the service layer, this extends `req-grid-node-observation` to the map (#714; aws-build Q46): a missing key is unasserted and null is never stored. No core service verb writes dimensions today: a service replace or patch verb handed a dimensions map refuses it rather than dropping it. The rules any verb that writes them must use are the `dimension_map` helpers. `dimension_map.supplied` treats a supplied map as authoritative for the caller's values, with `{}` clearing them, and re-merges the type's defaults under it, `src: default` (aws-build Q59 D6). `dimension_map.patch` leaves an omitted key unchanged and removes a null key. `dimension_map.rederive` replaces only a `derived` (or absent) value, never a `declared` or `default` one. None of these is the GRIFT rule, which is rule 12. | `dimension_map.supplied`, `patch`, `rederive`; `grift/importer.py::_sync_spine_for_replaced_nodes`; `test_dimension_map.py::TestAbsence`. GRIFT follows `req-grid-flip-nested` rule 12 (Proposed, not built; Issue# 2066 - tap). This criterion stays the rule for the service layer. |
| req-grid-dimension-reference-8 | Static Vocabulary Table (temporary) | Retired | Retired 2026-11-13 by unified-systems-com/tap#1188 (ruled aws-build Q67c: "drop the seed [table], we should just seed dimensions at boot from the files themselves"); replaced by `req-grid-dimension-reference-9`. It was a WORKAROUND: names and every write-time knob resolved through a table built, without a database, from core's and every installed plugin's GRIFT seed documents, because plugin Dimension rows landed only in boot's seed-plugin steps, after `migrate`. Boot now imports every installed plugin's dimension bundle before any other population step (`req-boot-phases-5`), so the rows are there to read. Migration `0012_dimensions_keyed_by_node`, which runs before boot, keeps a frozen copy of the seed reading for itself (`req-grid-dimension-reference-0`). | Retired. |
| req-grid-dimension-reference-9 | Names and Knobs Read Live Dimension Rows | Implemented | unified-systems-com/tap#1188, ruled 2026-11-13 (aws-build Q67c). A name or id resolves to the one **live** Dimension node carrying it, and every write-time knob (`values`, `empty_is_meaningful`, `usable_in_keys`) is read from that row: a retired (tombstoned) node stops resolving, and an edit to a row's knobs is enforced on the next write. A grid with no Dimension rows (a write before boot ran: a fresh database, a command on a fresh grid) refuses every dimension (`UnknownDimension`); nothing is minted. `import_plugin_grift` therefore imports the vocabulary itself, through boot's op, before a plugin's bundles, so it works on a fresh grid (`req-tap-plugin-load-v0-upsert-7`, aws-build Q69b). **Cost:** the rows are held per process as one table (`tap_grid.live_dimensions`); each use checks it is current with one aggregate over the dimension spine rows (count, version sum, latest update), so another process's write is seen, and inside a scope (an HTTP request, a GRIFT import, a `write_batch`, a Search or raw Gryphon read) the check runs once, on first use, never once per dimension per row. A Dimension node written or retired in this process clears the table at once (model signals, and the tombstone path, which is a queryset update), so the next use in the same scope reloads it, before commit. The check and the reload are grid metadata reads, so a Gryphon SQL capture leaves them out (`req-grid-traversal-exec-sql-capture-6`). **A document's own declarations:** a GRIFT import resolves the Dimension nodes the document declares (in batches not already imported) over the live table, by id, before their rows exist, so core's bundle can stamp `tap.meta` on the node that declares it (the bootstrap question raised under the open question above) and a plugin bundle can declare and use a dimension at once; an already-imported batch declares nothing new, so a retired node stays retired on a re-boot. **Judged when written:** a Dimension node whose name another live node carries is refused (`DuplicateDimensionName`), and so is a wrong-typed knob (`InvalidDimensionKnob`), at import or service write; a row that bypassed that check fails the table's load naming the node, so a malformed knob never reads as open or true; two live ids that still share a name make that name ambiguous (`AmbiguousDimension`), not the whole vocabulary. A renamed node keeps its id and resolves under its current name only. | `tap_grid/live_dimensions.py`; `tap_grid/models.py::Dimension.validate`; `grift/importer.py::_grift_import_impl`; `tap_grid/tests/test_live_dimensions.py`; `tap_grid/tests/test_dimension_names.py::TestOnlyLiveNodesResolve`. |
| req-grid-dimension-reference-10 | One Live Node Per Name, Kept by the Database | Implemented | Owner ruling 2026-12-29: duplicate dimension names are prevented by a uniqueness constraint (the choice T3 under `req-grid-dimension-tabled` left open). The Dimension table carries a unique constraint on `name` over live rows (`tap_dimension_live_name_unique`, where `spine_deleted_at` is empty, `req-grid-entity-spine-copies`), so a retired node's name is free and a renamed node keeps its id. The model's own check (`-9`, *Judged when written*) still runs first and names the node that holds the name; it reads and then writes, so two writers at once can both pass it, and the constraint is what decides. A write the constraint refuses surfaces as `DuplicateDimensionName` on create, rename and GRIFT import, never as a bare database error, and leaves the caller's transaction usable. Matching is exact: no case folding and no treating `-` and `_` as equal. TAP 0.10 starts only on a fresh grid (`req-boot-schema-floor`), so the migration adds the constraint and reconciles no rows. The constraint is part of the type's definition, so dimension moves to model version 2 (`req-grid-entity-model-version`); the step changes nothing a record asserts, and a version-1 GRIFT document imports unchanged. | `tap_grid/models.py::Dimension.Meta`, `::Dimension.save`; `tap_grid/migrations/0006_dimension_live_name_unique.py`, `0007_dimension_version_2.py`; `tap_grid/model_links.py`; `tap_grid/tests/test_live_dimensions.py::TestOneLiveNodePerNameIsKeptByTheDatabase`. |

#### Future

The `src` vocabulary is three values because three were foreseeable. A fourth — "inherited from
a container" — is plausible once containment cascades are exercised, and would be an additive
enum change rather than a shape change.

Namespace-prefix search ("everything under `dcom.*`") becomes **two-phase** under this
requirement: resolve names to ids, then query the id set. That is an accepted cost of keeping
`.` as the delimiter, and it is only acceptable while identity lives on the id — if identity
ever leaks back onto the name, it becomes sharp. The related guardrail worth adopting if the
dotted grammar is ever enforced is that a name should not coincide with a namespace, because
the `.` in `git.host` and the `.` in a value like `github.com` are the same character meaning
two different things.


### Dimension Names at the Edges
----
RID: `req-grid-dimension-names`

Every surface that reads `Entity.dimensions` speaks dimension **names**: a Gryphon
`n.dimensions["tap.cloud"]` predicate, an export selection (`export_grift --dimension k=v`), and a
node's read envelope, which every return layer, the graph panel's `dimension_match` nesting and the
table panel's `['dimensions', key]` field paths consume. Storage is moving from name keys to
dimension-node uuids (`req-grid-dimension-reference`, unified-systems-com/tap#711). This
requirement puts one resolver, `tap_grid.dimension_names`, between the two, so that move changes
the resolver and nothing at the surfaces.

**The stored shape** keys by node uuid with `{"v", "src"}` values (`req-grid-dimension-reference`).
The resolver maps names to uuids through the live vocabulary (`req-grid-dimension-reference-9`):
a per-process table of the live Dimension rows, checked current once per scope, so no lookup is a
query of its own.

A name resolves only to a **live** Dimension node. Nodes are seeded,
never created on demand (ruled 2026-11-12, aws-build Q48a), because minting on first sight is how a
vocabulary fills with misspellings, exactly as tags do. A name with no node is refused, naming it;
a name declared by two nodes is refused, naming both (the database keeps one live node per name, `req-grid-dimension-reference-10`; two declarations in a document that has not landed can still share one).

Declarations (`DEFAULT_DIMENSIONS`, an edge's `default_dimensions`) are names today and are read by
name by the domain-article guard (`tap/domain_articles.py`), a static source scan with no database.
When declarations may also carry uuids, that guard needs a uuid-to-name lookup from the plugins'
seed documents; that lands with the storage flip.

| RID | Name | Status | Notes | Trace |
| --- | --- | :---: | --- | --- |
| req-grid-dimension-names-1 | One Resolver | Implemented | `tap_grid.dimension_names` is the only code that maps a dimension name to its stored key (`storage_key`), builds a containment fragment for a name and value (`containment`), or turns a stored map into `{name: value}` (`view`). Gryphon's dimension key compile, the GRIFT export selection and the read envelope's `dimensions` go through it. | `tap_grid/dimension_names.py`; `executor.py::_json_spine_inner_path`; `grift/exporter.py` selection; `grift/subgraph.py::build_spine_surface`. Tests in `tap_grid/tests/test_dimension_names.py`. |
| req-grid-dimension-names-2 | Resolution Runs No Query Per Lookup | Implemented | `storage_key(name)` is the live node's uuid, `containment(k, v)` is `{<uuid>: {"v": v}}` and `view(m)` is `{name: v}` (a key with no live node, a retired dimension's, shown as itself), all through the live vocabulary: inside a scope any number of lookups cost one currency check, not a query each (amended by unified-systems-com/tap#1188). | `tap_grid/tests/test_dimension_names.py`. |
| req-grid-dimension-names-3 | Names Resolve to Declared Nodes Only | Implemented | `resolve(name)` returns the uuid of the one live node carrying the name (a live node's uuid resolves to itself; a retired one's does not); none raises `UnknownDimension`, several raise `AmbiguousDimension` naming every id. Nothing is minted. A Gryphon query naming an undeclared or ambiguous dimension is refused naming it (Q48c). | `tap_grid/tests/test_dimension_names.py`. Ruled 2026-11-12 (aws-build Q48a, Q48c). |

### Dimension Knobs
----
RID: `req-grid-dimension-knobs`

A dimension's settings are **named fields on its node, one per knob**, not a list of role strings
(ruled 2026-11-12, aws-build Q51 and Q52a). Each knob gets its own type, default, schema validation
and requirement row, and a misspelled knob fails validation, where a misspelled role string would
sit unread. The first two:

- `values`: a list of strings, or null. A list makes the dimension **bounded**: only those values are
  accepted. Null leaves it **open**: any string is accepted (ruled aws-build Q47: "if it's there,
  that's the scope, if it's not then it's open").
- `usable_in_keys`: a boolean, default false. A type may name the dimension in its `NATURAL_KEY` only
  when it is true.
- `empty_is_meaningful`: a boolean, default false (aws-build Q59 D5). An empty value is refused unless
  it is true, in which case `""` means observed empty. It declares eligibility; it does not make the value immutable on a row, which is a
  separate rule decided per type (unified-systems-com/tap#1186).

No knob is named `natural_key`: that name is the spine column (`req-grid-entity-natural-key-19`), and
the output-only guard scans core for it. Later knobs, each its own field: `security_scope`, a value
shape check (unified-systems-com/tap#1181), the vocabulary fields of #709 (`owner`, `status`,
`superseded_by`, `boundaries`), and immutability (#1186).

| RID | Name | Status | Notes | Trace |
| --- | --- | :---: | --- | --- |
| req-grid-dimension-knobs-1 | Knobs Are Named Fields | Implemented | `Dimension.values` (JSON, null by default) and `Dimension.usable_in_keys` (boolean, false by default), both in `FIELD_CRUD_SCHEMA`. No field is named `natural_key`. | `tap_grid/models.py::Dimension`; migration `0011_dimension_knobs`; `tap_grid/tests/test_dimension_knobs.py::TestKnobs`. |
| req-grid-dimension-knobs-2 | Bounded or Open | Implemented | `values` is a list of unique non-empty strings or null. `Dimension.accepts(v)` (and the live vocabulary's `LiveDimension.accepts`, read from the row) is true for any string when `values` is null and only for a listed value otherwise. Every write refuses a value outside a bounded dimension. | `Dimension.is_bounded`, `Dimension.accepts`; `test_dimension_knobs.py::TestKnobs::test_a_values_list_bounds_the_dimension`. |
| req-grid-dimension-knobs-3 | Key Eligibility Is Declared | Implemented | A type naming a dimension in its `NATURAL_KEY` (`dimension:<name>`, `req-grid-entity-natural-key-28`) requires that dimension's `usable_in_keys` to be true; resolving the entry refuses it otherwise, naming the dimension and the type (`req-grid-entity-natural-key-29`). | Field: `Dimension.usable_in_keys`; `tap_grid/natural_key.py::key_dimension`; `tap_grid/tests/test_dimension_natural_key.py`. |
| req-grid-dimension-knobs-4 | Empty Is Meaningful Only Where Declared | Implemented | `Dimension.empty_is_meaningful` (boolean, default false; ruled 2026-11-13, aws-build Q59 D5). An empty value is refused on every write, a declared default included, unless the dimension's knob is true; then `""` is stored as observed empty. Seeds do not set it yet. | `tap_grid/models.py::Dimension`; migration `0013_dimension_empty_is_meaningful`; `dimension_map._refuse_meaningless_empty`; `test_dimension_map.py::TestEmptyIsMeaningful`. |

### Core Dimension Vocabulary
----
RID: `req-grid-dimension-core-vocabulary`

Core stamps four dimension keys of its own: `tap.meta` (on every Dimension node and on the keystone),
`tap.graph` (core's web records, `tap_web/dimensions.py`), `tap.cares` (the CARES app's
own models, `tap_cares/models.py`) and `tap.time` (what a row's event time means, `req-grid-entity-event-time` in
`spec-grid-entity.md`). Dimensions are declared, never created on demand (aws-build Q48a), so core
declares these in `tap_grid/data/dimensions.grift.json`, with ids fixed once and the same on every grid:

| Key | Dimension node id |
| --- | --- |
| `tap.meta` | `01a1d14c-d80b-725d-8002-eb0b3e272f1d` |
| `tap.graph` | `01a1d14c-d80b-725d-8002-eb0c8e7f34c6` |
| `tap.cares` | `01a1d14c-d80b-725d-8002-eb0d87d7f8e5` |
| `tap.time` | `01a204b6-0849-7423-abd9-057751147689` |

`tap.cares` was first declared under the undotted name `tap_cares` (aws-build Q50c). On 2026-12-04 the owner ruled it renamed `tap.cares` for every CARES model at once, with its node id kept (unified-systems-com/tap#1659), which puts it under the `tap.` prefix core's other keys carry. As with `tap.time`, there is no upgrade path: the seed batch is skipped by its id on a database that already imported it, and such a developer database is reloaded. The app label `tap_cares`, its program actor names and its logger names are not the dimension and did not change.

#### The `tap.time` dimension

`tap.time` says what a row's event time means. Its value is the kind of time the row's `event_start`
states, never a timestamp: the start and the end are typed columns on the entity row. It is
**bounded**: `values` lists `occurred`, `created`, `first_seen` and `published`. It is the first
dimension the **grid itself derives**: the save writes it, source `derived`, from the type's
event-time declaration, and a value for it from any writer is refused (`dimension_map.GRID_DERIVED`;
`req-grid-entity-event-time` rule 3). Ruled 2026-11-22 by the owner, recorded on Issue# 1284 - tap.

It was first named `time`. On 2026-11-23 the owner ruled it renamed `tap.time`, its value nodes `tap.time.<value>`, with every node id kept (Issue# 1284 - tap), which puts it under the prefix core's other dotted keys carry. The name changed before any grid was created on it, so there is no upgrade path: the seed batch is skipped by its id on a database that already imported it, and such a developer database is reloaded. Only `tap.time` is the grid-derived, writer-refused name. The bare name `time` is not reserved: a plugin may declare a dimension called `time` and write it like any other.

Each value has a description node of its own, named `<dimension>.<value>`, the form the `dcom`
plugin's bundle already uses (`dcom.design`, `dcom.configuration`, `dcom.operation`). A description
node is published documentation of one value. It is not a key any entity carries.

| Node | Dimension node id | Meaning | Counterpart in a published vocabulary |
| --- | --- | --- | --- |
| `tap.time.occurred` | `01a204b6-0849-7423-abd9-057808fc29d4` | When the thing happened in the world | None in a formal code list. The default time field of event schemas: OCSF `time`, Elastic Common Schema `@timestamp`, CloudEvents `time`, W3C PROV-O `atTime` |
| `tap.time.created` | `01a204b6-0849-7423-abd9-057982f73384` | When the thing came to exist | ISO 19115-1 `CI_DateTypeCode` `creation`; Dublin Core `created` (ISO 15836-2); DataCite `Created` |
| `tap.time.first_seen` | `01a204b6-0849-7423-abd9-057a95944063` | When a source first observed the thing | None in a formal code list. A field name in security schemas: STIX `first_seen` and `first_observed`, OCSF `first_seen_time` |
| `tap.time.published` | `01a204b6-0849-7423-abd9-057b1c525f3c` | When its author issued it or made it public | ISO 19115-1 `CI_DateTypeCode` `publication`; Dublin Core `issued` (ISO 15836-2); DataCite `Issued` |

The five nodes are a second batch in core's seed with its own fixed id, because a seed batch a
grid has already imported is skipped: adding them to the first batch would never reach an existing
grid.

Why these four and no published list. No ISO, ANSI or W3C code list covers what a timestamp means
across security, infrastructure and document records (one research pass over primary sources on
2026-11-22, 21 opened and 5 not; the summary is on Issue# 1284 - tap). The two code lists that label
a typed date, ISO 19115-1 `CI_DateTypeCode` and DataCite `dateType`, are for documents and datasets
and have no term for an event occurring or a first observation. Vocabularies that take any string
for a new term (DataCite `Other`, MODS `dateOther`, the timeline tool plaso) document the decay that
follows. A small list that is declared, with each addition a declared node, is what held up.

| RID | Name | Status | Notes | Trace |
| --- | --- | :---: | --- | --- |
| req-grid-dimension-core-vocabulary-1 | Core Declares Its Keys | Implemented | Every dimension key a core module stamps has a node in core's seed with a fixed UUIDv7, and every node in the seed names a key core stamps or describes one value of such a key (`<key>.<value>`, for a bounded key). Names resolve from the live rows boot imports from it (`req-grid-dimension-reference-9`). |
| req-grid-dimension-core-vocabulary-2 | Core's Nodes Land at Every Boot | Implemented | Every boot imports the seed as its first grid write, before every installed plugin's dimension bundle and any other population step, once per grid (the seed batch's id), so a grid carries Dimension rows for `tap.time` and its four value descriptions as well as for `tap.meta`, `tap.graph` and `tap.cares` (aws-build Q63; amended by unified-systems-com/tap#1188, aws-build Q67c, to lead the plugins' dimension bundles in the same phase; `req-boot-phases-5` in `spec-tap-boot-v0.md`). | `tap_boot/orchestrator.py::_phase_core_vocabulary`; `tap_boot/tests/test_orchestrator.py::TestCoreVocabulary`. | `tap_grid/data/dimensions.grift.json`; `tap_grid/tests/test_dimension_knobs.py::TestCoreVocabularySeed`. |

#### Future

Undecided, and not needed until a term beyond the four is:

- **How a plugin adds a value to a bounded list another bundle owns.** `values` is one field on one
  node, and core owns the `tap.time` node; a plugin's bundle may not redeclare a node core declares
  (aws-build Q85a). Nothing today lets a second bundle extend the list.
- **A `time_core` plugin**, started when a fifth term is needed, as the home for the wider
  vocabulary and its mapping to the ISO 19115-1 and Dublin Core terms. The dimension and the four
  starting terms stay in core's seed, because the grid derives the value itself and so needs the
  dimension on every grid.
- **The declaration's static check.** A model's declared kind is checked in its class body against
  a tuple in `tap_grid/event_time.py` that a test holds equal to the seed. A fifth term has to be
  accepted there too, or that check has to read the dimension.

### Dimension Lifecycle Rides Node History
----
RID: `req-grid-dimension-lifecycle`

Status: `Approved for Development`

A dimension node is a spine node, so it carries history: all concrete `BaseModel` subclasses get
history tracking via the `HistoricalRecords` manager declared on the abstract `BaseModel`. Rename
and deprecation are **reads of that timeline**, not new machinery.

This is deprecation infrastructure other vocabularies had to hand-build. A semantic-convention
rename elsewhere required inventing a schema-file format plus a dual-emit opt-in so consumers
could migrate; TAP gets the timeline because the dimension is a node.

#### The boundary, stated precisely

| Question | Answered by | Read |
| --- | --- | --- |
| What did this key mean in March? When was it renamed, deprecated, and by whom? | The **dimension node's** history | One node's timeline |
| Did *this entity* carry that key in March? When did it gain it? | The **entity's** history | That entity's timeline |

The node's history is **the key's life**. Whether a given entity ever carried it is the
**entity's** history — a separate read, against a different object.

Conflating the two is how a deprecation appears handled when it is not: the node's timeline
says "deprecated, superseded by X" and a reader concludes the entities moved, because the
reassuring record exists. Nothing in the node's timeline says anything about any entity. Two
reads, always.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-dimension-lifecycle-1 | Rename Is Recorded | Approved for Development | Changing a dimension node's `name` produces a history record carrying the prior name and the actor. | Uses existing history; no new mechanism. |
| req-grid-dimension-lifecycle-2 | Deprecation Is Three-State | Approved for Development | A deprecated dimension records a successor, an explicit "no successor" (deliberately removed), or says nothing (not deprecated). Absence of a successor must not render as "removed with no successor". | Three states, never two. Carrier not yet chosen — see Future. |
| req-grid-dimension-lifecycle-3 | Two Reads Are Distinct | Approved for Development | Any surface reporting a dimension's lifecycle states which object it read. A node-history read must not be presented as evidence about entity membership. | Documentation and API-surface obligation, not a data-shape one. |

#### Future

The carrier for the deprecation state is **undecided**: a field on the node, a value in the
node's own dimensions map, or a successor *edge* — which is currently blocked by
`req-grid-dimension-no-edges` and is the strongest candidate for the one door that block might
later open, since a rename successor is a fact the dotted name cannot carry.

A **usage back-index** — "what currently carries this dimension?" — is the natural companion to
a deprecation and is not specified here. Elsewhere it is the mechanism that turns the blast
radius of a vocabulary change from a guess into a query. It is a read over the existing GIN
index rather than new storage.


### Deliberately Tabled Dimension Capabilities
----
RID: `req-grid-dimension-tabled`

Status: `Proposed`

Four capabilities were raised on 2026-09-20 and **deliberately deferred**. They are recorded as
decisions with reasoning so they are not re-proposed as if new, and so that the conditions under
which each should be revisited are written down rather than remembered.

#### T1 — No mandate

Dimensions are **not** made mandatory.

The evidence is a public-record failure at scale: a biological-sample repository with 6.6
million records, metadata mandatory, and no structural validation, produced **15% of fields
using names absent from its own data dictionary** and **only 27% of Boolean values valid**
(arXiv:1708.01286). Mandating presence without validating correctness manufactures a
declaration that exists and is false — which is worse than a missing one, because nobody goes
looking for the thing the record says is handled.

The same split shows up in product form elsewhere: a cloud tag-policy service explicitly cannot
enforce that a tag *exists*, so presence enforcement has to live in a separate policy denying
the create call. Presence and correctness are two problems and need two mechanisms.

`req-grid-dimension-dc`'s own `Future` section argues toward a stricter world where a
dimension-less type is a design error. T1 does not delete that ambition; it declines to act on
it **before there is a validator**, because a mandate without a validator is the outcome above.

**Revisit when:** a dimension-key validator exists and is enforced in a code path — not in
prose.

#### T2 — No general-purpose delete-by-dimension

Instead: **custom per-case deletion functions**, with AWS account teardown as the first
canonical example.

Selection and deletion authority are kept apart deliberately elsewhere: labels select,
ownership references govern cascade, and they are different mechanisms because a label is a
*view* over a set and a view is not a mandate to destroy its members. A delete-by-label
primitive turns every accidentally-broad selector into a data-loss event, and selectors are
broad by nature — that is what they are for.

TAP already models this separation from the other direction: `CONTAINMENT_EDGES` is a dedicated
cascade declaration, explicitly *not* a flag inside `OUTBOUND_EDGES`, which is edge permission
only (`req-grid-service-delete-cascade`). Delete-by-dimension would reintroduce exactly the
conflation that declaration exists to avoid.

**Revisit when:** three or more per-case deletion functions exist and are observed to share a
common shape — at which point the abstraction is discovered rather than guessed.

#### T3 — No namespace reservation needed

Core's dimension nodes land at boot and a plugin cannot overwrite an existing node. **First-mover
occupancy replaces a reserved prefix.**

What makes this work is the **immutability of an existing node — structural — not the prefix —
documentary**. A reserved-prefix convention is a rule that must be remembered; an existing node
is a fact that must be contended with. TAP gets the coordination point for free because the
node *is* the registry entry.

**Occupancy is necessary and NOT sufficient. Until the 2026-12-29 ruling, name uniqueness was an unclosed gap; this paragraph and the two after it record that earlier position.**
When this section was written, `Dimension.name` was a plain `CharField(max_length=255)` with no
uniqueness constraint at the model or database layer. First-mover occupancy stops a plugin
**overwriting** core's node; it does not stop a plugin **creating a second node with the same
name and a different uuid**. The gap is now closed; see *Closed* below.

`req-grid-dimension-node-identity` is what makes that newly possible. While the name *was* the
identity, a duplicate name was by construction the same dimension. Once identity is the uuid,
two distinct dimensions may carry the label `dcom` and nothing structural objects — the very
ambiguity assigned identity exists to remove, reintroduced one level up. Any surface that
resolves a dimension by name (a human reading a node, an AI helper answering "which dimension
is this?") becomes ambiguous, even though no *write* path resolves by name
(`req-grid-dimension-reference-5`).

"The node already exists" is a **presence** test standing in for a **uniqueness** claim it
cannot support. The conclusion — no reserved prefix is needed — survives, because a prefix
would not have prevented duplicate names either. The reasoning that occupancy alone is
sufficient does not.

**Closed (owner ruling 2026-12-29):** the three options were a uniqueness constraint on
`Dimension.name`, a name-collision check on the GRIFT import path, or an explicit ruling that
duplicate names are permitted and name-based lookup is therefore never authoritative. The owner
chose the uniqueness constraint. It is built as `req-grid-dimension-reference-10`: one live
Dimension node per name, kept by the database, with the named refusal (`DuplicateDimensionName`)
on create, rename and GRIFT import. A retired node's name is free. No namespace is reserved: the
title of this section stands. Raised by the Codex review seat on PR# 715 - tap.

**Revisit when:** the no-overwrite property changes, a plugin is observed shipping a node that
shadows a core one, or names that differ only in case or in `-` and `_` are observed causing
confusion (matching is exact today).

#### T4 — The second map, raised and parked

The labels-vs-annotations split found elsewhere — one key grammar, two stores, differing on
whether the value is indexed — exists because people inevitably want to attach load-bearing
data that is not a search key, and forcing that into the selectable store either bloats the
index or corrupts the grammar.

TAP may need the same split. It does not need it yet.

**Revisit when:** someone first wants to put something **structured** — an object, a list, a
blob — in a dimension value. That request is the second map asking to be born. Note the
awkwardness it will arrive with: `req-grid-dimension-reference` already puts a nested object in
the map, so "values are strings" is no longer a clean line to hold, and the argument will be
harder to hear than it would have been. Watch for the **intent** — a value that is data rather
than a label — not for the shape.

(Distinct from, and neither advanced nor blocked by, the draft "pocket dimension" overlay
concept in `spec-grid-dimension-pocket-BACKLOG.md`, which is an isolation mechanism wearing the
same word.)

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-dimension-tabled-1 | Tabling Is Recorded, Not Implied | Proposed | Each tabled capability carries its reasoning and an explicit revisit condition in this spec. | The requirement is satisfied by this section existing and staying accurate. |
| req-grid-dimension-tabled-2 | No Mandate Ships Without a Validator | Proposed | No change makes any dimension mandatory while the dotted-name grammar remains unenforced. | T1. |
| req-grid-dimension-tabled-3 | No Generic Delete-by-Dimension | Proposed | The service layer exposes no delete-by-dimension primitive. Deletion driven by a dimension is a named per-case function. | T2. |
| req-grid-dimension-tabled-4 | Name Ambiguity Is Ruled, Not Assumed | Proposed | Before `req-grid-dimension-node-identity` is built, duplicate `Dimension.name` is either prevented (a uniqueness constraint or an import-path collision check) or explicitly permitted with name-based lookup declared non-authoritative. Occupancy alone does not satisfy this. | T3. The gap is created by making the name mutable; it did not exist while the name was the identity. Ruled 2026-12-29: prevented, by a uniqueness constraint over live rows (`req-grid-dimension-reference-10`). |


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
| Deprecated |  |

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
