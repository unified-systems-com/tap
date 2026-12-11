# Grid Service Read Specification

## Philosophy

The TAP service layer should expose a small, explicit read surface for direct object lookup and type discovery while routing richer graph retrieval through search. This keeps direct reads simple, predictable, and easy to secure, while preserving the search system as the canonical expressive read mechanism.

## Goals

|    |                  |                                                                                 |
| :---: | ---           | ---                                                                             |
| 1. | Narrow            | Direct read APIs are intentionally small and limited                            |
| 2. | Discoverable      | Clients can inspect node and edge types, schemas, constraints, and hotlinks     |
| 3. | Self-Describing   | Read responses can identify their associated schemas and representation contract |


## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-grid-service-read-direct | [Direct Object Reads](#direct-object-reads) | Implemented | get_object, get_node, get_edge, resolve_entity, entity_liveness |
| req-grid-service-read-discovery | [Discovery Reads](#discovery-reads) | Implemented | list_node_types, describe_node_type, list_edge_types, describe_edge_type, describe_service_capabilities |
| req-grid-service-read-search | [Search Boundary](#search-boundary) | Implemented | Rich reads go through search; no neighborhood helpers on service layer |
| req-grid-service-read-many | [Many-Subject Reads](#many-subject-reads) | Approved for Development | The convention for a core read that answers many subjects in one call: one authorization, every subject answered in the order given, a subject's problem is data, a call's problem raises, statements do not grow with subjects, no split or cap without a ruling |
| req-grid-service-read-schemas | [Schema Delivery For Reads](#schema-delivery-for-reads) | In Development | Schema refs defined in NodeTypeDescription; inline schema delivery not yet built |


### Direct Object Reads
----
RID: `req-grid-service-read-direct`

Status: `Implemented`

The direct read surface provides a small set of single-object lookups, a generic wrapper for callers that have an object reference but do not want to branch on node versus edge handling themselves, and one bulk lookup by id that says whether each id is live, tombstoned or missing.

#### Status Details
Implemented in the `tap_grid/services/` gateway package. All five functions exist and are tested.

#### Implementation
Direct read API:

- `resolve_entity(target)` — return the Entity row for an entity UUID
- `get_node(target)` — return the typed domain node instance; raises `ServiceConstraintError` if entity is an edge
- `get_edge(target)` — return the Edge instance
- `get_object(target)` — detect entity type and dispatch to `get_node` or `get_edge`
- `entity_liveness(targets)` — for a collection of entity UUIDs, return each one mapped to `"live"`, `"tombstoned"` or `"missing"`, in one query

The single-object functions accept `str | uuid.UUID` and raise `ServiceNotFoundError` on miss. `entity_liveness` answers every id it is given, so a miss is the value `"missing"`, never an exception and never an omission. It exists for producers that check the ids they are about to send. aws_core leaves out a fixed-id edge whose id is already tombstoned, because re-sending it fails the batch, and asking `resolve_entity` cost one query per id (Issue# 966 - tap). It is a lookup by id, so it is a direct read however many ids it names. Search could not answer it: every Gryphon read runs under `LiveNow`, which excludes tombstoned rows, so a retired id and one that never existed look the same there.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-read-direct-1 | Generic Object Wrapper | Implemented | Direct reads include a generic wrapper for node/edge dispatch. | `get_object()` |
| req-grid-service-read-direct-2 | IDs And Instances Accepted | Implemented | Single-object read APIs accept object IDs and model instances. | str or uuid.UUID |
| req-grid-service-read-direct-3 | JSON Or Model Return | Proposed | Direct reads support JSON-safe and native model return modes. | Native model return implemented; JSON-safe envelope mode deferred |
| req-grid-service-read-direct-4 | Bulk Liveness By Id | Implemented | `entity_liveness(targets)` returns every requested id mapped to `live`, `tombstoned` or `missing`, nodes and edges alike, in one spine query; gated on `grid.read`; an empty input reads nothing; a bare single id or a non-UUID is refused before any read. | `tap_grid/tests/test_services.py::TestEntityLiveness`; the gate in `TestPublicReadGate`; listed in `describe_service_capabilities().read_functions`. Issue# 966 - tap. |

#### Future
Decide whether a direct `get_entity()` helper is needed for internal plumbing only. Add JSON-safe envelope return mode when clients need it.


### Discovery Reads
----
RID: `req-grid-service-read-discovery`

Status: `Implemented`

The service layer provides machine-usable discovery so clients can understand type shape, constraints, hotlinks, and operation support without importing server-side code.

#### Status Details
Implemented in the `tap_grid/services/` gateway package. `NodeTypeDescription`, `EdgeTypeDescription`, and `ServiceCapabilities` dataclasses defined in `tap_grid/service_types.py`.

#### Implementation
Discovery read API (each gated on `grid.discover` per `req-grid-service-gateway-gated` — introspecting the type/schema catalog is a distinct, less-sensitive capability than reading graph data):

- `list_node_types()` — sorted list of registered entity type slugs
- `describe_node_type(type_slug)` — returns `NodeTypeDescription` with schemas, hotlinks, outbound/inbound constraint edge types
- `list_edge_types()` — sorted list of registered edge type slugs
- `describe_edge_type(edge_type)` — returns `EdgeTypeDescription` with allowed sources/targets and property schema
- `describe_service_capabilities()` — returns `ServiceCapabilities` with all node/edge types, write verbs, and read functions

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-read-discovery-1 | Node Type Discovery Supported | Implemented | The service layer can list and describe node types. | |
| req-grid-service-read-discovery-2 | Edge Type Discovery Supported | Implemented | The service layer can list and describe edge types. | |
| req-grid-service-read-discovery-3 | Discovery Includes Constraints And Hotlinks | Implemented | Type discovery publishes constraint and hotlink information. | |
| req-grid-service-read-discovery-4 | Discovery Bundles Schemas By Default | Implemented | Discovery responses include schemas inline via NodeTypeDescription.schemas. | |

#### Future
Add discovery metadata for deprecation and lifecycle state once the broader service contract stabilizes.


### Search Boundary
----
RID: `req-grid-service-read-search`

Status: `Implemented`

Direct read APIs are intentionally narrow. Graph neighborhoods, complex filtering, traversal, pagination-heavy retrieval, and other richer read behavior should go through the shared search service rather than growing the direct read surface.

#### Status Details
The direct read surface is intentionally limited to four single-object lookups, one bulk liveness lookup by id (`entity_liveness`, req-grid-service-read-direct-4), and five discovery functions. No neighborhood or traversal helpers exist on the service layer. A lookup by id stays a direct read however many ids it names; it reads no relation and follows no edge.

#### Implementation
Direct reads do not grow convenience helpers for graph traversal or complex retrieval. Complex retrieval is expressed as a Search and executed through `spec-grid-search.md`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-read-search-1 | Rich Reads Route To Search | Implemented | Complex retrieval beyond direct lookup and discovery is handled through search rather than custom read helpers. | |
| req-grid-service-read-search-2 | No Neighborhood Helper Contract | Implemented | The service layer does not define a dedicated graph neighborhood helper as part of the direct read surface. | |

#### Future
Revisit if time-travel or comparison reads require a separate read family rather than pure search.


### Many-Subject Reads
----
RID: `req-grid-service-read-many`

Status: `Approved for Development`

The convention for a core read that answers many subjects in one call. A read that takes one subject (an entity id, a node, an edge) costs its caller one call per subject, and each call repeats the authorization check and its own statements. When a caller needs the same read for many subjects, core gives that read a many-subject form, and every such form follows the rules below, so a caller learns them once.

#### Status Details

Approved by the maintainer on 2026-12-05 with the first read built to it, the history read `tap_grid.history.timelines()` (`req-grid-history-timelines`, `spec-grid-history.md`, Issue# 1712 - tap). `entity_liveness` (`req-grid-service-read-direct-4`) came before the convention and already answers every id it is given in one query; it returns a plain mapping and is not changed by this requirement. The convention binds many-subject reads added from here on. Nothing is built to it yet.

It covers direct reads by subject: reads in `tap_grid` that are asked about named subjects and follow no edge. Search stays the path for everything richer (`req-grid-service-read-search`), and a Search result is paged by its own rules.

#### Implementation

1. A many-subject form exists only for a read that already has a one-subject form, and is named as its plural (`timeline`, `timelines`). It takes the same subjects the one-subject form takes, as a collection, and the same options.
2. For each subject it gives the answer the one-subject form gives for that subject from the same database state. The two forms share the code that reads and the code that builds the answer, so they cannot drift.
3. Authorization is checked once for the call, before any read, with the same capabilities the one-subject form checks.
4. Every subject asked for is answered. The answer names each subject by its entity id, and a subject named twice is answered once. No subject is left out. Where the answer groups subjects by outcome (rule 5), each group keeps the order in which its subjects were given, and the form's spec says how a caller gets one subject's answer.
5. A problem with one subject is data. Where the one-subject form raises because of that subject's state (it does not exist, its type does not support the read), the many-subject form reports that subject in the answer, by a name that says which problem it is, and still answers the others. It never reports a problem as an empty answer.
6. A problem with the call raises, and nothing is returned: a missing capability, a single subject passed where a collection is expected, a member that is not a subject, an option that does not fit the subjects' types. It raises before the read the problem concerns.
7. An empty collection is authorized, reads nothing and returns an empty answer.
8. The number of statements depends on how many tables the subjects span, never on how many subjects there are.
9. The subjects are not split and the answer has no cap. The caller bounds the read by the subjects it passes. A batch size, a chunk size or a limit is a maintainer decision made from a measurement, never a default.
10. A many-subject form is built when a measurement shows the one-subject form called in a loop costs a caller real time. The measurement is recorded on the issue that asks for it.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-read-many-1 | First Read Follows It | Approved for Development | `tap_grid.history.timelines()` is specified to rules 1 to 9, and its acceptance criteria (`req-grid-history-timelines-1` to `-9`) each assert one or more of them: the shared reader and builder in `-9`, and the single unsplit array per table in `-6`. | |
| req-grid-service-read-many-2 | The Spec Of Each Form Cites It | Approved for Development | Every requirement that specifies a many-subject read names this requirement and says how it reports each per-subject problem. | Today: `req-grid-history-timelines`. |

#### Future

Many-subject forms of the single-object lookups (`get_node`, `get_edge`, `get_object`) are added when a caller's measurement asks for them (rule 10).


### Schema Delivery For Reads
----
RID: `req-grid-service-read-schemas`

Status: `In Development`

Read results should be self-describing without making every ordinary response unnecessarily heavy.

#### Status Details
`NodeTypeDescription.schemas` inlines all three schemas for a type. Schema ref strings (e.g. `"character:create"`) are the planned identifier format but are not yet attached to ordinary single-object read responses.

#### Implementation
`describe_node_type()` includes the full schema dict inline. Ordinary `get_node()` / `get_edge()` / `get_object()` return native model instances without schema refs.

Deferred for ordinary reads:
- Schema refs attached to ReadResult
- Optional inline schema map for batch results
- Deduplicated schema refs at the top level of multi-object responses

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-service-read-schemas-1 | Single Reads Use Refs By Default | Proposed | Ordinary single-object reads identify applicable schemas via schema refs by default. | Deferred; discovery bundles schemas |
| req-grid-service-read-schemas-2 | Inline Schemas Optional | Proposed | Callers may request inline resolved schemas for ordinary reads. | Deferred |
| req-grid-service-read-schemas-3 | Multi-Object Reads Deduplicate | Proposed | Search and batch-style responses publish shared schema refs rather than repeating them per object. | Deferred |

#### Future
Define caching guidance for clients that consume schema IDs frequently.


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
