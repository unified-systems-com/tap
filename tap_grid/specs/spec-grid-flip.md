# Grid FLIP Specification

## Philosophy

FLIP (Field-Level Information Provenance) explains the auditable sources of the current canonical data on a TAP object. FLIP is intentionally scoped to present state: it tells us which batch is responsible for the current value of each service-writeable field path. If a caller wants to know how that provenance changed over time, they must consult history.

## Goals

|    |              |                                                                                         |
| :---: | ---       | ---                                                                                     |
| 1. | Current      | FLIP explains provenance for the currently stored canonical values                       |
| 2. | Simple       | FLIP remains lightweight enough to update in normal write paths                          |
| 3. | Immutable    | FLIP points at immutable batch records rather than mutable provenance blobs              |
| 4. | Independent  | FLIP does not require history reconstruction and does not depend on perspective storage   |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-grid-flip-map | [FLIP Field-Path Map](#flip-field-path-map) | Implemented | Canonical objects store a field-path-to-batch mapping for current values |
| req-grid-flip-batch | [FLIP Batch Anchoring](#flip-batch-anchoring) | Implemented | FLIP points to immutable batch ids rather than duplicating source metadata |
| req-grid-flip-default | [FLIP Default-On Coverage](#flip-default-on-coverage) | Implemented | FLIP applies by default to all service-writeable fields on service-writeable model types |
| req-grid-flip-config-depr | [FLIP Config Deprecation](#flip-config-deprecation) | Implemented | Legacy FLIP enablement and field-selection config is deprecated until needed again |
| req-grid-flip-nested | [Nested Field-Path FLIP](#nested-field-path-flip) | In Development | Per-key provenance in listed node object fields, in every edge's `properties` and in every entity's `dimensions`; an entry records whether a yielding write made it |
| req-grid-flip-separation | [FLIP and History Separation](#flip-and-history-separation) | Implemented | FLIP answers present-state provenance only; historical provenance lives in history |
| req-grid-flip-retirement | [Retirement Is A FLIP-Tracked State Change](#retirement-is-a-flip-tracked-state-change) | Implemented | A tombstone records the batch that retired the object, on the object and on every edge it ends |
| req-grid-flip-change | [FLIP Moves Only On Change](#flip-moves-only-on-change) | Implemented | An entry moves when a write changes the value or first asserts the field; a write that repeats the stored value leaves it alone |

## Explanation

FLIP is a current-state provenance index attached to canonical objects. It should be fast to read, cheap to update during normal writes, and easy to explain: for any service-writeable field path on the current object, TAP can identify which batch last set that value. The batch then provides immutable audit context such as actor, source, metadata, and timing.

This deliberately does not make FLIP a full provenance ledger. The ledger already exists in batch records and history. FLIP is the shortcut that makes current provenance inexpensive and explicit.

### FLIP Field-Path Map
----
RID: `req-grid-flip-map`

Status: `Implemented`

Every service-writeable canonical object stores a field-path map describing the batch responsible for each currently tracked field value.

#### Status Details
Implemented. `flip_map` JSONField on `BaseModel`; updated by `batch_context` writes. Viewer surfaces FLIP rows via `object_view` in `tap_web/views.py`.

#### Implementation
The FLIP payload should be a JSON object or equivalent keyed by field path:

```json
{
  "ip_address": "0195f5c6-2c6f-7f8d-a631-1d1d6e6f6d4a",
  "service.banner": "0195f5c6-2c6f-7f8d-a631-1d1d6e6f6d4a",
  "owner.team": "0195f5c7-3a14-7488-b3da-6b1f3d1c2ef9"
}
```

Rules:

1. Keys are field paths, not just top-level field names.
2. Values are batch ids for the batch that last set the current canonical value at that field path.
3. The FLIP map lives with the canonical object whose current values it describes.
4. Updating a service-writeable canonical field updates the corresponding FLIP entry.

#### Development
Using field paths instead of only top-level field names keeps the model viable if TAP tracks provenance inside structured fields. This is worth deciding up front because changing FLIP key shape later would be painful.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-flip-map-1 | Field Paths Not Just Field Names | Implemented | FLIP keys are stored as field paths so nested tracked values can be represented. | `flip_map` keys are dot-delimited field paths |
| req-grid-flip-map-2 | Current Value Mapping | Implemented | Every FLIP entry points to the batch responsible for the currently stored canonical value at that field path. | Values are batch UUIDs from `batch_context` |
| req-grid-flip-map-3 | Canonical Object Locality | Implemented | The FLIP map is stored on the canonical object it describes rather than in a detached side table for v1. | `flip_map` JSONField on `BaseModel` |

#### Future
If FLIP maps become large or need independent indexing, TAP may later split them into a dedicated table while preserving the same logical contract.

### FLIP Batch Anchoring
----
RID: `req-grid-flip-batch`

Status: `Implemented`

FLIP should anchor provenance to immutable batch records rather than duplicating actor, source, or timing metadata per field path.

#### Status Details
Implemented. `Batch` records in `tap_flip` are immutable once closed. FLIP map values are batch UUIDs; actor/source/timing are read from the batch at display time.

#### Implementation
The batch id referenced by FLIP is the immutable join point for provenance lookup. Batch records should supply:

1. Actor identity where available.
2. Source or tool metadata.
3. Operational timing such as batch start and close times.
4. Any additional immutable context needed for audit.

FLIP itself should not duplicate this metadata. Its job is only to identify the responsible batch for each tracked field path.

#### Development
This is a good layering boundary because batch is already designed as sub-grid immutable operational context. Reusing it avoids inventing a second provenance store that would drift from batch truth over time.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-flip-batch-1 | Batch Id As Provenance Pointer | Implemented | FLIP entries point to batch ids rather than embedding full actor/source metadata inline. | `flip_map` values are batch UUIDs |
| req-grid-flip-batch-2 | Immutable Join Target | Implemented | The batch referenced by FLIP is immutable and suitable for audit joins. | `Batch` records are closed and not mutated after write |
| req-grid-flip-batch-3 | Shared Batch Reuse | Implemented | Multiple field paths updated by the same operation may legitimately point to the same batch id. | All fields saved in one `batch_context` share the same batch UUID |

#### Future
If TAP later needs to attribute current fields to a finer-grained unit than a batch, it may introduce a batch-event pointer while preserving batch as the minimum required join target.

### FLIP Default-On Coverage
----
RID: `req-grid-flip-default`

Status: `Implemented`

FLIP is a default-on capability for service-writeable model types. It applies to all service-writeable fields rather than requiring per-model enablement or explicit allow-lists.

#### Status Details
Implemented. `update_flip_map()` in `tap_grid/flip.py` derives tracked fields from `SERVICE_CRUD_SCHEMA` (union of create/patch/replace properties) rather than a per-model allow-list. Internal-only types are excluded. If no batch_id is active, stamping is silently skipped rather than raising an error. `is_flip_enabled()` returns True for any model with service-writeable fields that is not internal-only.

#### Implementation
The FLIP coverage contract is:

1. FLIP is on by default for service-writeable model types.
2. FLIP stamps all service-writeable fields.
3. "Service-writeable fields" means fields writable by callers through the model's published service schemas.
4. System-managed fields such as `entity`, `entity_id`, `flip_map`, the spine copies `spine_deleted_at` and `spine_dimensions`, lifecycle timestamps, and other internal service-managed fields are excluded from FLIP stamping. The batch pointers live on `Entity` (`last_changed_batch_id`, `last_observed_batch_id`) and are never typed fields; the typed `batch_id` was removed with the base-model release (Issue# 1288 - tap).
5. For `patch`, FLIP updates the fields the payload touched whose value changed, and a touched field asserted for the first time (`req-grid-flip-change`). A touched field whose stored value the payload repeats keeps its entry.
6. For `replace`, FLIP updates the fields of the replace surface whose value changed, and a field the payload names that is asserted for the first time (`req-grid-flip-change`). A field the payload does not name is stamped only when its reset to the default changed the stored value.
7. For `create`, FLIP updates the service-writeable fields established at creation time.

This requirement applies only to service-writeable model types. Internal-only model types are outside the default FLIP surface for generic writes because they are not writable through the standard service layer.

#### Development
This simplifies the architecture substantially:

- no per-model FLIP on/off switch
- no per-model allow-list to maintain
- one predictable provenance rule for user-writeable data

If TAP later finds a real need for exceptions, configuration can return as a deliberate feature rather than as leftover scaffolding.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-flip-default-1 | Default On For Service-Writeable Types | Implemented | FLIP applies by default to model types writable through the standard service layer. | No per-model config needed |
| req-grid-flip-default-2 | All Service-Writeable Fields Stamped | Implemented | FLIP covers all service-writeable fields rather than an explicit allow-list. | Derived from `SERVICE_CRUD_SCHEMA` properties |
| req-grid-flip-default-3 | System Fields Excluded | Implemented | Service-managed/internal fields are excluded from default FLIP stamping. | `entity`, `flip_map`, `spine_deleted_at`, `spine_dimensions` etc. are never in `SERVICE_CRUD_SCHEMA` (the typed `batch_id` this note once named was removed with the base-model release, Issue# 1288 - tap) |
| req-grid-flip-default-4 | Patch Replace Create Semantics Defined | Implemented | FLIP stamping behavior for create, patch, and replace follows the service-write surface rather than ad hoc save behavior. | `changed_fields` controls partial vs full stamping |

#### Future
If a real need for configurable FLIP scope emerges later, TAP may reintroduce policy controls intentionally rather than preserving legacy config by default.

### FLIP Config Deprecation
----
RID: `req-grid-flip-config-depr`

Status: `Implemented`

Legacy FLIP configuration structures such as `DEFAULT_FLIP_CONFIG`, `FLIP_CONFIG`, explicit enable flags, and per-model field allow-lists are deprecated until a concrete need for them returns.

#### Status Details
Implemented. `DEFAULT_FLIP_CONFIG`, `_FLIP_REGISTRY`, `get_model_flip_config`, `is_batch_enabled`, `get_flip_fields`, and the per-model `FLIP_CONFIG` class variable have been removed from `tap_grid/flip.py` and all model definitions. `tap_grid/models.py` no longer calls `get_model_flip_config()` in `__init_subclass__`. The `FLIP_CONFIG` on `Batch` and `Character` (lotr plugin) has been deleted.

#### Implementation
The deprecation direction is:

1. Remove the requirement that FLIP be selectively enabled or disabled per model type.
2. Remove the requirement that models configure FLIP field allow-lists for ordinary service-writeable fields.
3. Keep the specification centered on default-on FLIP for service-writeable fields.
4. If a future need for FLIP configuration reappears, it should be reintroduced through a new requirement rather than by preserving dormant config surfaces indefinitely.

#### Development
This is a cleanup move. The old config shape looks increasingly like a holdover from pre-spec exploration rather than a justified architectural feature.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-flip-config-depr-1 | Per-Model FLIP Enablement Deprecated | Implemented | The specification no longer requires per-model FLIP on/off configuration for ordinary service-writeable types. | `FLIP_CONFIG` removed from all models |
| req-grid-flip-config-depr-2 | Field Allow-List Config Deprecated | Implemented | The specification no longer requires per-model FLIP field allow-lists for ordinary service-writeable fields. | Fields derived from `SERVICE_CRUD_SCHEMA` |
| req-grid-flip-config-depr-3 | Reintroduction Requires New Requirement | Implemented | Any future return of explicit FLIP config must be justified by a new requirement rather than by keeping dormant config as the default architecture. | Legacy config infrastructure deleted |

#### Future
If nested JSON provenance, exception cases, or internal-only model nuances require configuration later, those should be introduced as narrow targeted policy requirements.

### Nested Field-Path FLIP
----
RID: `req-grid-flip-nested`

Status: `In Development`

A model may ask for provenance per key inside an object field. An edge's `properties` always has it, and so does every node's and edge's `dimensions` map (rule 12). FLIP then records which batch set each key, a write of the object removes only the keys the writer's source owns, and yielding is judged per key. An entry also records whether it was written by a yielding write. Issue# 1171 - tap; the dimensions map, Issue# 2066 - tap.

#### Status Details
In Development. Built for plain writes (Issue# 1173 - tap, step 2, PR# 2166 - tap): per-key entries for a listed node field, an edge's `properties` and the dimensions map (rule 12); a write that removes only the keys its source owns, judged from the keys its envelope sent, so a type's default never overrides another source's value; rule 13's refusal of a source-less write; and rule 12's one-time cutover pass, which gives every key existing before the cutover the FLIP migration owner and is refused to any other actor (`flip_cutover_actor_refused`), single-flight and row-locked. Not built: the `updates`, `remove` and `replaces` write sections (steps 3 to 5 of Issue# 1173 - tap), so the ACIDs of those sections stay `Proposed`.

Before this (read) an object field was one FLIP entry (rule 2 of the earlier text of this requirement) and a present field replaced whole (`req-grid-import-grift-ordering-9`), so whoever wrote `tags` last replaced every key and a key only a second source reported was lost. `flip_map` keys are described as dot-delimited paths (`req-grid-flip-map-1`); nothing writes below the top level.

This revision replaces the earlier placeholder, which reserved nested provenance "the day it becomes a real problem". Issue# 1171 - tap is that day: Anchore's tags must survive a provider's write. It is written together with the GRIFT write sections in `spec-grift-v0.md` (`req-grift-write-sections`, `req-grift-partial-update`, `req-grift-yield`), ruled by the owner on Issue# 1284 - tap: edges are in scope, with key-level updates inside `properties`, and ownership moves on a confirming write only from a yielded entry.

Which source has the final say on a key is not decided here; see Issue# 1341 - tap.

**The dimensions map (rule 12), added 2026-12-19 at the owner's request ("update the patch spec to include dimensions"), raised by Issue# 2066 - tap.** Today (read at tap main `1196c721`) a replace rebuilds an entity's `dimensions` from the type's defaults, the envelope, and the grid-derived entries carried over from the stored row (`dimension_map.settle(..., persisted=...)`, `tap_grid/dimension_map.py`; `_sync_spine_for_replaced_nodes`, `tap_grid/grift/importer.py`). Every other stored key is dropped. That makes the envelope authoritative, so `{}` clears it (Issue# 608 - tap, `req-grid-dimension-reference-7`). It also means one source's replace removes the keys another source set. `src` cannot tell sources apart: any writer's plain value is stored `declared`. Rule 12 makes the dimensions map a tracked field like any other, so the rules above apply to it: per-key entries, removal of only the writer's own keys in `nodes`, absent keys kept in `updates`, and yielding per key. It adds nothing beyond nested FLIP and the write sections, and it names no kind of writer. Rule 12 is built for plain writes and for existing rows (the cutover pass); its `updates` and `remove` parts arrive with those sections.

Prior art: Server-Side Apply tracks ownership per map key, and an applier removes only keys it owned (searched: https://kubernetes.io/docs/reference/using-api/server-side-apply/). JSON Merge Patch is the wire form for "these keys, and `null` to remove" (searched: https://www.rfc-editor.org/rfc/rfc7396.html); its absent-member rule is taken and its `null`-removes rule is not, because on the grid an explicit `null` is an assertion of absence (`spec-grid-node.md`, "The FLIP Hinge" and "The Inbound Write-Intent Boundary"; its Prior Art names Merge Patch's "null = delete" as the anti-pattern). Removal is a named list instead (rule 6), ruled by the owner on Issue# 1284 - tap (Q52, 2026-11-23).

#### Implementation
1. Opt-in per field for nodes: a model lists the object fields tracked per key. Depth is one: the top-level keys of that object. A field not listed behaves as before.
2. An edge's `properties` is tracked per key for every edge type, with no opt-in, because it is the edge's only writeable object. The keys its identity declaration names are tracked like any other key and are never changed by an update.
3. The entry for a tracked field is an object mapping each key, verbatim, to its entry. It is not a set of dotted paths: real keys contain dots, colons and slashes (`kubernetes.io/name`, `aws:cloudformation:stack-name`), which a dotted path cannot hold.
4. A write of a tracked field is judged per key. A key whose value changed, or that has no entry, is stamped; an unchanged key with an entry keeps it (`req-grid-flip-change`, applied per key).
5. A tracked field is written key by key, and what an absent key means depends on the section.
   - In `updates` an absent key is left as it is, whoever owns it, as JSON Merge Patch leaves an absent member. A key is removed only by naming it in the record's `remove` list (rule 6); a key sent as `null` is kept, with `null` as its value.
   - In `nodes` and `edges` of a format "1" document, a present tracked field is the writer's whole view of its own keys: it sets the keys it carries and removes the absent keys whose entry is the writer's source. Another source's keys stay. Every ownable key has an entry (rule 13), and the keys no writer owns are kept by no rule of ownership, so no absent key is removed for want of one. This replaces "present replaces whole" (`req-grid-import-grift-ordering-9`, `-10`) for tracked fields in format "1" only.
   - This rule has no format "0" case: the importer reads format "1" only and refuses a format "0" document before anything is written (`tap_grid/grift/upgrade.py`, `FORMATS_READ`).
6. In `updates`, a key sent as `null` is an assertion of absence, stored and stamped like any other value (`req-grid-node-observation`): the key stays, its value is `null`, and its entry is judged by rule 4 and, under `yield`, by rule 7. A key is removed only through the record's explicit removal list, `remove` (`req-grift-partial-update` rule 9). Removal releases the key: its value and its entry go, so the key is unasserted and a later yielding writer may fill it. A writer that means "absent, and not to be filled by another source" sends `null`, which a yielding writer of another source then yields to. Under `on_other_source: overwrite` a listed key is removed whoever owns it, except that a key the FLIP migration owner holds is removed only by an operator: a batch whose write identity is a user that is not a program actor (rule 12, "Existing rows"); under `yield` it is removed only where its entry is the writer's source, and is otherwise skipped and reported. Ruled by the owner on Issue# 1284 - tap (Q52, 2026-11-23). The dimensions map is not under this rule's null clauses: a dimension sent as `null` is refused, by rule 12. An operation on a tracked field as a whole is judged by `req-grift-partial-update` rule 10: `remove` of the field in `updates` is refused under `yield` and resets every key under `overwrite`; the field sent as `null` is refused in `nodes`, `updates` and `replaces`, under either `on_other_source` and whether or not the field is nullable, since this map has no entry for the container. Ruled by the owner on Issue# 1284 - tap (Q53b and Q53d, 2026-11-23).
7. Under `yield`, a key whose entry names another source is skipped and reported as the field with the key.
8. In `replaces` a tracked field's value is replaced whole: a key the record omits is removed with its entry, whoever owns it. Ownership follows the one rule every write follows (rule 4, `req-grid-flip-change`): a key is stamped by the writer only where its value changed or it has no entry yet; a key replaced with an identical value keeps its owner. The one exception is the narrow ownership rule of `req-grift-yield` rule 7: an entry written by a yielding write moves to a replacing batch of a different source that confirms its value.
9. A removed key's entry is removed with it.
10. An entry, whole-field or per-key, is the writing batch's id as before. An entry written by a yielding write (`req-grift-yield`) is instead the object `{"batch": "<id>", "yielded": true}`. A reader treats a plain id as not yielded. A confirming write by a different source moves a yielded entry and only a yielded one (`req-grift-yield` rule 7). When nothing else changes, that move is a provenance-only write: no value, history row or revision, and the batch's event for the object records each moved path with its previous and new attribution (`req-grift-yield` rule 8).
11. Existing rows carry one batch id for a field. When a field becomes tracked, the migration that tracks it gives every key present an entry. Under rule 12's "Existing rows" that batch is unknown if it was opened before the cutover, so the keys are owned by the FLIP migration owner, not by the batch's recorded identity (owner ruling Q374, 2026-12-28). A batch opened at or after the cutover keeps its source.
12. **The dimensions map is tracked per key on every node and edge**, with no opt-in, as an edge's `properties` is (rule 2). It is the entity's one open map of labels, and more than one source may write it.
    - **Keys and entries.** A key is the dimension node's id, the stored key (`req-grid-dimension-reference-1`). A writer that names a dimension by its name is judged on the id the name resolves to (`req-grid-dimension-reference-5`). The entries sit in the typed row's `flip_map` under `spine_dimensions`, the system field that holds the map's copy on that row. A service schema cannot name `spine_dimensions` (`req-grid-flip-default-3`), so the entry cannot collide with a field's. An entry has the form of rule 10.
    - **Keys no writer owns.** A key with `src: default` has no entry. It is re-merged under every write, as today, and no writer's omission removes it. A grid-derived key (`tap.time`) has no entry either, and the grid keeps it current (`req-grid-dimension-reference-7`). Only `declared` and `derived` keys a writer sends get entries. No writer authors or deletes either kind. A value for `tap.time` is refused (`req-grid-entity-event-time` rule 3). A `remove` path naming a key stored `src: default`, or naming `tap.time`, is refused, naming the key (`req-grift-partial-update` rule 9). Neither is ever accepted and then undone. A writer may override a type default: a value it sends for a defaulted dimension is stored `declared`, or `derived` inside a collector's derivation scope (`req-grid-dimension-reference-6`). Either takes an entry like any key it sets, and its release by `remove` restores the default, `src: default`, with no entry (`req-grift-partial-update-19`). Overriding the value is not authoring the default, which stays the type's.
    - **Sections.** Rules 4 to 9 apply to the envelope's `dimensions` as to any tracked field:
      - In `nodes` and `edges` of a format "1" document, the envelope's map is the writer's whole view of its own keys. It sets the keys it carries, and it removes the absent keys whose entry is the writer's source. Another source's keys stay, and so do the keys no writer owns (above), which are re-merged. A writer that sends `{}` removes every key its source owns, so a source can still clear its own keys (Issue# 608 - tap).
      - In `updates`, an absent key is kept, and a key is removed only by naming it in `remove` (`req-grift-partial-update` rule 9).
      - In `replaces`, the map is replaced whole, whoever owns each key: a key the present map lacks is removed. The keys no writer owns are re-merged, as in every section.
      - There is no format "0" case: a format "0" document is refused before anything is written (rule 5). `req-grid-dimension-reference-7` stays the rule for the service layer only.
    - **An omitted map is not an empty one.** Omitting the map and omitting a key from a present map are different acts. `dimensions` is a required member of the GRIFT envelope (`GriftEntityEnvelope`) in every section, so a record that leaves the map out is refused before anything is written, and that refusal is never read as `{}`. A write that carries no map at all removes no key: a service verb or edit surface that does not write dimensions is one. A key the present map lacks is removed only where the section says so, as listed above: in `nodes` and `edges` of format "1" where the writer's source owns it, and in `replaces` whoever owns it. In `updates` it is kept. So `dimensions: {}` removes the writer's own keys in `nodes` and `edges`, every key a writer owns in `replaces`, and nothing in `updates`.
    - **Null.** A dimension value is a string and `null` is never stored (`req-grid-dimension-reference-7`), so the null rules of rule 6 cannot apply. A key sent as `null` is refused with `dimension_null_refused` in `nodes`, `edges`, `updates` and `replaces` of a format "1" document, naming the key and a remedy that section can use. In `updates` the remedy is the path `["entity", "dimensions", "<key>"]` in `remove`. In `nodes` and `edges` it is to leave the key out of the map, which removes it where the writer's source owns it. In `replaces` the remedy is also to leave the key out, which removes it whoever owns it. A whole map sent as `null` is refused with the same code, naming the map rather than a key. Its remedy in `nodes`, `edges` and `replaces` is `{}`, and in `updates` one `remove` path per key, since no path names the whole map. This withdraws, for format "1", `dimension_map.patch`'s rule that a null key is removed.
    - **Every writer stamps.** Every path that writes the map stamps the keys it sets: the GRIFT importer's spine sync, and any service verb or edit surface that writes dimensions. The entries are written on the typed row, in the same locked write as the map, never by a separate update of the entity row. A write path that set a key without stamping it would leave unowned data, which rule 13 forbids.
    - **Existing rows.** Rows written before rule 12 hold no dimension entries. The FLIP cutover pass of the release that builds rule 12 gives every `declared` or `derived` key on them an entry, so none is left unowned (rule 13). Ruled by the owner (Q362c and Q368, 2026-12-28).
      - **The cutover pass.** Boot runs it once, after the migrations and the account setup of that release, as the FLIP migration owner, and any other actor that calls it is refused with `flip_cutover_actor_refused`. It opens one cutover batch, which records that it ran: a later boot finds that batch, closed and recorded under the migration owner's identity, and runs nothing. A batch that only carries the cutover's `source` label proves nothing, because a document sets its own batch's source. The instance may already take writes while boot runs, so the pass is single-flight: one boot at a time holds its session lock, and makes the ran-check under it. It is one transaction, and it re-reads each row under the entity row lock every writer takes before reading, so no entry a concurrent writer commits is lost; writers to the rows it touches wait until it commits (review of PR# 2166 - tap, round 2). It writes each row's `flip_map` and nothing else: no typed value, no history row, no revision. Owner ruling Q387a, 2026-12-28: a pass boot runs, not a migration, because a core migration cannot run after the plugin migrations whose rows it reads.
      - **The cutover boundary.** The same release's schema migration marks every batch that exists when it runs as opened before the cutover, and no batch opened after it (`Batch.opened_before_cutover`, set through the column's default, so no code rewrites a row). That mark, not the time the pass runs, is what `req-grift-yield` rule 1 reads.
      - A key's batch is found from its own history: the batch of the earliest history row from which the key has held its current value, without a break. It is not the entity's last-changed batch, which may not have set the key.
      - That batch's recorded identity is not proof of who wrote the key unless the batch was opened at or after the cutover: the release that enforces the fixed-identity refusals of `req-grift-yield` rule 1 (`batch_identity_mismatch` on a join or a force re-import). Before it, a batch could be joined or re-executed by a writer of another identity, so a batch opened before the cutover is unknown (`req-grift-yield` Status Details; owner ruling Q373b, 2026-12-28: "unknown"). A key whose batch is unknown, recorded no source (an empty `write_identity`, or `{"kind": "none"}`), or is not named by the history is owned by the FLIP migration owner. The cutover is the release that builds rule 12: the same release enforces those refusals and runs this pass (owner ruling Q376b, 2026-12-28: "build the refusals"). So the pass gives every key that exists before the cutover to the migration owner, and every key written after it is stamped by a batch whose identity is fixed. There is no window in which a key is stamped by a batch another identity could still join.
      - The FLIP migration owner is a program actor of its own (`req-tap-auth-actor-model`), used by no other writer, so no writer's source ever matches it. The pass lists each row and key it gives the migration owner in its report.
      - The migration owner's entries are written yielded (rule 10), so a different source that sends the same value takes the key (`req-grift-yield` rule 7) in a provenance-only write (rule 10, `req-grift-yield` rule 8), and may later remove it by omission as its own. A run that reloads its data so takes its keys back. Owner ruling Q383a, 2026-12-28.
      - A key the migration owner holds is never removed by a writer's omission, in `nodes` or `edges`, nor by a `remove` under `yield`. Only an operator or a full replace removes it: a `replaces` record, which takes the map whole, or a `remove` path in `updates` under `on_other_source: overwrite` sent by an operator, a batch whose write identity is a user that is not a program actor (`req-grift-yield` rule 1, `req-tap-auth-actor-model`). A `remove` of it by any other batch, a program actor's included, is skipped and reported, as under `yield`. A writer that sends the key with a different value takes it, as any change does (rule 4).
      - Nothing is refused and nothing is removed by the pass itself.
13. **No unowned data.** Every key of a tracked field and every `declared` or `derived` key of the dimensions map has an entry naming the batch that set it, or, for a key whose batch is unknown (opened before the cutover) or recorded no source, the FLIP migration owner (rule 12, "Existing rows"; Q373b, Q374). The only keys without one are the keys no writer owns, which the grid keeps: in the dimensions map, `src: default` keys and `tap.time` (rule 12); in a tracked field, the keys of the field's model default, however they come to be stored: on a create that omits the field (`req-grid-import-grift-ordering`, "Absent Fields On Upsert") or on a whole-field reset (`req-grift-partial-update` rule 10). No writer set them. A writer that later sends such a key with a value takes it and stamps it (rule 4). So:
    - A write whose batch has no source (write identity `{"kind": "none"}`, `req-grift-yield` rule 1) that would set or remove such a key is refused with `sourceless_write_refused`, naming the field or map and the key, before anything is written. Such a write cannot own a key, because `none` never matches itself, so a key it set could not later be cleared by its own writer. Ruled by the owner (Q362b, 2026-12-28: "we should not have unowned data"). No legitimate writer is refused by it today: every write through the service pipeline needs an acting user (`req-tap-auth-actor-model`), and the grid's own maintenance writers either run as the bootloader program actor or write only `tap.time`.
    - No key is removed for having no entry. Removal follows ownership alone (rules 5, 6 and 12).
    - Rows written before rule 12 are given entries by the cutover pass of the release that builds it (rule 12, "Existing rows"), and are never left without them. Ruled by the owner (Q362c, Q368 and Q387a, 2026-12-28).

#### Development
Per-key stamping for every object field on nodes was left out for cost on large `configuration` objects, as the issue asks. Dotted or JSON Pointer paths (RFC 6901, memory) were considered for rule 3: a pointer would be unambiguous with escaping, and every reader of `flip_map` would have to parse it.

Rule 12 considered two other shapes:
- **A writer stored in the dimension entry itself.** This would make the stored entry `{v, src, by}`. It would change the stored shape ruled final on 2026-11-12 (`req-grid-dimension-reference`, aws-build Q44b) and every reader of it. It would also give dimensions a second provenance scheme beside FLIP's.
- **Leaving existing rows to a reload.** Rows written before rule 12 could have been left without entries, to be reloaded. Grids are in the field now, so the owner ruled that existing keys get an owner and none is left unowned (Q362c and Q368, 2026-12-28). The entity's last-changed batch was not used, since it may not have set the key; each key's own history is. Batches opened before the yield refusals are treated as unknown rather than trusted (Q373b), so in practice the migration gives existing keys to the FLIP migration owner, and an operator or a full replace settles them. Data written by CARES runs under the earlier write-identity shape is no separate case: its batches were opened before the cutover, so its keys are migration-owned like every pre-cutover key. No new run clears them; an operator or a full replace does, and reloading the data gives it back to its run: the migration owner's entries are yielded, so the run's confirming write takes them (`req-grift-yield` rule 7; owner decision d, "reload"; Q383a).

The yielded flag could have been read from the batch instead of stored on the entry. It cannot: one batch may write some fields through `nodes` and others through `updates` under `yield`, so "was this entry yielded" is a fact about the entry, not the batch.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-flip-nested-1 | Nested JSON Paths Reserved | Superseded | The earlier placeholder; replaced by the criteria below. | |
| req-grid-flip-nested-2 | Top-Level Structured Field Fallback Allowed | Proposed | A node object field not listed keeps one entry and replaces whole. | Was the fallback; now the rule for unlisted fields |
| req-grid-flip-nested-3 | Per-Key Entries | Proposed | After two sources each write one key of a tracked field, the field's entry maps each key to its writer's batch. | |
| req-grid-flip-nested-4 | Other Source's Keys Survive | Proposed | Source B writes `{"a":1}`, source A adds `{"x":9}` through `updates`; B writes `{"a":2}` in `nodes`: the field is `{"a":2,"x":9}`. | The issue's third bullet |
| req-grid-flip-nested-5 | Own Keys Are Removed | Proposed | B wrote `{"a":1,"b":2}`; B writes `{"a":1}`: `b` and its entry are gone. | |
| req-grid-flip-nested-6 | Yield Per Key | Proposed | A sends `{"a":7,"x":10}` under `yield` where `a` is B's and `x` is A's: `x` is written, `a` is skipped and reported. | |
| req-grid-flip-nested-7 | Edge Properties Tracked By Key | Proposed | An edge type with no declaration of its own keeps a per-key entry for each key of `properties`. | Owner ruling, Issue# 1284 - tap |
| req-grid-flip-nested-8 | Repeat Moves Nothing | Proposed | Re-sending an identical object moves no key's entry, in `replaces` as in `nodes` and `updates`: source A replacing source B's non-yielded map with an identical map leaves every key's entry B's. | Issue# 322 - tap; rule 8; `req-grift-full-replace-5` |
| req-grid-flip-nested-9 | Yielded Entry Recorded | Proposed | A field first written under `yield` has the entry `{"batch": ..., "yielded": true}`; a plain id is read as not yielded. | |
| req-grid-flip-nested-10 | Null Is Stored, Removal Is Named | Proposed | B owns key `env` of a tracked field. A sends `env: null` in `updates` with `overwrite`: the key stays with value `null` and its entry is A's. A lists `env` in `remove` with `overwrite`: the key and its entry are gone. A lists `env` in `remove` with `yield`: the key and B's entry stay, and the result reports it skipped. | Rule 6; Q52, Issue# 1284 - tap |
| req-grid-flip-nested-11 | An Update Keeps Absent Keys | Proposed | Source B owns keys `a` and `b` of a tracked field. B sends only `a` in `updates`: `a` is written and `b` survives with its entry. B sends the field with only `a` in `nodes` of a format "1" document: `b` is removed. | |
| req-grid-flip-nested-12 | Null Blocks A Yielding Writer | Proposed | Source B wrote `env: "prod"` on a tracked field; B sends `env: null` in `updates`. Source C then sends a stale `env: "dev"` under `yield`: `env` stays `null` with B's entry, and the result names the key as yielded to B. | Rule 6 |
| req-grid-flip-nested-13 | Removal Lets A Yielding Writer Fill | Proposed | Source B wrote `env: "prod"`; B lists `env` in `remove`. Source C then sends `env: "dev"` under `yield`: the key is `"dev"` and its entry is C's, yielded. | Rule 6 |
| req-grid-flip-nested-14 | Another Source's Dimension Survives | Proposed | Source B sets dimension `region` on a node in `nodes` of a format "1" document. Source A sets dimension `owner` on the same node. B then sends `region` alone in `nodes`: `owner` and its entry (A's batch) are unchanged. | Rule 12 |
| req-grid-flip-nested-15 | A Source Clears Its Own Dimensions | Proposed | The same node. B sends `dimensions: {}` in `nodes`: `region` and its entry are gone, and `owner` stays. | Rule 12; Issue# 608 - tap |
| req-grid-flip-nested-16 | Dimension Entries Live Under spine_dimensions | Proposed | After the writes in -14, the typed row's `flip_map["spine_dimensions"]` maps the `region` dimension's node id to B's batch and the `owner` dimension's id to A's. A dimension sent by name is recorded under its id. No entry exists for a `src: default` key or for `tap.time`. | Rule 12 |
| req-grid-flip-nested-17 | Defaults And Grid-Derived Keys Are No Writer's | Proposed | A type declares a default dimension. A writer sends `dimensions: {}` in `nodes` of a format "1" document: the default key stays, `src: default`, and `tap.time` stays. An `updates` record listing `["entity", "dimensions", "tap.time"]` or the default key in `remove` is refused, naming the key, and both keys and their values are unchanged. | Rule 12; aws-build Q59 D6 |
| req-grid-flip-nested-18 | Dimension Null Refused | Proposed | A format "1" record sending a dimension key as `null`, in `nodes`, `edges`, `updates` or `replaces`, is refused with `dimension_null_refused`, naming the key, and the batch writes nothing. The remedy it names fits the section: a `remove` path in `updates`, and leaving the key out of the map in `nodes`, `edges` and `replaces`. `dimensions: null` is refused with the same code, naming the map, with `{}` as the remedy in `nodes`, `edges` and `replaces` and per-key `remove` paths in `updates`. | Rule 12 |
| req-grid-flip-nested-19 | Existing Rows Get An Owner | Proposed | A row written before rule 12 holds `declared` key `region`, first stored with its current value by a batch of source B opened before the cutover, and `owner`, first stored by a batch with no recorded source. After the cutover pass, `flip_map["spine_dimensions"]` maps both keys to the FLIP migration owner, because B's batch is unknown, and the pass's maintenance event on the row lists both keys. A later format "1" `nodes` write by B whose map lacks both keeps both, and so does the same write by another source. A `replaces` record whose map lacks `owner` removes it, and so does an operator's `remove` of it under `overwrite` (a user that is not a program actor). A program actor's `remove` of it under `overwrite`, and a collector's under `yield`, are skipped and reported. No key is refused or removed by the pass. A key B writes after the cutover, in the same release that enforces `batch_identity_mismatch`, is owned by B's batch, and B's later omission of it removes it. | Rule 12; rule 13; Q362c, Q368, Q373b, Q376b |
| req-grid-flip-nested-20 | Source-Less Write Refused | Proposed | A write whose batch's write identity is `{"kind": "none"}` would set or remove a dimension key, or a key of a tracked field, in any section: it is refused with `sourceless_write_refused`, naming the map or field and the key, and the batch writes nothing. This covers a write that sends such a key, a `remove` path naming one, and a `replaces` record whose map or field lacks a key a writer owns, `dimensions: {}` included. The same write that would set or remove no ownable key (an untracked field only) is accepted. | Rule 13; Q362b |
| req-grid-flip-nested-21 | Replaces Takes The Map Whole | Proposed | Sources A and B each own a dimension key on a node of a type with a default dimension. A format "1" `replaces` record sends `dimensions: {}`: both owned keys and their entries are gone; the default key stays, `src: default`, and `tap.time` stays. The same `{}` in `updates` removes nothing. | Rule 12 |
| req-grid-flip-nested-22 | A Confirming Write Takes A Yielded Key | Proposed | A key of a tracked field, and a dimension, each with an entry in rule 10's yielded form naming source B's batch. Source A sends the same value: the entry becomes A's batch, not yielded; the row's value, revision and history count are as before; and A's `observe` event for the object lists the move as `{"field", "key", "from", "to"}`. B confirming its own yielded key leaves the entry yielded and B's; a plain entry on another key of the same write does not move. A later write by A that omits the key removes it as A's own. | Rule 10; `req-grift-yield` rules 7 and 8; Q383a |
| req-grid-flip-nested-23 | The Cutover Pass Owns The Old Keys Once | Proposed | A node with a tracked-field key and a dimension each set by a batch opened before the cutover, and another key set by a batch opened after it. The cutover pass, run as the FLIP migration owner, gives each pre-cutover key the entry `{"batch": <cutover batch>, "yielded": true}` and leaves the post-cutover key's entry as it was; the row's values, revision and history count are unchanged; one maintenance event of the cutover batch names the keys it gave. A second run opens no batch and writes nothing. A source that then sends the same value takes the key (rule 10). The pass's writer may write `flip_map` on a typed row, and no other field, spine row or batch. | Rule 12, "Existing rows"; Q383a, Q387a |

### FLIP and History Separation
----
RID: `req-grid-flip-separation`

Status: `Implemented`

FLIP answers current provenance only. Historical provenance analysis belongs to the history layer.

#### Status Details
Implemented. FLIP map stores only the most recent batch per field path; no history replay is required to read current provenance. History system is tracked separately in `spec-grid-history.md`.

#### Implementation
The required semantics are:

1. FLIP always describes the current canonical object state.
2. A FLIP read must not require replaying or scanning object history.
3. If a caller wants to know prior provenance states, they must consult history.
4. History may explain how FLIP changed over time, but FLIP does not implement that behavior itself.

#### Development
This separation keeps FLIP useful and cheap. It also preserves the option to change history backend later without redefining what FLIP means.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-flip-separation-1 | Current-State Only | Implemented | FLIP reads describe provenance for the current canonical values only. | `flip_map` is overwritten on each save; not a log |
| req-grid-flip-separation-2 | No History Replay Required | Implemented | TAP can answer FLIP queries without reconstructing provenance from object history. | `flip_map` is directly readable; no scan required |
| req-grid-flip-separation-3 | Historical Provenance Delegates To History | Implemented | Requests for provenance-over-time are explicitly served by history, not by FLIP itself. | History system is a separate deferred concern |

#### Future
If TAP later exposes "FLIP as of time X", that feature should be implemented as a composition of history and FLIP semantics rather than by expanding FLIP into its own historical ledger.

### Retirement Is A FLIP-Tracked State Change
----
RID: `req-grid-flip-retirement`

Status: `Implemented`

Retiring an object is the most consequential change its current state can undergo, so FLIP names the batch responsible for it the same way it names the batch behind every other tracked value.

#### Status Details
Implemented. The retirement path in `tap_grid/services/_impl.py` sets `Entity.deleted_at` with a bulk queryset update rather than a model save, so the save-time `update_flip_map()` hook never sees it. The retirement path therefore writes the entry itself, in the same transaction as the tombstone.

#### Implementation
1. When the service layer retires a node, its typed record's `flip_map` gains `deleted_at` mapped to the retiring batch id.
2. Every edge the retirement ends (by the endpoint rule or a contained cascade) records the same entry on its own typed record, pointing at the same batch.
3. The entry is written in the same transaction as the tombstone and is fail-closed: if it cannot be written, the retirement is not applied, matching the retirement event (`req-grid-service-delete-reason`).
4. `deleted_at` is a lifecycle field on the `Entity` spine, while `flip_map` lives on `BaseModel`. The key is the spine field's path. This is a deliberate, named exception to `req-grid-flip-default-3`: lifecycle timestamps are not stamped on ordinary writes, but the retirement of the object is recorded, because it is the change that ends the object's current state.
5. FLIP holds only the pointer. The reason, the cascade root and the actor stay in the retirement's batch event and the batch record (`req-grid-flip-batch`).
6. A repeat delete of an already-retired object is a silent no-op (`req-grid-service-delete-tombstone-6`) and does not rewrite the entry.
7. Types excluded from FLIP by `is_flip_enabled()` (internal-only, or no service-writeable fields) are not stamped.

#### Development
Without this, a current-state provenance read could name the batch behind every value on a retired object except the fact that it is retired. Exports and restores need the retiring batch as a direct read rather than a reconstruction from batch events.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-flip-retirement-1 | Node Retirement Recorded | Implemented | After a plain `delete_node`, the retired node's `flip_map["deleted_at"]` is the retiring batch id. | |
| req-grid-flip-retirement-2 | Ended Edges Recorded | Implemented | Every edge ended by a retirement, plain or contained cascade, carries `flip_map["deleted_at"]` naming the retiring batch. | |
| req-grid-flip-retirement-3 | Cascade Nodes Recorded | Implemented | Every node retired by a contained cascade carries the entry. | |
| req-grid-flip-retirement-4 | Fail-Closed With The Tombstone | Implemented | If the entry cannot be written, or the retirement reaches it with no retiring batch, the retirement rolls back and the object stays live. | |
| req-grid-flip-retirement-5 | Repeat Delete Leaves It Alone | Implemented | A repeat delete of a retired object does not rewrite the entry. | |

### FLIP Moves Only On Change
----
RID: `req-grid-flip-change`

Status: `Implemented`

A FLIP entry names the batch that last **changed** the value at a field path, or first asserted it. A write that repeats what is already stored does not move the entry.

#### Status Details
Pending amendment, Proposed and not built: `req-grift-yield` rule 7 and `req-grid-flip-nested` rule 10 add one exception to rule 3 below. A write by a different source that repeats the stored value moves an entry written by a yielding write. When that is built, rule 3 is amended in the same change, and the unchanged-write path, which today skips the typed save and so the FLIP stamp, gains the provenance-only write `req-grift-yield` rule 8 specifies.

Implemented for the service write pipeline and the GRIFT importer (Issue# 322 - tap). `tap_grid/write_classification.py` takes the snapshot, makes the comparison and yields the stamped set; `_execute_write_pipeline` in `tap_grid/services/_impl.py` takes the snapshot before it applies a payload, classifies after validation has cleaned the values to their stored types, and hands the stamped set to `BaseModel.save()` as `flip_changed_fields`. A create is unchanged: it stamps the fields its payload sent. Issue# 323 - tap holds the ruling; the design record is `docs/misc/doc-grid-batch-provenance-and-grift-patch-semantics.md`.

Before this, the touched set was taken from the shape of the payload: a patch stamped every field it named, a full replace the whole service-writeable surface, and a keep-absent replace every field the document sent, so a collector that re-sent an unchanged object re-pointed every sent field at the new batch.

Two things the comparison does that the rules below do not spell out. An integer and a float that are the same JSON number compare equal (`1` and `1.0`). First assertion applies only where FLIP is on for the type (`req-grid-flip-default`); an internal-only type has no entries to be missing.

#### Implementation
1. The write pipeline takes the object's stored values before it applies a payload and compares them, field by field, with the values after it. This one comparison is the source for FLIP, for the history decision (`req-grid-history-reobservation`) and for the spine pointers (`req-grid-entity-batch-pointers`).
2. A field whose value changed has its entry set to the writing batch.
3. A field the payload names, whose value did not change and which already has an entry, keeps its entry.
4. A field the payload names that has **no** entry yet is stamped even when the stored value does not move. This is the first assertion of the field. It is what turns a `null` nobody has looked at into a `null` a source asserted (`req-grid-node-observation`), so it counts as a change to what the grid knows.
5. A field the payload does not name is never stamped, whatever the verb. A field a full replace resets to its default is stamped only if the reset changed the stored value.
6. Comparison is by JSON value and is type-sensitive: `true` and `1` differ, `{}` and `{"k": null}` differ, object key order does not matter. Relations compare by id.
7. System-managed fields stay outside FLIP as `req-grid-flip-default-3` says, and are excluded from the comparison. The excluded list is kept in one place and a test fails when a system-managed field is added without it.
8. `req-grid-flip-default` rules 5 and 6 and `req-grid-service-write-keepabsent-6` state the same rule: touched and changed, or first asserted.
9. One writer is outside rule 2, and it is Proposed and not built: the adapter through which a migration applies a version step to stored rows (`req-grid-entity-model-version` rules 30 and 31 in `spec-grid-entity.md`). It changes values and stamps none of them. Each entry stays with the source that asserted the value, moved to a new field name where the step declares a rename. A write through the ordinary pipeline never takes this exception.

#### Development
The payload-shape rule was cheap and it made `flip_map` carry no more information than a single row-level batch stamp for collector-written data. Deriving the stamped set from a comparison is also what keeps the known-unknown distinction alive past the second write.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-grid-flip-change-1 | Repeat Leaves The Entry | Implemented | Writing an object again with identical values, by patch, replace, keep-absent replace or GRIFT import, leaves every `flip_map` entry pointing at the batch it pointed at before. | `tap_grid/tests/test_write_classification.py`: `test_repeat_leaves_every_entry`, `test_repeat_grift_import_leaves_every_entry` |
| req-grid-flip-change-2 | Change Moves One Entry | Implemented | A write that changes one field among several it sends moves that field's entry to the writing batch and no other. | `tap_grid/tests/test_write_classification.py`: `test_change_moves_one_entry` |
| req-grid-flip-change-3 | First Explicit Null Is Stamped | Implemented | A field created by omission has no entry; the first write that sends it as explicit `null` gives it one, although the stored value is still `null`. | `tap_grid/tests/test_write_classification.py`: `test_first_explicit_null_is_stamped` |
| req-grid-flip-change-4 | Repeat Explicit Null Is Not | Implemented | A second and third write sending the same explicit `null` leave that entry alone. | `tap_grid/tests/test_write_classification.py`: `test_repeat_explicit_null_is_not` |
| req-grid-flip-change-5 | Unnamed Field Never Stamped | Implemented | A replace that names one field leaves no entry on a field it did not name and whose value it did not change. | `tap_grid/tests/test_write_classification.py`: `test_unnamed_field_is_never_stamped` |
| req-grid-flip-change-6 | Type-Sensitive Comparison | Implemented | Replacing a stored JSON `true` with `1`, or `[false]` with `[0]`, is a change and moves the entry. | `tap_grid/tests/test_write_classification.py`: `test_type_sensitive_replace_is_a_change`, `test_values_compare_by_json_value_type_sensitively` |
