# tap-cares Run Configuration Specification

## Philosophy

A run configuration says what a collector or an emitter is to do on a run: what to collect or send, from or to where in the outside system's own terms, and how. Today there is no place to say it. `CollectorConfig` carries two ids (`tap_cares/collectors/config.py`), so every plugin that needed a setting put it in its secret envelope, the one channel it had (Issue# 308 - tap), or hardcoded it as a class constant. Settings in a secret load once per process, so changing a region list means a restart, and one fixed secret per component means one account per grid (Issue# 907 - tap, reasons 3, 4 and the restart comment).

This spec gives every collector and emitter one generic, history-tracked node for that, and a way for the component to say what shape its settings take. It adds one node type and one edge to core and nothing else: no per-component configuration types, no new run model, no transport. Everything here applies to collectors and emitters alike; where they differ (arming, and who may schedule them), the difference is stated. Actions are a third component kind under the same rules (`req-tap-cares-runconfig-action`).

Four lines hold the design together:

- **A configuration says what to do and how; the secret envelope holds the secret and what its liveness check needs.** The envelope keeps the credential plus exactly what an envelope-only check needs to reach the destination host and authenticate, so a credential can be checked without touching the grid. Whoever can edit a node must not be able to point a credential at another host (the rule `req-tap-cares-v0-emitter-7` states for emitter destinations).
- **One path, no silent defaults.** Every collector and emitter declares whether it is configurable; nothing is inferred from silence. A component that is not configurable still runs through a configuration, the one its plugin ships, so every schedule, run, job and batch points at a configuration.
- **Every run records four things.** The configuration's uuid and revision, and the component's uuid and code version. No override at launch time, on a schedule, or in code; the history row answers what a run ran with.
- **A configuration that does not fit its component does not run.** It is refused at save, and if code moves under it, it fails phase 1 as `misconfigured`. It never runs with fields dropped.

Owner rulings 2026-11-25 on Issue# 907 - tap set every rule here; this spec is where they become canon.

## Goals

|    |              |                                                                 |
| :---: | ---       | ---                                                             |
| 1. | One Node     | One generic, history-tracked node type serves every collector and emitter |
| 2. | Declared     | Every component declares its configurability in code; nothing is inferred |
| 3. | Credential Stays Put | Where a credential is sent never moves out of the operator's secret envelope |
| 4. | Traceable    | Every run and every batch it writes names the configuration, its revision, the component and its code version |
| 5. | Fresh        | A settings change takes effect on the next run with no restart |
| 6. | Fails Closed | An invalid, unmigratable or contradictory configuration refuses to run and says so |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-cares-runconfig-model | [RunConfiguration Model](#runconfiguration-model) | Proposed | One generic, history-tracked, KEYLESS `RunConfiguration` node addressed by its own UUIDv7: name, description, `configurability`, settings, schema id and version, secret ref |
| req-tap-cares-runconfig-edge | [CONFIGURES Edge](#configures-edge) | Proposed | Exactly one `CONFIGURES` edge to a `Collector` or `Emitter`; a configurable component may have many configurations |
| req-tap-cares-runconfig-schema | [Declared Configurability](#declared-configurability) | Proposed | Every component declares exactly one of `CONFIG_SCHEMA` (with `CONFIG_SCHEMA_VERSION`) or `RUN_CONFIGURATION = NOT_CONFIGURABLE`; registration refuses neither or both, and a schema outside the form-safe subset or with a secret-typed field |
| req-tap-cares-runconfig-not-configurable | [The Not-Configurable Configuration](#the-not-configurable-configuration) | Proposed | A not-configurable component's plugin ships its one `not_configurable` configuration as a GRIFT seed; users never write it |
| req-tap-cares-runconfig-seed-guard | [Configuration Seeds Checked Twice](#configuration-seeds-checked-twice) | Proposed | The `schedule-grift-targets` guard and boot preflight check schedule targets, `CONFIGURES` natural keys and one-not-configurable-per-component; a contradictory configuration refuses to run |
| req-tap-cares-runconfig-mode-switch | [Switching Modes](#switching-modes) | Proposed | The plugin release that changes a declaration swaps the seed; a configuration that contradicts its component's declaration never runs; schedules on it fail loudly |
| req-tap-cares-runconfig-validation | [Validation At Save](#validation-at-save) | Proposed | Every write path refuses settings that fail the component's current schema |
| req-tap-cares-runconfig-schema-migration | [Schema Evolution](#schema-evolution) | Proposed | Component-shipped migrations applied by core as a new revision; unmigratable means invalid, never run with fields dropped |
| req-tap-cares-runconfig-credential | [Credential Reference And The Destination Rule](#credential-reference-and-the-destination-rule) | Proposed | A configuration names its secret by `scope:key`, of a kind the component declares and of its own plugin scope or one it declares; the envelope keeps only what an envelope-only liveness check needs; a configured account is verified |
| req-tap-cares-runconfig-credential-deviation | [Destination Deviation](#destination-deviation) | Backlog | A mechanism to deviate from the destination rule, proposed when someone hits the pain point |
| req-tap-cares-runconfig-selection | [Which Configuration A Run Uses](#which-configuration-a-run-uses) | Proposed | Every schedule targets one configuration by uuid; a manual run picks one; one configuration needs no choice; no launch-time overrides; current revision only |
| req-tap-cares-runconfig-delivery | [Delivery To Code](#delivery-to-code) | Proposed | `CollectorConfig` and `EmitterConfig` always carry the configuration id, revision, settings and secret ref, from one coherent snapshot read under the row lock at run start |
| req-tap-cares-runconfig-traceability | [The Four-Part Run Record](#the-four-part-run-record) | Proposed | Each job and each batch it writes records the configuration uuid and revision and the component uuid and code version; no node or plugin-table field, no hash |
| req-tap-cares-runconfig-series | [The Configuration Is The Observation Series](#the-configuration-is-the-observation-series) | Proposed | The previous run, and all state carried between runs, is the same configuration's; a new `secret_ref` starts a new series; emitters carry none |
| req-tap-cares-runconfig-concurrency | [Declared Overlap, Refused At The Limit](#declared-overlap-refused-at-the-limit) | Proposed | Every component declares `OVERLAP_WITHIN_CONFIGURATION` and `OVERLAP_ACROSS_CONFIGURATIONS`; an optional tighten-only `max_concurrent_runs` per configuration; atomic admission; a run at the limit is refused and recorded, never queued |
| req-tap-cares-runconfig-capabilities | [Capabilities](#capabilities) | Proposed | `cares.configure`; `cares.run_collectors` widened, `cares.run_emitters`; collector schedules keep `cares.manage_schedules` / `cares.toggle_schedules`, emitter schedules `cares.schedule_emitters`; grid-wide in v0 |
| req-tap-cares-runconfig-self-test | [Readiness Takes The Configuration](#readiness-takes-the-configuration) | Proposed | Core's `misconfigured` check on every run of either kind; a collector's `self_test(config)` takes the configuration |
| req-tap-cares-runconfig-emitter-arming | [Emitter Arming Binds The Configuration](#emitter-arming-binds-the-configuration) | Proposed | Arming moves to the configuration and binds code identity, revision and secret ref; any change re-arms; seeding never arms |
| req-tap-cares-runconfig-web | [Web Surfaces](#web-surfaces) | In Development | Configuration list and page, typed editor, "Not configurable" label, seeded warning, Run per configuration on the CARES landing page, configuration column on job tables |
| req-tap-cares-runconfig-boot | [Boot Profile Configurations](#boot-profile-configurations) | In Development | Profile `configurations` section addressed by uuid and validated offline in preflight; plugins seed configurations; step `secrets` stays strings |
| req-tap-cares-runconfig-action | [Actions Are A Third Component Kind](#actions-are-a-third-component-kind) | Proposed | Every rule here that names a collector or an emitter as the component applies to an action; an action follows the collector wherever the two differ, and has no arming |
| req-tap-cares-runconfig-stamp-dimensions | [Stamp Dimensions](#stamp-dimensions) | In Development | A configuration's `stamp_dimensions` map is stamped on every node and edge its runs write, by the GRIFT importer from the run's write scope, for collectors, actions and receivers; the configuration's value wins, and an overwrite is reported as a warning while the run completes; the batch records the applied stamp; optional on every write path, an absent field or `{}` stamps nothing; additive, not breaking |
| req-tap-cares-runconfig-reconcile | [Reconcile Authority And Budget](#reconcile-authority-and-budget) | Implemented | A run retires only when both the collector and its configuration allow it; the budget is the configuration's, required, with no default; both fields are required on a collector's configuration and refused on an action's, an emitter's or a receiver's; the collector's budget field is dropped in the 0.10 build; both fields required from the first 0.10 boot, fresh grid only (no staged rollout, no migration); the collector context shows the run's authority and budget read-only |
| req-tap-cares-runconfig-backlog | [Deferred Configuration Work](#deferred-configuration-work) | Backlog | Seeded-configuration ownership, cloning, one-off configurations, refinements in Issue# 1394 - tap, scoped grants (Issue# 1204 - tap), SIDE_EFFECTS (Issue# 1371 - tap), the rest of Issue# 907 - tap |

## RunConfiguration Model
----
RID: `req-tap-cares-runconfig-model`

Status: `Proposed`

`RunConfiguration` is a standard `BaseModel` node declared in `tap_cares` through the `add-model` skill. There is one such type for every collector and emitter; a plugin does not declare its own configuration node type. Default dimension `{"tap.cares": "run_configuration"}`.

It is **user-creatable**, not `INTERNAL_ONLY`, on the `Schedule` precedent (`req-tap-cares-scheduler-model-6`): users write a configurable component's configurations through the standard CRUD API, the editor and boot, and a plugin may seed them through GRIFT (`req-tap-cares-runconfig-boot`). A `not_configurable` configuration is written only by its plugin's seed (`req-tap-cares-runconfig-not-configurable`). Every write routes through a `tap_cares` configuration service so that validation (`req-tap-cares-runconfig-validation`) is the same on every path.

It is `NATURAL_KEY = KEYLESS` with the reason "authored, not observed" (`req-grid-entity-natural-key-5`), with no natural key. It is addressed by its own entity id: one minted by the service for a configuration created through the API or editor, and for a plugin seed or a boot profile entry a real UUIDv7 that the author mints once and writes into the bundle or profile, exactly as plugin seeds do (`req-grift-seed-ids-real` in `tap_grid/specs/spec-grift-seed-ids-real-uuid7.md`).

| Field | Type | Meaning |
| --- | --- | --- |
| `name` | string | Required, human-readable |
| `description` | string | Plain text: what this configuration is for |
| `configurability` | short text | `configurable` for a configuration of a component that declares `CONFIG_SCHEMA`; `not_configurable` for the one configuration of a component that declares `RUN_CONFIGURATION = NOT_CONFIGURABLE` |
| `settings` | JSON object | The settings, valid against the schema named below. Always `{}` when `not_configurable` |
| `schema_id` | short text | The `$id` of the `CONFIG_SCHEMA` the settings were validated against; empty when `not_configurable` |
| `schema_version` | integer, nullable | The `CONFIG_SCHEMA_VERSION` the settings were validated against; null when `not_configurable` |
| `secret_ref` | short text | The envelope this configuration uses, as `scope:key` (`req-tap-cares-runconfig-credential`); empty when it names none |
| `seeded_by` | short text | Optional. Says which seed writes this configuration again at every boot, so the UI can warn that an edit will be overwritten. It is set by the seed itself, never inferred. The values are an open list; the conventions are `plugin:<slug>` for a plugin seed and `boot_profile:<name>` for a profile entry (`req-tap-cares-runconfig-boot`) |
| `max_concurrent_runs` | integer, nullable | Optional tighten-only cap on live runs of this configuration; null means no extra cap (`req-tap-cares-runconfig-concurrency`) |
| `import_workers` | integer, nullable | How many worker processes `ctx.submit_grift_batches` imports a phase on; 1 imports in the run's own process. Null declares none, and the call then refuses to run: nothing defaults it. Allowed only where the component declares `PARALLEL_IMPORT = True`. More than 1 is counted against the instance's `TAP_IMPORT_WORKERS_TOTAL` at kickoff and again when the run starts; a run that does not fit is refused with `refusal_reason` `import_workers_refused` (rule 20). Each worker costs about 300 MB resident and one database connection (`req-tap-cares-collector-parallel` rule 11) |
| `send_authority`, `armed_emitter_version`, `armed_source_hash`, `armed_history_id`, `armed_version`, `armed_secret_ref` | | Emitter arming (`req-tap-cares-runconfig-emitter-arming`); written only by `arm_emitter`, empty on a collector's configuration |

The configuration's **revision** is the exact history row read, pinned by its simple_history `history_id` (an assigned row id), with `Entity.version` recorded beside it for display (owner ruling 2026-11-25). A run, its batches and emitter arming pin `history_id`, and every lookup ("what did this run use", arming's binding) goes by it. A time-travel ordinal, version N, maps to the Nth history row ordered by `history_id` alone, never by `history_date`; it equals `Entity.version` under the invariant of `req-grid-history-version` (`tap_grid/specs/spec-grid-history.md`). Edits are ordinary history-tracked writes, recorded with their actor on their batch like any other write; there is no separate audit batch for them. Deletion is the service-layer tombstone, or a GRIFT `deletes` entry in a plugin's seed bundle.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-model-1 | One Generic Type | Proposed | `tap_cares` declares `RunConfiguration` with the fields in the table, `KEYLESS` with a stated reason and no natural key; no plugin declares a configuration node type of its own. | Per-component types are out unless a reason appears later. |
| req-tap-cares-runconfig-model-2 | User-Creatable Through One Service | Proposed | `RunConfiguration` is not `INTERNAL_ONLY`; a create or patch of a `configurable` configuration through the CRUD API, the editor, boot and GRIFT all pass through the same validation. | `Schedule` precedent. |
| req-tap-cares-runconfig-model-3 | Revision Is A Pinned History Row | Proposed | Each write that changes a configuration increments its `Entity.version` and leaves one history row carrying the settings, the secret ref and the actor of that write; a pinned `history_id` retrieves exactly that row. | |
| req-tap-cares-runconfig-model-4 | Addressed By Its Own UUIDv7 | Proposed | A configuration seeded by a plugin bundle or a boot profile carries the author-minted UUIDv7 written there, and the same id on every reimport; no id is derived from a name or a component. | `req-grift-seed-ids-real`. |
| req-tap-cares-runconfig-model-5 | No Secret Material | Proposed | No field of `RunConfiguration` holds secret material; `secret_ref` is a reference (`req-tap-cares-secrets-scope-2`). | |
| req-tap-cares-runconfig-model-6 | Configurability Matches The Declaration | Proposed | A write whose `configurability` is not the one its component's declaration requires is refused. | Named for what it means. |
| req-tap-cares-runconfig-model-7 | Seeded By Is Data | Proposed | A configuration written by a seed or profile entry that sets `seeded_by` carries that value, and one whose source sets none carries none. Core never derives `seeded_by` from where a write came from. | Owner ruling 2026-11-27. |

## CONFIGURES Edge
----
RID: `req-tap-cares-runconfig-edge`

Status: `Proposed`

```text
RunConfiguration --CONFIGURES--> Collector | Emitter | Action | Receiver
```

`CONFIGURES` is declared by `tap_cares` through the `add-edge` skill. It is naked (no `property_schema`). Every `RunConfiguration` has exactly one, to the component it configures. A configurable component may have any number of configurations; until it has one it cannot be run. A not-configurable component has exactly one (`req-tap-cares-runconfig-not-configurable`).

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-edge-1 | Exactly One Target | Proposed | A `RunConfiguration` with no `CONFIGURES` edge, or with two, is refused at the close of the write that would leave it so; the target is a `Collector`, an `Emitter`, an `Action` or a `Receiver` and nothing else. | `Receiver` added by `req-tap-cares-receiver-amendments` (owner ruling 2026-12-04, Q29a). A receiver's configuration is activated rather than armed or scheduled (`req-tap-cares-receiver-activation` in `spec-tap-cares-receiver.md`). |
| req-tap-cares-runconfig-edge-2 | Many Per Component | Proposed | Two configurations of one configurable collector, or of one configurable emitter, each with its own settings, can both exist and each can run. | Issue# 907 - tap reason 3: two accounts on one grid. |
| req-tap-cares-runconfig-edge-3 | Binding Is Fixed | Proposed | A configuration's `CONFIGURES` edge is written once, when the configuration is created, and is never retargeted or replaced; a write that would point an existing configuration at another component is refused, whatever capabilities the actor holds. To configure a different component, create a new configuration. So what a schedule dispatches changes only through `SCHEDULED_TARGET` writes, which the schedule gates cover. | Closes a path around the schedule gates (unified AI review of PR# 1388 - tap). |

## Declared Configurability
----
RID: `req-tap-cares-runconfig-schema`

Status: `Proposed`

**No silent defaults.** Every collector and emitter class declares, in its code, exactly one of:

```python
# configurable
CONFIG_SCHEMA: ClassVar[dict]          # a JSON Schema document with an "$id"; top-level type "object"
CONFIG_SCHEMA_VERSION: ClassVar[int]   # 1 or more; raised when the shape changes

# or not configurable
RUN_CONFIGURATION = NOT_CONFIGURABLE   # tap_cares.NOT_CONFIGURABLE, a named constant
```

Registration (`register_collector`, `register_emitter`) refuses a class that declares neither, and one that declares both, with an error naming both choices. An undeclared class is never inferred to be either. A configurable class declares both `CONFIG_SCHEMA` and `CONFIG_SCHEMA_VERSION`. The declaration is all a not-configurable class says in code: its configuration's id and secret ref are in its plugin's seed (`req-tap-cares-runconfig-not-configurable`).

Registration also refuses a configurable class whose schema is not in the **form-safe subset**:

- it uses `anyOf`, `allOf`, `not`, `if` / `then` / `else`, `patternProperties`, `prefixItems`, or any `dependent*` keyword;
- it uses `oneOf` other than as a choice among objects each discriminated by a `const` on a property all the options share;
- it has a **secret-typed field**: a property marked `writeOnly: true` or `format: "password"`. A secret is never in a configuration (`req-tap-cares-runconfig-credential`).

Ordering and multiline hints (`order`, `multiline`) are allowed as annotations; they affect only how the form is drawn.

The subset exists so that one generic form can draw any component's settings. It follows the prior art of Airbyte's connector specification, which restricts JSON Schema to what its form renderer can draw and discriminates `oneOf` options by a constant.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-schema-1 | Declared In Code | Proposed | A class declaring `CONFIG_SCHEMA` without `CONFIG_SCHEMA_VERSION`, or the reverse, or a version that is not an integer of 1 or more, or a schema without `$id` or whose top-level type is not `object`, is refused at registration. | |
| req-tap-cares-runconfig-schema-2 | Form-Safe Subset Enforced | Proposed | Registration refuses each listed keyword, and a `oneOf` whose options are not all objects discriminated by a shared `const`; `order` and `multiline` are accepted. | |
| req-tap-cares-runconfig-schema-3 | No Secret-Typed Field | Proposed | Registration refuses a schema with a property marked `writeOnly: true` or `format: "password"`. | |
| req-tap-cares-runconfig-schema-4 | Exactly One Declaration | Proposed | A collector or emitter class declaring neither `CONFIG_SCHEMA` nor `RUN_CONFIGURATION = NOT_CONFIGURABLE` is refused at registration, and so is one declaring both; each error names both choices. | Undeclared is never inferred. |

## The Not-Configurable Configuration
----
RID: `req-tap-cares-runconfig-not-configurable`

Status: `Proposed`

**One path, one shape.** A component declaring `RUN_CONFIGURATION = NOT_CONFIGURABLE` ships its one configuration as a GRIFT seed in its own plugin: an author-minted UUIDv7, `configurability = not_configurable`, `settings = {}`, its `secret_ref` if it uses a secret, and a `CONFIGURES` edge that names the component through GRIFT's natural-key endpoint (`to_key`, `req-grid-import-grift-edge-endpoints`), for example `{"entity_type": "collector", "key": {"collector_registry": "zizmor:zizmor"}}`. `Collector` and `Emitter` declare natural keys on their registry keys for this (`req-tap-cares-collector-model-13`; `req-tap-cares-v0-emitter-4`), owner ruling 2026-11-25. A seed never names a component by entity id. It is imported at population under the plugin's program actor, like the plugin's other seeds.

Users never write it: `cares.configure` is refused on a `not_configurable` configuration, through the editor, the API, a boot profile or any GRIFT import other than its own plugin's seed. No second configuration may exist for that component. It changes only when its plugin ships a changed seed, and it is removed only by the plugin's seed (a GRIFT `deletes` entry) or with its component. Schedules, runs, jobs and batches use it exactly as they use any other configuration. A not-configurable emitter's seed never arms it (`req-tap-cares-runconfig-emitter-arming`).

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-not-configurable-1 | Shipped As A Seed | In Development | After population, a not-configurable collector or emitter has exactly the one configuration its plugin's seed declares, with that seed's UUIDv7, `configurability = not_configurable`, `settings = {}` and its `secret_ref`; a second boot writes nothing new. | |
| req-tap-cares-runconfig-not-configurable-2 | Users Never Write It | In Development | An edit or delete of a `not_configurable` configuration through the editor, the API, a boot profile or another plugin's bundle is refused, even for an actor holding `cares.configure`. | |
| req-tap-cares-runconfig-not-configurable-3 | No Second Configuration | In Development | Creating any further configuration for a not-configurable component is refused on every path. | |

## Configuration Seeds Checked Twice
----
RID: `req-tap-cares-runconfig-seed-guard`

Status: `Proposed`

The rule "exactly one `not_configurable` configuration per not-configurable component, none for a configurable one" and the rule "every schedule targets a real configuration" are enforced loudly at two points, and refused once more at run time.

- **Authoring time.** The `schedule-grift-targets` guard (`tap_cares/guards/schedule_grift.py`, today checking collector derived ids under `req-tap-cares-collector-model-10`) checks instead that every bundle `SCHEDULED_TARGET` resolves to a `RunConfiguration` seeded in a plugin bundle, or declared in a boot profile entry, that `CONFIGURES` a registered collector or emitter; that every seed's `CONFIGURES` natural-key endpoint resolves to a registered component; and that each `NOT_CONFIGURABLE` component has exactly one seeded `not_configurable` configuration while a configurable component has none.
- **Boot.** Population preflight refuses, before any grid write, a profile whose enabled plugins' seeds and profile entries break either rule, naming the component and the configurations.
- **Run.** A run of a component whose configurations contradict its declaration is refused, naming the component and the configuration.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-seed-guard-1 | Schedule Targets Resolve | In Development | The guard fails a bundle `SCHEDULED_TARGET` whose uuid is not a `RunConfiguration` seeded in a plugin bundle or a boot profile entry, or whose configuration does not `CONFIGURES` a registered collector or emitter, or whose configuration `CONFIGURES` an emitter: no plugin bundle schedules an emitter, so an install never schedules a send (`req-tap-cares-v0-emitter-4`); an emitter schedule is an operator write under `cares.schedule_emitters`. | Replaces the derived-id check. |
| req-tap-cares-runconfig-seed-guard-2 | One Not-Configurable Seed | In Development | The guard fails a `NOT_CONFIGURABLE` component with no seeded `not_configurable` configuration or with two, and a configurable component with any. | |
| req-tap-cares-runconfig-seed-guard-3 | Boot Refuses | In Development | A profile whose enabled seeds break either rule aborts in preflight before any grid write, naming the component. The rules judge what the profile seeds: each plugin once, however many steps name it, and only the bundles its steps name (a step naming no bundle seeds them all). A profile that seeds a schedule seeds the configuration it targets too; boot does not pull one in. | Found by the regscale playground boot, 2026-11-28: two steps for one plugin counted its one configuration twice. |
| req-tap-cares-runconfig-seed-guard-4 | Run Refuses | In Development | A run of a component whose configurations contradict its declaration is refused before any write, naming the component and configuration. | |
| req-tap-cares-runconfig-seed-guard-5 | CONFIGURES Keys Resolve | In Development | The guard fails a seed whose `CONFIGURES` endpoint is not a natural key, or whose `collector_registry` / `emitter_registry` names no registered collector or emitter. | |
| req-tap-cares-runconfig-seed-guard-6 | Configurations Seed First | In Development | Boot seeds the profile's run-configuration bundles (those carrying `run_configuration` nodes, of the bundles its steps name), each once and in step order, after the offline secret check (which, failing under `on_failure=abort`, aborts before them, `req-boot-obs-preflight-6`) and before the live collector preflight, then the remaining seeds in their declared order; a step naming only such a bundle is not seeded again. Boot-profile configurations (P6) seed in the same step. | Owner ruling 2026-11-28 (cares-config Q16): a collector cannot self-test without its configuration, and configuration bundles name collectors only by natural key, which the reconcile has already written. |

## Switching Modes
----
RID: `req-tap-cares-runconfig-mode-switch`

Status: `Proposed`

A component moves from `NOT_CONFIGURABLE` to a `CONFIG_SCHEMA`, or back, in a plugin release. That release removes the old `not_configurable` seed (a GRIFT `deletes` entry) when it leaves `NOT_CONFIGURABLE`, and ships the new one when it enters it. Nothing follows on its own: a configuration whose `configurability` contradicts its component's current declaration refuses to run, naming itself and the declaration, and a schedule targeting it, or targeting a removed configuration, fails loudly at every due slot (a `failed` fire whose `summary` names the configuration) until someone retargets it. It never silently follows to a new configuration.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-mode-switch-1 | The Release Swaps The Seed | Proposed | A plugin release that changes a component's declaration removes the old `not_configurable` seed or ships the new one, and the guard (`req-tap-cares-runconfig-seed-guard-2`) passes on it. | |
| req-tap-cares-runconfig-mode-switch-2 | Contradiction Refuses To Run | In Development | A `configurable` configuration of a component now `NOT_CONFIGURABLE`, or the reverse, refuses to run, naming itself and the declaration. | |
| req-tap-cares-runconfig-mode-switch-3 | Schedules Fail Loudly | In Development | A schedule targeting a contradictory or removed configuration records a `failed` fire naming it at every due slot, starts no run, and is not retargeted by core. | |

## Validation At Save
----
RID: `req-tap-cares-runconfig-validation`

Status: `Proposed`

A write that would leave a configuration's settings invalid against its component's current `CONFIG_SCHEMA` is refused, whatever path it comes by: the editor, the API, a GRIFT import, or boot. The refusal names each failing field. On a valid write the service stamps `schema_id` and `schema_version` from the schema it validated against; a caller does not supply them. A `not_configurable` configuration accepts only `settings = {}` and only from its plugin's seed (`req-tap-cares-runconfig-not-configurable`).

The arming fields are not writable through this service (`req-tap-cares-runconfig-emitter-arming`).

**Where it runs.** Every path writes through `write_batch`, so the rules live there, not only in a service: the row's write hook stamps the schema from the component it finds through its live `CONFIGURES` edge or the one the same batch is about to write, and `validate()` checks the settings, configurability, cap and arming fields, refusing per field; the edge rules run in the batch's pre-commit consistency phase (`req-grid-service-batch-precommit-consistency-8`). Settings are validated when a write sets them; a write that leaves them alone keeps the stored stamp, so a rename of a configuration at an older schema version is not refused (the run migrates it). A caller-supplied `schema_id` or `schema_version` is refused by the CRUD schema.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-validation-1 | Refused On Every Path | In Development | The same invalid settings are refused through the editor, the API, a GRIFT import and boot, and nothing is written. | |
| req-tap-cares-runconfig-validation-2 | Schema Stamp Derived | In Development | After a valid write, `schema_id` and `schema_version` equal the component's current schema; values a caller supplies for them are ignored or refused, never stored. | |
| req-tap-cares-runconfig-validation-3 | Arming Fields Closed | In Development | A write through the configuration service that changes any arming field is refused. | |

## Schema Evolution
----
RID: `req-tap-cares-runconfig-schema-migration`

Status: `Proposed`

When a configurable component raises `CONFIG_SCHEMA_VERSION`, it may ship migration functions, one per step, each taking the settings at one version and returning them at the next. They are pure: no grid read, no write, no I/O. When a run reads a configuration whose `schema_version` is lower than the component's current one, core applies the steps in order, validates the result against the current schema, and writes it as a new revision authored by the component's program actor, before the run goes on; the run records that new revision. The read and the migration happen inside the run-start snapshot (`req-tap-cares-runconfig-delivery`): the migration write carries `entity_expected_version` equal to the revision it migrated from, so a migration computed from a stale revision is refused rather than overwriting a newer edit, and of two workers racing to migrate the same revision exactly one write lands; the other re-reads and finds the configuration current.

Owner ruling 2026-11-27 adds three rules:

- **The chain is checked at registration.** Registration refuses a configurable component whose migration steps from 1 to its `CONFIG_SCHEMA_VERSION` have a gap.
- **The editor and the list migrate before validating.** They apply the same pure steps to a configuration's stored settings before validating or drawing them, so a configuration at version 1 opens cleanly against a version 2 schema. Only a run writes the migrated revision; a save from the editor writes at the current version through the configuration service. The editor shows the migrated settings, so its save writes them as shown, stamped at the current version, even when only the name changed: an edit save completes a pending migration, under the editor's actor. Opening the editor writes nothing.
- **Core ships two author test helpers:** `assert_config_schema(cls)`, which checks a component's declaration as registration would, and `assert_migrates(cls, from_fixture, expected)`, which applies the steps to `from_fixture` and asserts the result equals `expected` and validates against the current schema.

A configuration is **invalid** when its settings fail the current schema, when it cannot be migrated (a missing step, a step that raises, a result that fails the schema), or when its `schema_version` is higher than the code's. An invalid configuration:

- refuses to run: the run ends `misconfigured` before any work (`req-tap-cares-runconfig-self-test`), and nothing is written but the job's own record;
- is flagged on its page (`req-tap-cares-runconfig-web`);
- never runs with unknown fields dropped or defaults silently filled.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-schema-migration-1 | Migrated As A New Revision | In Development | A configuration at version 1 of a component now at version 2 with a 1→2 step is migrated when a run reads it; the new revision is authored by the component's program actor and the run records it. | |
| req-tap-cares-runconfig-schema-migration-2 | Unmigratable Is Invalid | In Development | With no step, a step that raises, or a result failing the schema, the run ends `misconfigured`, writes no batch, and the configuration is unchanged. | |
| req-tap-cares-runconfig-schema-migration-3 | Never Run With Fields Dropped | In Development | Settings carrying a field the current schema does not allow fail validation; no run strips the field and proceeds. | |
| req-tap-cares-runconfig-schema-migration-4 | Newer Than The Code | In Development | A configuration whose `schema_version` is above the component's current version is invalid and is not rewritten. | A downgrade does not migrate backwards. |
| req-tap-cares-runconfig-schema-migration-5 | Migration Cannot Overwrite An Edit | In Development | A migration whose `entity_expected_version` no longer matches the configuration's version is refused and writes nothing; an edit made between the read and the migration survives. | |
| req-tap-cares-runconfig-schema-migration-6 | Gapped Chain Refused | Proposed | A configurable component at `CONFIG_SCHEMA_VERSION = 3` that ships steps 1→2 but not 2→3 is refused at registration, naming the missing step; one with every step is accepted. | Owner ruling 2026-11-27. |
| req-tap-cares-runconfig-schema-migration-7 | Editor And List Migrate First | In Development | A configuration stored at version 1 of a component now at version 2 with a 1→2 step opens in the editor with its migrated settings and no validation error, and the list shows it valid; opening it writes nothing. | Owner ruling 2026-11-27. |
| req-tap-cares-runconfig-schema-migration-8 | Author Test Helpers | Proposed | Core exports `assert_config_schema(cls)`, which fails on a declaration registration would refuse, and `assert_migrates(cls, from_fixture, expected)`, which fails when the migrated fixture differs from `expected` or fails the current schema. | Owner ruling 2026-11-27. |

## Credential Reference And The Destination Rule
----
RID: `req-tap-cares-runconfig-credential`

Status: `Proposed`

A configuration names the envelope it uses by `scope:key` in `secret_ref`. It may name only an envelope of a kind its component declares: an emitter declares its kind with `SECRET_KIND` / `SECRET_SCHEMA` (`req-tap-cares-v0-emitter`); a collector declares the kinds its configurations may name, each with its data schema, in a `SECRET_KINDS` mapping on its class. A component that declares no kind has configurations with no `secret_ref`. A not-configurable component's `secret_ref` is written in its plugin's seed, where today's collectors hardcode a fixed `SecretRef` in code. **Scope (owner ruling 2026-11-29, cares-config Q31, Issue# 1430 - tap).** A configuration names an envelope of its component's own plugin scope, the scope half of the component's `scope:key` registry key, or of a scope the component declares in a `SECRET_SCOPES` tuple on its class. Nothing is shared by inference, and there is no default allow-list. Registration refuses a `SECRET_SCOPES` that is not a non-empty tuple of scopes, or that is declared by a component declaring no secret kind. The scope is checked before the envelope is looked up: on every write path (the configuration service, boot profile entries, both in preflight and on apply, GRIFT and seed imports) the refusal is on the `secret_ref` field; a stored configuration now out of scope is invalid on the list and page; and its runs are refused before the envelope is resolved. At save, a malformed ref, or a ref to a loaded envelope whose kind the component does not declare, is refused; an envelope not loaded at save time is not refused there, because secrets are provisioned off-grid. At run start, the envelope must resolve, be of a declared kind and validate against that kind's schema (`require_secret_kind(data_schema=...)`, `req-tap-cares-secrets-validation`), or the run ends `misconfigured`. Secret rotation is unchanged: restart to rotate (`req-tap-cares-secrets-rotation`).

**Rotation contract (owner ruling 2026-11-27).** Replacing the credentials stored at a `secret_ref` keeps the same observation series (`req-tap-cares-runconfig-series`): it is the same account under a new credential. Pointing a configuration at a different account means a new `secret_ref`, which starts a new series, or a full reset. A component that can verify the account identity behind its credential does so at run start: it records that identity in its batch's `metadata.run_configuration`, and ends the run `misconfigured` when it differs from the identity recorded by the configuration's previous run (`req-tap-cares-runconfig-series`).

**The destination rule: the liveness test (owner ruling 2026-11-27, replacing the 2026-11-25 list).** The secret envelope holds the credential and exactly the settings an envelope-only liveness check needs to reach the destination host and prove the credential authenticates, so a secret can be checked as present, kind-matched and alive without touching the grid. Every other setting, the operational ones that tell a component what to do once it is authenticated, belongs in a configuration and not in the envelope. A secret should carry nothing that need not be kept with it: settings in an envelope were an anti-pattern this closes. By name in today's plugins, the envelope keeps API base URLs and hosts (`api_base_url`, `base_url`, `api_host`), `scheme`, TLS trust (`ca_bundle`, `ssl_verify`) and download mirrors, and for an emitter, its destination (`req-tap-cares-v0-emitter-7`). These move to a configuration: account and subscription selectors that a login does not need (anchore `account`, qualys `subscription`), an AWS assume-role `role_arn` with its `role_session_name` and `duration_seconds` (`sts:GetCallerIdentity` proves the base credential without a role, and "viable" means the credential authenticates), owner, repositories, regions, scope, limits, persona and selection. A field the vendor's authentication call cannot work without stays, whatever it is called; each plugin's cut-over checks this against the vendor's API. A component that selects an account in its configuration and can learn from the vendor which account its credential reached checks at run start that the two agree, and ends the run `misconfigured` when they differ (the rotation contract above). grype's and vuln_mosaic's mirror settings stay in their operator settings files (`tap_plugin/grype/settings.py`, `tap_plugin/vuln_mosaic/settings.py`), on purpose. The rule is a contract on the component's schema author, checked in review; core cannot tell from a schema what a field means.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-credential-1 | Ref Limited To Declared Kinds | In Development | Saving a configuration whose `secret_ref` names a loaded envelope of a kind its component does not declare is refused; one of a declared kind is accepted. | |
| req-tap-cares-runconfig-credential-2 | Checked Again At Run Start | In Development | A run whose configuration's envelope is missing, of an undeclared kind, or invalid against its kind's schema ends `misconfigured` and writes no batch. | |
| req-tap-cares-runconfig-credential-3 | Two Credentials, Two Configurations | In Development | Two configurations of one configurable collector or emitter naming different envelopes each run with their own envelope. | Issue# 907 - tap reason 3. |
| req-tap-cares-runconfig-credential-4 | Liveness Settings Stay In The Envelope | Proposed | No `CONFIG_SCHEMA` in core or in a first-party plugin declares a field an envelope-only liveness check needs to reach the destination or authenticate; such settings are read from the envelope, and no envelope schema carries a setting that check does not need. | Review contract; owner ruling 2026-11-27. |
| req-tap-cares-runconfig-credential-6 | Configured Account Verified | In Development | A component whose configuration selects an account, and whose vendor reports the account a credential reached, ends a run `misconfigured` before any batch when the two differ. | Owner ruling 2026-11-27; qualys and anchore at their cut-over. |
| req-tap-cares-runconfig-credential-7 | Ref Limited To The Component's Scopes | In Development | Saving a configuration whose `secret_ref` scope is neither its component's own plugin scope nor one the component declares in `SECRET_SCOPES` is refused on the `secret_ref` field, through the configuration service, a boot profile entry (in preflight, before any write) and a GRIFT or seed import, and nothing is written; a ref of the own scope or a declared scope is accepted, and no other component's declaration counts. | Owner ruling 2026-11-29 (cares-config Q31); Issue# 1430 - tap. |
| req-tap-cares-runconfig-credential-8 | Extra Scopes Declared | In Development | A component declares the extra envelope scopes its configurations may name as a non-empty `SECRET_SCOPES` tuple; registration refuses one that is not a tuple of scopes, is empty, names a `scope:key`, or is declared by a component declaring no secret kind. Undeclared means its own scope only. | Explicit over silent. |
| req-tap-cares-runconfig-credential-9 | Out Of Scope Refuses To Run | In Development | A stored configuration whose `secret_ref` is now out of scope is flagged invalid by `configuration_state`, naming `secret_ref`, and a run of it ends `misconfigured` before its envelope is resolved. | |
| req-tap-cares-runconfig-credential-5 | Rotation Keeps The Series | In Development | After the credentials stored at a configuration's `secret_ref` are replaced, the next run's previous run is the one before the replacement; a component that verifies account identity ends a run `misconfigured` when the identity behind its credential differs from the one recorded in the batch metadata of the configuration's previous run; an emitter, which writes no result batch, records it on its `EmissionJob.account_identity` through `ctx.confirm_account(identity)`, before its first send. | Owner ruling 2026-11-27; another account is a new `secret_ref` or a full reset. |

## Destination Deviation
----
RID: `req-tap-cares-runconfig-credential-deviation`

Status: `Backlog`

A mechanism for a deployment to deviate from the destination rule (`req-tap-cares-runconfig-credential`), for example letting a configuration choose among destinations an operator has approved. It is not designed here. When someone hits this pain point, that is the trigger to propose building it.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-credential-deviation-1 | Proposed On Demand | Backlog | A deviation mechanism is proposed when a real case needs one, and not before. | |

## Which Configuration A Run Uses
----
RID: `req-tap-cares-runconfig-selection`

Status: `Proposed`

- **Schedules.** Every `Schedule` targets one `RunConfiguration` through `SCHEDULED_TARGET`, by the configuration's uuid (amending `req-tap-cares-scheduler-edges`); a `SCHEDULED_TARGET` straight to a `Collector` or `Emitter` goes away. A schedule names only the configuration, never a revision or a code version, and carries no overrides of its own. The scheduler runs the component the configuration `CONFIGURES` with that configuration. A schedule on a contradictory or removed configuration fails loudly (`req-tap-cares-runconfig-mode-switch`).
- **Manual runs.** `run_collection(collector, *, run_configuration=None, ...)` and `run_emission(emitter, *, run_configuration=None, ...)` take the configuration to run. A component with exactly one configuration needs no choice: it is used. A component with several refuses a call that names none. A configuration that does not `CONFIGURES` the component is refused. A configurable component with no configuration cannot be run until one is created. Every run therefore has a configuration; a not-configurable component's is its seeded one.
- **No launch-time overrides.** Neither entry point, nor any caller, passes settings. Every run points at a stored revision.
- **Current revision only.** A run uses the configuration's revision current when it reads it (`req-tap-cares-runconfig-delivery`). Re-running means running that configuration again now. No run replays an old revision.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-selection-1 | Schedule Targets A Configuration | In Development | A schedule whose `SCHEDULED_TARGET` is a `RunConfiguration` fires a run of the collector or emitter it configures, with it; a `SCHEDULED_TARGET` to a `Collector` or `Emitter` is refused; the `Schedule` has no settings, revision or version field. | |
| req-tap-cares-runconfig-selection-2 | One Configuration, No Choice | In Development | `run_collection` and `run_emission` on a component with exactly one configuration (including a not-configurable one) use it; on a component with two and none named, or with none at all, they are refused before any write; a configuration of another component is refused. | |
| req-tap-cares-runconfig-selection-3 | No Overrides | Proposed | `run_collection`, `run_emission` and the scheduler accept no settings argument; a run's settings are exactly its recorded revision's. | |
| req-tap-cares-runconfig-selection-4 | No Replay | Proposed | No entry point accepts a revision number; a run started after an edit uses the edited revision. | |

## Delivery To Code
----
RID: `req-tap-cares-runconfig-delivery`

Status: `Proposed`

`CollectorConfig` and `EmitterConfig` stay frozen and JSON-safe and both gain the same four fields:

```python
@dataclass(frozen=True, slots=True)
class CollectorConfig:                         # EmitterConfig: emitter_entity_id, emission_job_entity_id
    collector_entity_id: UUID
    collection_job_entity_id: UUID
    run_configuration_entity_id: UUID          # never None: every run has a configuration
    run_configuration_history_id: int          # the exact history row read: the pin
    run_configuration_version: int             # Entity.version at that row, for display
    settings: dict                             # validated (and migrated) settings; {} when not_configurable
    secret_ref: str                            # "" when the configuration names none
```

The task payload carries only the configuration's entity id. The task body (`run_collector`, `run_emitter`) reads the configuration fresh at run start, before any component code, as **one coherent snapshot**:

1. It reads the configuration under its row lock.
2. It applies any migration (`req-tap-cares-runconfig-schema-migration`) with `entity_expected_version`, so a stale migration cannot overwrite a newer edit.
3. It validates the snapshot, checks its envelope (`req-tap-cares-runconfig-credential`) and, for an emitter, evaluates arming (`req-tap-cares-runconfig-emitter-arming`), all against that same snapshot.
4. It records that exact revision on the job, its `history_id` and version (`req-tap-cares-runconfig-traceability`), and builds the config object from it.
5. It releases the lock before any plugin code runs.

So the settings and `secret_ref` a component receives are exactly those of the revision its job records, and an edit that commits during the start lands as the next revision, for the next run. A settings change therefore takes effect on the next run with no restart; a change to the envelope's contents still needs one (`req-tap-cares-secrets-rotation`).

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-delivery-1 | Config Carries The Configuration | In Development | A collector's or emitter's `self.config` holds the configuration id, the revision read, the settings and the secret ref; the object is frozen and round-trips through JSON. | Amends `req-tap-cares-collector-config-6`. |
| req-tap-cares-runconfig-delivery-2 | Read At Run Start | In Development | A configuration edited after a job is enqueued and before it starts is run at the edited revision, and the job records that revision. | |
| req-tap-cares-runconfig-delivery-3 | No Restart For Settings | Proposed | An edit to settings is seen by the next run in the same running process. | |
| req-tap-cares-runconfig-delivery-4 | Not Configurable, Same Shape | In Development | A not-configurable component's run receives its seeded configuration's id and revision, `settings = {}` and the seed's secret ref; no run receives a null configuration id. | |
| req-tap-cares-runconfig-delivery-5 | Edit Racing A Run's Start | Proposed | With an edit committed concurrently with a run's start, the `history_id` the job records retrieves exactly the settings and `secret_ref` the component received. | |
| req-tap-cares-runconfig-delivery-6 | Two Workers Racing A Migration | Proposed | Two runs starting together on a configuration that needs migrating produce exactly one migration revision, and an edit committed meanwhile is not lost. | |
| req-tap-cares-runconfig-delivery-7 | Lock Released Before Plugin Code | Proposed | No plugin hook runs while the configuration's row lock is held. | |

## The Four-Part Run Record
----
RID: `req-tap-cares-runconfig-traceability`

Status: `Proposed`

Every `CollectionJob` and `EmissionJob`, and every batch it writes, records four things:

| Part | On the job | On each batch it writes |
| --- | --- | --- |
| Configuration uuid | `run_configuration_id` (UUID, new) | `metadata.run_configuration.entity_id` |
| Configuration revision | `run_configuration_history_id` (the pin: the simple_history `history_id` read) and `run_configuration_version` (`Entity.version` at that row, for display), both new | `metadata.run_configuration.history_id` and `.version` |
| Component uuid | the job's one inbound `HAS_COLLECTION_JOB` / `HAS_EMISSION_JOB` edge, written by `run_collection` / `run_emission` | the component's entity id in its identity key (`metadata.collector` or `metadata.emitter`) |
| Component code version | an emitter's `emitter_version` and `source_hash` with its build stamp (`req-tap-cares-v0-emitter-20`); a collector's build stamp (plugin slug, release, commit) and authored `COLLECTOR_VERSION` | the same, in the same key |

`run_configuration_id` is written at kickoff with the admitted job (the reservation, `req-tap-cares-runconfig-concurrency`) and never changes; the task body binds `run_configuration_history_id` and `run_configuration_version` at worker start, in the task-start write, beside the code identity. The batch keys are written to every batch the run imports and to its lifecycle batch, by the same rules and with the same refusals that `req-tap-cares-collector-version` rules 6 to 8 give the `collector` key; `run_configuration`, `emitter` and `job` are reserved keys like it. All three are in `tap_cares.run_record.RESERVED_BATCH_KEYS`, beside `collector` and `action`: a component's document that sets one is refused by the stamping path, and a caller context's batch metadata that sets one is refused by the grid (`req-grid-service-batch-caller-metadata-3`). `emitter` and `job` are reserved ahead of the code that writes them. Runs opened with `open_run` reach all four through their owner job (`req-tap-cares-run-node`). **The collector code-version half is Issue# 1307 - tap's ruled shape** (`req-tap-cares-collector-version`), built in the same collector pass as the cut-over; this spec states the record shape and does not re-specify it.

A node reaches the configuration it was written under the way it reaches the code version: from its spine pointers `last_changed_batch_id` or `last_observed_batch_id` (`req-grid-entity-batch-pointers`) to the batch, then to the run (`req-tap-cares-collector-version` rule 9), then to the configuration's history row by the recorded `history_id`. A run-minted node reaches *the named run's configuration, when resolvable* through its `tap_run_id` (`req-tap-cares-run-id`) and that run's owner job. That is the run the stamp names, not necessarily the configuration the write used: outside a run the stamp is asserted provenance (`req-tap-cares-run-id-17`, owner ruling Q254a), and a standalone import can name a real run whose configuration it never used. The batch pointers above remain the record of the actual write, and an attribution that cannot be resolved is left unresolved, not guessed.

Each batch is also to name the job that submitted it: `metadata.job.entity_id`, the entity id of the `CollectionJob` or `EmissionJob`, written in the same stamp, so that it commits with the batch. This is specified and not yet built (`-traceability-7` is `Approved for Development`): no code writes the key today. The key is reserved ahead of its writer, so nothing else can put it there in the meantime. The job's `imported` claim to a batch (`req-grid-edge-produced-batch-claims`) is written by the run's process after the import returns, so it is missing exactly when that process, or a worker importing for it, dies between the commit and the report. The key on the batch is the record that survives that: it says which submission committed a batch, for debugging and for `req-tap-cares-collector-parallel` rule 3, which reads it to tell this run's commit from another writer's (ruled by George, make-it-fast Q148d, 2026-12-04). It names the job and adds nothing to the four parts above, which are still read from the job.

What is not added: no node gets a configuration field, no plugin table gets a column, and the run carries no hash of the configuration's content. The `history_id` is the pin. The three job columns, and the idempotency key column (`req-tap-cares-runconfig-concurrency`), land in core's tables in the same version record as the collector-version fields, so the core release that ships run configurations migrates the fleet once.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-traceability-1 | Job Records Four Parts | In Development | After every run, of a collector or an emitter, its job yields the configuration's entity id, the `history_id` and version the task body read, the component's entity id and its code version. | |
| req-tap-cares-runconfig-traceability-2 | Every Batch Carries Them | In Development | Every batch a run imports, and its lifecycle batch, has `metadata.run_configuration` with the entity id, `history_id` and version, and the component's identity key with its entity id and code version; a caller or a component's document that sets either key itself is refused. | Mirrors `req-tap-cares-collector-version-6`, `-7`. |
| req-tap-cares-runconfig-traceability-3 | Reached From A Row | Proposed | From a row a run's import last changed, a query reaches the configuration's history row at the revision that run used. | |
| req-tap-cares-runconfig-traceability-4 | Nothing On Nodes Or Plugin Tables | Proposed | No core or plugin node type gains a configuration field or column; plugin migrations are unchanged by this requirement. | Hard constraint for the release that ships run configurations. |
| req-tap-cares-runconfig-traceability-5 | No Content Hash | Proposed | Neither the job nor the batch records a hash of the settings. | Owner ruling 2026-11-21, Issue# 907 - tap. |
| req-tap-cares-runconfig-traceability-6 | Reservation Records Its Configuration | In Development | With workers held off from dequeuing, an admitted kickoff's job already carries `run_configuration_id` and no history pin; a second kickoff of the same configuration (with `OVERLAP_WITHIN_CONFIGURATION = False`) sees that reservation and is refused naming it. | |
| req-tap-cares-runconfig-traceability-7 | Every Batch Names Its Job | Approved for Development | Every batch a run imports, and its lifecycle batch, has `metadata.job.entity_id` naming the `CollectionJob` or `EmissionJob` that submitted it, written in the batch's own transaction; a caller or a component's document that sets `metadata.job` itself is refused. | make-it-fast Q148d, 2026-12-04. Read by `req-tap-cares-collector-parallel` rule 3. The key is reserved ahead of its writer (2026-12-05): `job` is in `tap_cares.run_record.RESERVED_BATCH_KEYS`, so a component's document that sets `metadata.job` is refused by the stamping path and a caller context's `batch_metadata` that sets it is refused by the grid (`req-grid-service-batch-caller-metadata-3`), on a mint and on a join. Writing the key is not built yet. |

## The Configuration Is The Observation Series
----
RID: `req-tap-cares-runconfig-series`

Status: `Proposed`

A run compares itself only with runs of the **same configuration**. Two configurations of one collector are two observation series: they may watch different accounts, regions or scopes, and neither run's absence of something says anything about what the other saw.

- **The previous run** of a collection is the most recently finished successful (`status = complete` and `conclusion = complete`: a run that concluded `partial` or `failed` is no one's previous run, tap#1447 step 3) `CollectionJob` whose recorded configuration (`req-tap-cares-runconfig-traceability`) is this run's configuration and whose recorded revision carries this run's `secret_ref`, other than this run. Today `_previous_run` (`tap_cares/tasks.py`) walks `Collector --HAS_COLLECTION_JOB-->` and takes the collector's latest successful job; it becomes this lookup. Candidate derivation (`tap_grid/candidates.py`) compares scope, and derives `scope_withdrawn`, only against that run (`req-grid-reconcile-previous-run`).
- **Revisions of one configuration are one series.** An edit that narrows a configuration's scope is compared with the run before it and still produces `scope_withdrawn` candidates.
- **A new `secret_ref` starts a new series.** The series boundary is found from the record: a previous run counts only if the revision it recorded names the same `secret_ref` as this run's. Pointing a configuration at another account therefore has no previous run, and never proposes withdrawing what the old account saw.
- **No withdrawal across configurations.** A withdrawal candidate is skipped when the entity's `last_observed_batch_id` is a batch of another configuration's successful job, so configuration A narrowing its scope never retires what configuration B last observed, directly or through a cascade: a retirement whose contained closure holds such an entity is refused as `contradicted` (`req-grid-reconcile-previous-run`); the same successful-jobs rule as the watermark (`req-tap-cares-progressive-watermark-8`) (owner ruling 2026-11-27). The full answer, reconcile perspectives, stays deferred (`req-grid-reconcile-candidates` Future, `tap_grid/specs/spec-grid-reconcile.md`).
- **All state carried from one run to the next is keyed the same way**, by configuration and within it by `secret_ref`, wherever core or a component keeps it.
- **Full refresh.** A per-configuration full-refresh action, gated by `cares.run_collectors`, starts one run of that configuration that ignores its watermarks, recorded on its job as a full refresh (`req-tap-cares-progressive-watermark-9`).
- **Emitters.** Core keeps no previous-run comparison or carried state for an emitter: each run is new, retries live inside a run, and delivery identity is the emitter's own (`req-tap-cares-v0-emitter`). An emitter that keeps state of its own between runs keys it by configuration in the same way.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-series-1 | Previous Run Of The Same Configuration | In Development | With two configurations of one collector, each run's previous run is the latest successful run of its own configuration, never the other's, whichever finished last. | |
| req-tap-cares-runconfig-series-2 | Edits Stay In The Series | Proposed | A run after a revision that narrowed the scope compares with the run before the edit and records `scope_withdrawn` candidates for what fell out of scope. | |
| req-tap-cares-runconfig-series-3 | New Credential, New Series | In Development | A run after a revision that changed `secret_ref` has no previous run (`previous: null`) and records no `scope_withdrawn` candidate. | |
| req-tap-cares-runconfig-series-4 | Emitters Carry None | Proposed | No emission reads an earlier emission's record to decide what it does. | |
| req-tap-cares-runconfig-series-5 | No Withdrawal Across Configurations | In Development | When configuration A narrows its scope, an entity whose `last_observed_batch_id` is a batch of configuration B's successful job is not a `scope_withdrawn` candidate of A's run; one A last observed is. | Owner ruling 2026-11-27; perspectives deferred. |
| req-tap-cares-runconfig-series-6 | No Cascade Across Configurations | In Development | When configuration A's narrowed scope would retire a parent whose contained closure holds a child that configuration B's successful job last observed, the retirement is refused as `contradicted`, and both stay. | `req-grid-reconcile-previous-run-4`. |

## Declared Overlap, Refused At The Limit
----
RID: `req-tap-cares-runconfig-concurrency`

Status: `Proposed`

**Declared, no default.** Every collector and emitter class declares two required booleans in code:

```python
OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool]   # may two runs of one configuration be live at once
OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool]  # may runs of two of its configurations be live at once
```

Registration refuses a class that lacks either. They replace the Backlog `max_concurrent_runs` field on `Collector` (`req-tap-cares-collector-concurrency`) and, for runs of collectors and emitters, the run convention's "overlap allowed by default" (`req-tap-cares-run-overlap`).

**A tighten-only cap.** `RunConfiguration.max_concurrent_runs` is optional. Unset means no extra cap, and there is no default number. When set it is an integer of 1 or more and can only tighten. It is allowed only where the component declares `OVERLAP_WITHIN_CONFIGURATION = True`; a cap on a configuration whose code forbids overlap is refused at save, because it would be redundant or contradictory.

**Two-phase admission.** At kickoff, `run_collection` / `run_emission` lock the configuration row (and the component row, taken second, for the across rule), count occupancy, and either create the admitted job, which is the reservation, and enqueue it, or record the refusal and enqueue nothing; the worker then takes the revision snapshot (`req-tap-cares-runconfig-delivery`) on that same job. A queued job keeps its reservation if the cap is lowered while it waits (Backlog, Issue# 1394 - tap).

**The task is enqueued in the transaction that creates the job**, not in a `transaction.on_commit` callback: Steady Queue stores its task rows in the same Postgres database (`req-tap-cares-task-backend-transactional-integrity`), so the job and its task commit together or not at all, and no reservation is left without a task (owner ruling 2026-11-27). As built, `run_collection` enqueues in `on_commit` (`tap_cares/services/__init__.py`); this replaces that.

**The mop-up closes stranded reservations.** Besides started jobs (`req-tap-cares-collector-job-reaper`), the run mop-up (`req-tap-cares-run-collection-job-3`) closes `abandoned`, with a `failure` naming the reason, a job its task has not started (`running`, `task_started_at` empty) whose task row is missing, or whose task was claimed by a process whose heartbeat is older than steady_queue's `process_alive_threshold` before the task started it. It uses that existing threshold and no new one, and never touches a job whose task is queued and unclaimed or claimed by a live process (owner ruling 2026-11-27). As built, the mop-up reads `task_started_at` to tell the two apart (`tap_cares/run_lifecycle.py`, with the derive steps in `tap_cares/services/reaper.py`).

**One occupancy predicate**, shared by admission and the scheduler's overlap count: a job occupies capacity while it is non-terminal, and also while it is a deadline-abandoned `EmissionJob` (its own run, `req-tap-cares-v0-emitter`) whose task is still claimed by a process within steady_queue's `process_alive_threshold`; it releases when that process stops or the task finishes. No new timeout is introduced (`req-tap-cares-run-mopup-5`).

**Refused at the limit, never queued.** A run at a limit (within the configuration, across configurations, or the configuration's cap) is refused and the refusal recorded, naming the blocking run, the same way for manual and scheduled runs: its job is written and closed at once as failed with `overlap_refused` and the blocking job's id, recording `run_configuration_id` with a null `run_configuration_history_id` because it never bound a revision (owner ruling 2026-11-27), no task is enqueued and no component code runs. A scheduled fire at the limit is also recorded `skipped` with a summary naming the blocking run; it is never queued and never caught up later. Nothing is replaced or cancelled, because that would break the configuration's series (`req-tap-cares-runconfig-series`). A schedule's own `max_active_runs` (`req-tap-cares-scheduler-concurrency`) applies as well.

**Manual runs.** A manual Run request carries a client-generated idempotency key, stored in an `idempotency_key` column on the job (`CollectionJob`, `EmissionJob`) that is unique per configuration (owner ruling 2026-11-27); a second request with the same key returns the run the first one opened. The landing page disables Run while the limit is reached and names the blocking run (`req-tap-cares-runconfig-web`).

**Self-tests take no slot and are never refused (owner ruling 2026-12-03, aws-box Q77a).** A `self_test_only` run, of a collector or an emitter, is a readiness probe and not a run of the configuration's work (the same ruling that keeps it out of the run streak, cares-config Q28a). It skips admission, so it is never refused at a limit, and it does not occupy capacity, so it never blocks a full run. Readiness has to be knowable while work is in flight: the staged queue start holds full runs until stage 3, and stage 3 waits on the boot preflight's self-tests (`req-tap-aws-runtime-8`, Issue# 1591 - tap).

Further tighten-only knobs (a cap across configurations, rate limits) are Backlog (`req-tap-cares-runconfig-backlog`).

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-concurrency-1 | Both Declared | Proposed | A collector or emitter class lacking `OVERLAP_WITHIN_CONFIGURATION` or `OVERLAP_ACROSS_CONFIGURATIONS` is refused at registration; nothing defaults either. | |
| req-tap-cares-runconfig-concurrency-2 | Within One Configuration | In Development | With `OVERLAP_WITHIN_CONFIGURATION = False`, a second run of a configuration with a live run is refused naming the live run; a run of another configuration of the same component is not refused by this rule. | |
| req-tap-cares-runconfig-concurrency-3 | Across Configurations | In Development | With `OVERLAP_ACROSS_CONFIGURATIONS = False`, a run of one configuration while another configuration of the same component has a live run is refused naming that run. | |
| req-tap-cares-runconfig-concurrency-4 | Tighten-Only Cap | In Development | With `OVERLAP_WITHIN_CONFIGURATION = True` and `max_concurrent_runs = 2`, a third live run is refused; `max_concurrent_runs` of 0, of a non-integer, or on a configuration whose component declares `OVERLAP_WITHIN_CONFIGURATION = False` is refused at save; unset adds no cap. | |
| req-tap-cares-runconfig-concurrency-5 | Atomic Admission | Proposed | Of two concurrent starts that together exceed a limit, exactly one opens and the other is recorded refused naming it. | |
| req-tap-cares-runconfig-concurrency-6 | One Occupancy Predicate | In Development | A job the reaper has ended does not block admission; admission and the scheduler's overlap count use the same predicate; no admission rule reads a new clock or timeout. | |
| req-tap-cares-runconfig-concurrency-7 | Refused, Recorded, Never Queued | In Development | A manual run and a scheduled fire at the limit each leave a closed job naming the blocking run, with no task enqueued; the scheduled fire is `skipped` naming it; no later slot runs it, and no live run is cancelled. | |
| req-tap-cares-runconfig-concurrency-8 | One Run Per Idempotency Key | In Development | Two manual Run requests carrying the same idempotency key open one run, and the key is on that job's `idempotency_key` column, unique per configuration; the landing page shows Run disabled with the blocking run named while the limit is reached. | |
| req-tap-cares-runconfig-concurrency-9 | Deadline-Abandoned Emission Still Occupies | Proposed | A second manual start of an emitter configuration, after its emission is deadline-abandoned while that emission's task is still claimed by a live process, is refused naming it; once the process stops or the task finishes, a start is admitted. | |
| req-tap-cares-runconfig-concurrency-10 | Refusal Enqueues Nothing | In Development | A refused start leaves one closed job marked `overlap_refused` naming the blocking job, carrying `run_configuration_id` and a null `run_configuration_history_id`, and no enqueued task; an admitted start's job is the one the worker snapshots. | Two-phase admission. |
| req-tap-cares-runconfig-concurrency-11 | Job And Task Commit Together | In Development | An admitted start whose transaction rolls back after the job is created leaves neither the job nor its task; one that commits leaves both; no `on_commit` callback enqueues it. | Owner ruling 2026-11-27. |
| req-tap-cares-runconfig-concurrency-12 | Stranded Reservation Frees The Slot | In Development | A job its task has not started (`running`, `task_started_at` empty) with no task row (a crash between admission and enqueue), or whose task's claiming process died before the task started it, is closed `abandoned` by the run mop-up with a named reason, and the next start of that configuration is admitted; such a job whose task is queued and unclaimed, or claimed by a live process, is left alone. | Owner ruling 2026-11-27. States per tap#1447 step 2. |
| req-tap-cares-runconfig-concurrency-13 | Self-Tests Take No Slot | In Development | With a full run of a configuration live and its component forbidding overlap, a `self_test_only` run of that configuration opens and is queued; a live `self_test_only` run does not block a full run, and neither the admission count nor the scheduler's overlap count includes it; the same for an emitter. | Owner ruling 2026-12-03 (aws-box Q77a), Issue# 1591 - tap. |

## Capabilities
----
RID: `req-tap-cares-runconfig-capabilities`

Status: `Proposed`

| Capability | Gates |
| --- | --- |
| `cares.configure` (new) | Creating, editing and deleting a `configurable` `RunConfiguration` of a collector or an emitter, and writing its `CONFIGURES` edge at creation (the edge is fixed after that, `req-tap-cares-runconfig-edge-3`); refused on a `not_configurable` one |
| `cares.run_collectors` (widened) | Running a collector with a chosen configuration, manually or as a self-test-only run |
| `cares.run_emitters` | Running an emitter with a chosen configuration (`req-tap-cares-v0-emitter-12`) |
| `cares.manage_schedules` (existing) | Writing a `SCHEDULED_TARGET` edge to a collector's configuration (create or retarget), and changing `cron_expression` or `max_active_runs` on such a schedule |
| `cares.toggle_schedules` (existing) | Enabling or disabling a schedule that targets a collector's configuration (pause and resume), separable from `cares.manage_schedules` so an incident responder can pause automation without creating it |
| `cares.schedule_emitters` | The same writes, enabling included, for an emitter's configuration (`req-tap-cares-v0-emitter-22`) |

All are grid-wide in v0. Because a configuration names its secret, `cares.configure` is in v0 equivalent to authority to use every loaded envelope of a kind any component declares: an actor holding it can bind a component to another account's credential, and with the matching run capability, run against it. Grant it only to actors trusted with every credential on the grid until the scoped grant lands. Grants scoped to one component or one configuration, and a per-credential "use" grant over which envelopes a configuration may name, belong to Issue# 1204 - tap (`req-tap-cares-runconfig-backlog`). The scheduling gates differ by kind on purpose: an emitter's schedule decides when data leaves the box. Collector schedules add no capability: the existing `cares.manage_schedules` and `cares.toggle_schedules` (`tap_auth/tap_auth.capabilities.json`; enforced at `tap_cares/services/scheduler.py`) gate a schedule targeting a collector's configuration. Today `cares.manage_schedules` gates `create_schedule` and `cares.toggle_schedules` gates `set_schedule_enabled`; this spec extends `cares.manage_schedules` to retargets and to edits of `cron_expression` or `max_active_runs`, mirroring the emitter gate (owner ruling 2026-11-25: no new gate beside two that already do the job).

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-capabilities-1 | Configure Is Gated | In Development | An actor without `cares.configure` is refused every write to a `configurable` `RunConfiguration` or its `CONFIGURES` edge; with it, the write proceeds to validation; with or without it, a write to a `not_configurable` one is refused. | |
| req-tap-cares-runconfig-capabilities-2 | Run A Chosen Configuration | In Development | An actor with `cares.run_collectors` can run any configuration of any collector, and one with `cares.run_emitters` any configuration of any emitter; one without the capability cannot run any of that kind. | |
| req-tap-cares-runconfig-capabilities-3 | Scheduling A Collector Configuration | In Development | A `SCHEDULED_TARGET` write to a collector's configuration, or a change to `cron_expression` or `max_active_runs` on such a schedule, is refused for an actor without `cares.manage_schedules`; enabling or disabling it is refused for an actor without `cares.toggle_schedules`. No new capability gates collector schedules. | |
| req-tap-cares-runconfig-capabilities-4 | Edits Are Ordinary Writes | Proposed | A configuration edit is recorded in history with its actor and batch like any other write; no separate audit batch is opened. | Emitter arming keeps its own audit batch. |
| req-tap-cares-runconfig-capabilities-5 | Configure Carries Credential Choice | Proposed | The capability's description in `tap_auth.capabilities.json` states that `cares.configure` lets its holder bind a component to any loaded envelope of a declared kind; an actor with `cares.configure` can set a configuration's `secret_ref` to any such envelope and no narrower grant exists in v0. | Scoped per-credential grant: Issue# 1204 - tap. |

## Readiness Takes The Configuration
----
RID: `req-tap-cares-runconfig-self-test`

Status: `Proposed`

Before any component code runs, the task body of either kind checks the configuration itself: it resolves, it `CONFIGURES` this component, its `configurability` agrees with the component's declaration, it is valid or migrates (`req-tap-cares-runconfig-schema-migration`), and its envelope resolves to a declared kind (`req-tap-cares-runconfig-credential`). Any failure ends the run `misconfigured` with a `RUN_CONFIGURATION_INVALID` reason and no batch: a collection job fails phase 1 by the standard failure mode (`req-tap-cares-collector-failure-mode`), and an emission closes `failed` with `failure_kind = misconfigured` before `emit` is called and with no attempt record.

A collector's self-test hook becomes `self_test(cls, config)`, receiving the same `CollectorConfig` the run will get; the no-argument form is dropped, since there is always a configuration. This retires the "single ambient configuration" of `req-tap-cares-collector-self-test-15`. An emitter's self-test hook (`req-tap-cares-v0-emitter-27`, added 2026-11-28) takes the configuration the same way: `self_test(cls, config)` receives the run's `EmitterConfig`.

Whether a run may start beside others is `req-tap-cares-runconfig-concurrency`.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-self-test-1 | Hook Takes The Config | In Development | Every collector's `self_test(config)` is called with the run's `CollectorConfig`, configurable or not; no no-argument form remains on `CollectorBase`. | |
| req-tap-cares-runconfig-self-test-2 | Core Checks The Configuration First | In Development | An invalid, unmigratable, contradictory or wrongly-targeted configuration, or one whose envelope does not resolve to a declared kind, ends a collection `misconfigured` with `RUN_CONFIGURATION_INVALID` without calling the hook; the job ends `FAILED` with no batch written. | |
| req-tap-cares-runconfig-self-test-3 | Emitter Twin | Proposed | An emission whose configuration fails the same checks closes `failed` with `failure_kind = misconfigured` and no attempt record. | |

## Emitter Arming Binds The Configuration
----
RID: `req-tap-cares-runconfig-emitter-arming`

Status: `Proposed`

This is where emitters and collectors really differ: an emitter's effect lands on someone else's system, so its configuration is armed by an operator before it sends (`req-tap-cares-v0-emitter`). Arming moves from the `Emitter` to the `RunConfiguration` (amending `req-tap-cares-v0-emitter-12`). `manage.py arm_emitter <run configuration entity id> --on|--off --as <username>` is the one writer of the configuration's arming fields, gated by `cares.arm_emitters` and written on a batch of its own whose metadata is the audit record, as today. Arming `--on` binds:

- the code identity: `EMITTER_VERSION` and `source_hash` (`armed_emitter_version`, `armed_source_hash`);
- the configuration revision (`armed_history_id`, with `armed_version` beside it for display): the `history_id` of the configuration's latest history row as it stands before the arm write, since a row cannot hold its own `history_id` (owner ruling 2026-11-27). The arm write's own history row does not make the configuration stale; a later history row that differs outside the arming fields does;
- the secret ref (`armed_secret_ref`).

At each run, any difference between the present and what was armed (version, source hash, a later revision that differs outside the arming fields, secret ref) makes the run a dry run with `dry_run_reason = arm_stale` until re-armed. Narrowing counts as a change; any change re-arms, an edit to `max_concurrent_runs`, `name` or `description` included. An unarmed configuration's runs are dry runs with `dry_run_reason = unarmed`. Each configuration of one emitter is armed separately.

A not-configurable emitter's seeded configuration is armed the same way, by an operator. **Seeding never arms:** a seed that carries arming fields is refused, and a seed that changes a not-configurable configuration (a new `secret_ref`, say) makes a new revision and so leaves it `arm_stale`. A plugin may seed an emitter's `not_configurable` configuration; a configurable emitter's configurations are an operator's to create (editor, API or boot profile), never a plugin bundle's.

v0 has no `SIDE_EFFECTS` (`req-tap-cares-v0-emitter-1`, Retired). When Issue# 1371 - tap builds them, they are per configuration and arming binds them too; nothing here forecloses that.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-emitter-arming-1 | Arming Is Per Configuration | In Development | Arming one configuration of an emitter leaves its other configurations unarmed; each sends only when itself armed and not stale. | |
| req-tap-cares-runconfig-emitter-arming-2 | Any Change Re-Arms | In Development | After arming, an edit to the settings, a change of `secret_ref`, an edit to `max_concurrent_runs`, `name` or `description`, a migration revision, a changed seed, a changed `EMITTER_VERSION` or a changed `source_hash` each make the next run a dry run with `dry_run_reason = arm_stale`. | Precision over churn; any change re-arms (owner ruling 2026-11-27). |
| req-tap-cares-runconfig-emitter-arming-4 | Arm Binds The Prior Row | In Development | After `arm_emitter --on`, `armed_history_id` is the `history_id` of the configuration's latest history row before the arm write; the next run, with no further write, is not `arm_stale`; a later write that changes any field outside the arming fields makes it `arm_stale`. | Owner ruling 2026-11-27. |
| req-tap-cares-runconfig-emitter-arming-3 | One Writer | In Development | Only `arm_emitter`, under `cares.arm_emitters`, writes the arming fields, on its own audit batch; the configuration service and every seed import refuse them. | Seeding never arms. |

## Web Surfaces
----
RID: `req-tap-cares-runconfig-web`

Status: `In Development`

- **List.** A run configurations list: every configuration of every collector and emitter, with its component, name, description, configurability, schema version and whether it is valid, and its last success time, last status and current failure streak; an `overlap_refused` job counts in neither the failures nor the streak (owner ruling 2026-11-27).
- **Page.** A configuration page: its settings, its secret ref (the reference only, never envelope contents), its revision history, a flag when it is invalid, contradictory or awaits migration, and a table of the runs that used it with the revision each used. A `not_configurable` configuration is labelled "Not configurable", with a line saying the component runs without settings, and offers no edit.
- **Edit.** Create and edit through the generic editor (`spec-web-editor.md`): one generic `EditorDescriptor` builds a typed Django form from the component's `CONFIG_SCHEMA`, so the editor's typed-first rule holds and raw JSON stays the fallback (`req-web-editor-typed-4`). Save goes through the configuration service and shows its refusals per field. A configuration whose `seeded_by` is set shows a warning on its page and its edit form: it names the source and says the next boot will overwrite any edit, so to keep your own settings, create a new configuration. The edit is still allowed (owner ruling 2026-11-27).
- **Run.** Each Run request carries a client-generated idempotency key, so a double-click opens one run; while a configuration is at its limit, Run is disabled and names the blocking run (`req-tap-cares-runconfig-concurrency`). A Full refresh action sits beside Run for a configuration whose component uses watermarks. On the CARES landing page a Run button per configuration replaces the per-collector Run button (amending `req-tap-cares-administrivia-manual-run`); the Self-test button sits beside a collector configuration's. The collector's detail page offers Run per configuration in the same way. A not-configurable component's row is its one configuration, labelled "Not configurable". Emitter Run controls are Backlog with the emitter table (`req-tap-cares-v0-emitter-14`); when they land they are per configuration too. Full refresh is deferred to `req-tap-cares-progressive-watermark-9`: no component can declare watermarks yet, so the action has no case; it lands with watermark-9.
- **Job tables.** Each component's job tables, collection and emission, gain a configuration column linking to the configuration page at the revision the run used.

The pages are hosted by the Administrivia plugin (`req-tap-cares-administrivia-ownership`).

**CARES owns what the pages show.** The pages call `tap_cares` service functions, each gated on `grid.read`, and reimplement none of the rules (owner ruling 2026-11-29, cares-config Q26c: the panels call them directly, with no Search runner). The functions are `run_status`, `runs_of_configuration`, `configuration_revisions`, `configuration_state(s)`, `admission_blocker`, `schedule_target`, `schedule_active_runs` (the scheduler's own overlap count, Issue# 1437 - tap) and `configurations_by_id` in `tap_cares.services`; the rules they share are in `tap_cares/run_configuration_status.py`. None of them writes, and none caps or pages what it reads.

**Status on the list (-5).**

- Only full runs count. A `self_test_only` job is a readiness probe, not a run of the configuration's work, so it is never the last run and never touches the streak (owner ruling 2026-11-29, cares-config Q28a).
- A start refused at a limit (`overlap_refused`), or because the instance's import workers had no room (`import_workers_refused`, `req-tap-cares-collector-parallel` rule 20), never ran (owner ruling 2026-11-27). It is not the last run, does not add to the streak and does not reset it.
- A success is a collection or emission job that concluded `complete`. A failure is a `failed` or `abandoned` job of either kind, or one that concluded `partial` or `failed`; an abandoned run counts as a failure (owner ruling 2026-11-29, cares-config Q28b; one set of states since tap#1447 step 2; a `partial` conclusion is not a success, owner ruling 2026-12-01, Q112d).
- Runs are ordered by `enqueued_at`, then entity id, whenever each finished (owner ruling 2026-11-29, cares-config Q28c). The last success is the latest-enqueued successful run, and its time is that run's `finished_at`. The streak is the number of failures enqueued after it. The last run is the latest-enqueued admitted full run, with its stored status, in flight or not.
- A run still in flight neither adds to the streak nor resets it (owner ruling 2026-11-29, cares-config Q28d).

**Validity on the list and the page.** A configuration is judged on its settings migrated in memory, and nothing is written (-schema-migration-7). It is flagged `contradictory` when its `configurability` disagrees with the declaration, `awaits_migration` when it is stored at an older schema version, and `newer_than_code` when it is stored at a newer one. It is `invalid` when it cannot be migrated or its settings fail the schema, and it cannot be judged at all when its component cannot be read in this process. The envelope is not judged here: it is checked at run start, where secrets are loaded (`req-tap-cares-runconfig-credential-2`).

**At the limit (-3).** `admission_blocker` makes the same judgement as admission (`judge_admission`), read without admission's locks. It is advisory: a page uses it to disable Run and name the blocking run, and the kickoff judges again under the locks and records any refusal. A Run request passes its client key to `run_collection(..., run_configuration=..., idempotency_key=...)`, and a repeated key returns the run the first request opened (-concurrency-8).

**The form-drawable rule (-2).** Registration already holds every schema to the form-safe subset (`req-tap-cares-runconfig-schema`). Within that subset, one form, `tap_cares.config_form`, draws:

- an object that lists its `properties` and sets `additionalProperties: false`, its fields in `order`, else declaration order; a nested object must be required;
- the subset's `const`-discriminated `oneOf`, as a choice of option, each option with its own fields;
- string, integer, number and boolean leaves, an `enum` of scalars, and a `const` (fixed, so not drawn);
- an array of strings, integers or numbers, one item per line;
- an array of flat objects (-7), as an editable list of rows;
- a map (an object with no `properties` whose `additionalProperties` is a string, integer or number schema), one `key = value` per line.

These shapes are taken from the schemas that exist today: a vendor collector's settings, which use every shape above but the rows, an action's list of small records, which uses the rows, an emitter's flat settings, and the in-tree fakes and fixtures. Anything else falls back to raw JSON for the whole form, and the form states the reason; the fallback is never silent. Examples are a `$ref`, a type list, an array of objects that are not flat and closed, an optional nested object, and an object open to unlisted keys. A stored configuration holding a field the typed form would not show also falls back, because saving the typed form would drop that field. No choice is defaulted: a required boolean or `enum` starts unchosen and must be chosen, and a blank optional leaf is left out. Each schema failure, and on save each refusal from the configuration service, is shown on its own field: `settings.a.b` on that leaf, else the nearest field above it, else the form. The arming fields, the schema stamp and `seeded_by` are never fields. A save that changes nothing writes nothing, so it cannot make an armed emitter `arm_stale`. An edit replaces the settings whole, so a key it drops is dropped, for example on choosing another `oneOf` option.

**An array of flat objects (-7).** An array whose `items` is an object that lists its `properties`, sets `additionalProperties: false`, and gives every property as a string, integer, number or boolean leaf or an `enum` of scalars is drawn as a list of rows: one row per item, one input per property in `order`, else declaration order, a Remove control on each row and an Add control under them. An item property that is anything else (a nested object or array, a `oneOf`, a `const`, a `$ref`, a type list), an item property whose name holds `__` (the separator the row inputs are named with), and an item object that is open to unlisted keys or lists no properties make the whole form fall back, with the reason naming the path. A string property marked `multiline` is a text area, its line breaks saved as LF; any other string is a one-line input. An integer written in a `number` cell is read exactly, never through a float. Within a row the leaf rules of the form-drawable rule hold: an unchosen boolean or `enum` and a blank number are left out of the item, a blank string is left out unless the property is required, and the schema judges what is missing. A row left wholly blank is still a row; it is not dropped. The rows are posted in the order shown. A list emptied on purpose is posted as empty, so a required array with no rows is sent as `[]` and an optional one stored as `[]` saves as `[]`; an optional array never set and left without rows is left out. Each failure inside the array, from the form, the schema or the configuration service, is shown on the array's field and names the row (counted from 1) and the property's title, else its key. A stored value that is not an array of objects, or a stored item holding a key the rows do not draw or a cell that would not read back the same, makes the form fall back, because saving the rows would drop or change it. A cell reads back the same when the text its input would post (a one-line input drops line breaks; a text area posts CRLF) reads back, by the rules above, to a value equal to it in JSON, type included: a nested value, a null, `5` in a string property, `2.0` in an integer one, a value that is not one of the choices, or `""` in an optional string property does not. Adding and removing rows is `tap_web/static/tap_web/js/form-rows.js`, loaded on every page; without it, the rows drawn still edit and save.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-web-1 | List And Page | In Development | The list shows every configuration; its page shows settings, secret ref, revision history, validity and the runs that used it with their revisions; a `not_configurable` one reads "Not configurable", says the component runs without settings, and has no edit action. | |
| req-tap-cares-runconfig-web-2 | Generic Typed Form | In Development | One `EditorDescriptor` renders a typed form for any form-drawable `CONFIG_SCHEMA`, including a `const`-discriminated `oneOf`, and a raw JSON form that states why for any other schema; it saves through the configuration service and shows each refusal on its field. | The form-drawable rule is above; `tap_cares.config_form`. |
| req-tap-cares-runconfig-web-3 | Run Per Configuration | In Development | The CARES landing page offers Run and Self-test per collector configuration and no per-collector Run; each calls `run_collection` with that configuration. | |
| req-tap-cares-runconfig-web-4 | Configuration Column | In Development | Collection and emission job tables show the configuration and revision each run used. | Collection half built in Administrivia (collector run history, run detail, schedule fire history); the emission half waits on the emitter job table (`req-tap-cares-v0-emitter-14`, Backlog). |
| req-tap-cares-runconfig-web-5 | Status On The List | In Development | For each configuration the list shows the time of its last successful run, the status of its last run with that run's conclusion and reason (so a partial run is told from a complete one), and its current failure streak; after the jobs failed, `overlap_refused`, failed the streak is 2: a refusal neither adds to the failures nor resets the streak. | Owner ruling 2026-11-27. |
| req-tap-cares-runconfig-web-6 | Seeded Warning | In Development | The page and edit form of a configuration with `seeded_by` set show a warning that names the source and says the next boot overwrites edits; saving the edit is still allowed. After the next boot, the configuration's history shows the reapplied revision under the seed's actor. | Owner ruling 2026-11-27. The warning and the allowed save are built in Administrivia. The reapplied revision after the next boot is boot behaviour (`req-tap-cares-runconfig-boot`) and is not verified by a test here. |
| req-tap-cares-runconfig-web-7 | Rows For An Array Of Flat Objects | In Development | A schema with an array of flat objects draws a typed form, not raw JSON: the array is one list of rows with one input per item property; added rows save in order, a removed row is gone, a required array with no rows saves as `[]`, and a bad cell or a schema failure inside the array shows on the array's field naming the row and the property. An item with a nested object or array, a `oneOf`, a `const`, or no `additionalProperties: false` falls back to raw JSON naming the path. Every shape drawn before renders and saves as it did. | Issue# 2080 - tap. |

## Boot Profile Configurations
----
RID: `req-tap-cares-runconfig-boot`

Status: `In Development`

A boot profile may carry a top-level `configurations` section: a list of entries, each with its own author-minted UUIDv7 `entity_id` (`req-tap-cares-runconfig-model-4`), its component by registry key as exactly one of `collector`, `emitter`, `action` or `receiver` (the receiver added by `req-tap-cares-receiver-amendments`), and `name`, `description`, `settings`, `enabled` and an optional `secret` (`"scope:key"`). An entry is for a configurable collector, emitter, action or receiver; one for a not-configurable component is refused. Preflight validates every enabled entry offline (no network, in the container) against the component's `CONFIG_SCHEMA` before any grid mutation, and an entry's `secret` must resolve to the profile's `required_secrets` like a step's ref (`req-boot-required-secrets-3`). Apply creates or updates each configuration by its `entity_id` through the configuration service, under the bootloader, which holds `cares.configure` for this; an unchanged entry writes nothing. Entries are applied in the early step with the plugins' run-configuration bundles, after them and before the live collector preflight (`req-tap-cares-runconfig-seed-guard-6`, owner ruling 2026-11-28 cares-config Q16b), so an entry wins over a plugin-seeded configuration with the same `entity_id`. No entry arms an emitter, and no entry activates a receiver: the entry schema admits no arming or activation field (`req-tap-cares-receiver-activation-1`). A `fire-collector` step names its `configuration` by `entity_id` when its collector has more than one.

A plugin may GRIFT-seed configurations in its seed bundles: default configurations of its configurable collectors, and the one `not_configurable` configuration of each of its not-configurable collectors and emitters (`req-tap-cares-runconfig-not-configurable`). It may not seed a configurable emitter's configuration (`req-tap-cares-runconfig-emitter-arming`). The checks on seeds are `req-tap-cares-runconfig-seed-guard`.

Every boot reapplies plugin seeds and profile entries by `entity_id`. A UI edit to a seeded configuration is therefore overwritten at the next boot, by a new revision under the seed's or profile's actor that the configuration's history shows. A profile entry or plugin seed sets `seeded_by` (`req-tap-cares-runconfig-model`) so that the editor warns about this; core's own profiles and seeds always set it. An operator who wants different settings creates a new configuration (owner ruling 2026-11-27).

The `fire-collector` step's `secrets` field stays a list of strings (`tap_boot/schemas/boot.schema.json`).

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-boot-1 | Offline Preflight | In Development | A profile entry whose settings fail its component's `CONFIG_SCHEMA`, that names a not-configurable or unregistered component, or whose `secret` is not loaded or is of a kind its component does not accept, aborts boot in preflight, before any grid write, naming the entry and field. | Owner ruling 2026-11-28 (cares-config Q20a): P6 ships in v0.6.0. |
| req-tap-cares-runconfig-boot-2 | Idempotent Apply | In Development | Booting the same profile twice writes each configuration once, under its `entity_id`; a changed entry writes one new revision. | `req-boot-idempotent`. |
| req-tap-cares-runconfig-boot-3 | Plugin Seeds | Proposed | A plugin seed bundle can create a configuration of its own configurable collector and the `not_configurable` configuration of its own not-configurable collector or emitter; a bundle configuration of a configurable emitter is refused. | |
| req-tap-cares-runconfig-boot-4 | Step Secrets Stay Strings | In Development | The `fire-collector` step's `secrets` schema is unchanged; settings never appear on a step. A step may name its `configuration` by `entity_id`, and boot fires and self-tests it with that configuration. | |

## Actions Are A Third Component Kind
----
RID: `req-tap-cares-runconfig-action`

Status: `Proposed`

An action (`spec-tap-cares-action.md`) is configured, selected, delivered, recorded and admitted exactly as a collector or an emitter is. Wherever this spec names "a collector or an emitter" as the component a rule applies to, the rule applies to an action too. The criteria above keep their text; this requirement extends them, so that criteria already built are not restated before the action build lands.

What that means, rule by rule:

- **Declaration.** An action class declares exactly one of `CONFIG_SCHEMA` (with `CONFIG_SCHEMA_VERSION`) or `RUN_CONFIGURATION = NOT_CONFIGURABLE`, and both overlap booleans; `register_action` refuses it otherwise (`req-tap-cares-runconfig-schema`, `req-tap-cares-runconfig-concurrency`).
- **The edge.** A configuration's one `CONFIGURES` edge may target an `Action` (`req-tap-cares-runconfig-edge`). A not-configurable action's plugin seeds its one configuration, naming the action by its natural key, `{"entity_type": "action", "key": {"action_registry": "<scope:key>"}}` (`req-tap-cares-runconfig-not-configurable`).
- **Validation, migration, selection, delivery.** Unchanged. `ActionConfig` carries the same four fields, read as one snapshot at run start (`req-tap-cares-runconfig-delivery`).
- **Credential.** An action declares `SECRET_KINDS`, as a collector does, or `SECRETS = NO_SECRETS`; a configuration of an action that declares none carries an empty `secret_ref` (`req-tap-cares-runconfig-credential`).
- **The run record.** An `ActionJob` records the four parts, and every batch the run writes carries `metadata.run_configuration` and the action's identity under `metadata.action`, a reserved key like `collector` and `emitter` (`req-tap-cares-runconfig-traceability`).
- **The series.** The previous run of an action is the same configuration's last complete run at or after the revision that last changed `secret_ref`, so every change of `secret_ref` starts a new series for an action, a change back included (`req-tap-cares-action-series` in `spec-tap-cares-action.md`). Core derives no withdrawal candidates for an action, because an action has no reconcile phase.
- **Admission.** Two-phase admission, the one occupancy predicate, the idempotency key and the self-test exemption apply to `run_action` (`req-tap-cares-runconfig-concurrency`).

Where collectors and emitters differ, an action follows the collector:

- **No arming.** The arming fields on a configuration stay empty for an action, and no run of an action reads them (`req-tap-cares-runconfig-emitter-arming`).
- **Schedules.** A schedule on an action's configuration is gated by `cares.manage_schedules` and `cares.toggle_schedules`, and a plugin bundle may seed one; the seed guard's refusal of a bundle schedule that targets an emitter's configuration does not extend to an action's (`req-tap-cares-runconfig-seed-guard-1`, owner ruling 2026-12-04).
- **Seeds.** An action follows the collector here too. A boot profile may seed a configuration of a configurable action (`req-tap-cares-runconfig-boot`). Whether a plugin bundle may is stated two ways in this spec for a configurable collector (`-boot-3` allows it; `-seed-guard-2` and the guard as built refuse it), which is Issue# 1622 - tap. Until that is settled the guard's rule holds for an action: a bundle seeds only the one configuration of a not-configurable action.
- **Capability.** Running an action's configuration needs `cares.run_actions`; writing it needs `cares.configure` (`req-tap-cares-runconfig-capabilities`).

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-action-1 | Configured Like A Collector | Proposed | A configurable action's configuration is created, validated at save, migrated, selected and delivered by the same code paths and with the same refusals as a collector's; a not-configurable action has exactly its one seeded configuration. | |
| req-tap-cares-runconfig-action-2 | Recorded Like A Collector | Proposed | After an action run, its `ActionJob` yields the four parts, and each batch it imported through its context, and its lifecycle batch, carries `metadata.run_configuration` and `metadata.action`; a document that sets `metadata.action` itself is refused. | |
| req-tap-cares-runconfig-action-3 | Never Armed | Proposed | No write path sets an arming field on a configuration that `CONFIGURES` an `Action`, and `arm_emitter` refuses one. | |
| req-tap-cares-runconfig-action-4 | Seed Guard Accepts Actions | Proposed | The `schedule-grift-targets` guard and boot preflight accept a seeded configuration that `CONFIGURES` a registered action, and a bundle schedule that targets it; they refuse a `NOT_CONFIGURABLE` action with no seeded configuration or with two, and a configurable action with any bundle-seeded configuration. | |

## Stamp Dimensions

RID: `req-tap-cares-runconfig-stamp-dimensions`

Status: `In Development`

#### Status Details

In development. Decided by the owner on 2026-12-28, in George's words as relayed by atc2: a configuration stamps a set of dimensions on the nodes and edges its runs write, applied by core as a default for every CARES component that writes grid data, not per collector. The decisions:

- The field is optional on every write path: user, editor, API, boot profile and plugin seed. An absent field or `{}` means no stamping. This amends the 2026-12-28 decision that the field be required. George, relayed by atc2 on 2026-12-31: "i don't like that we need a breaking boot profile change for stamped dimensions ... it's more something that individual configurations can opt in to."
- The configuration's value wins over the component's.
- The batch node is not stamped; the applied stamp is recorded in the batch's run-configuration metadata.
- Values are fixed strings, with no templating.
- Mistakes between configurations are the user's to settle, and history records each change.
- The importer applies the stamp at write time, and a GRIFT document has no field for it. George, relayed by atc2 on 2027-01-01: "it's unnecessary on grift - they can just...add the dimension to the entities that are being written."
- An overwrite or a double stamp is reported and the run proceeds. George, relayed by atc2 on 2027-01-01: "the spec should generate warning loglines on the cases where there are weird dimension overwrites and double-stamps. it should still proceed, but warn on the process." And, on the options put to him: "1 warn, 5 info, yes to C. send it to atc2 and do it in the importer". Case 1, case 5 and C are the numbered cases under "Overwrite warnings" and the save-time warning below.
- The save-time warning looks only at configurations of the same component. George, relayed by atc2 on 2027-01-01: "494 same component only."

This replaces Issue# 907 - tap item 1 ("Dimensions per collection") and the backlog line "The configuration reference as a dimension".

#### Implementation

**The field.** `RunConfiguration` gains `stamp_dimensions`, a JSON object.

- Each member's name is a dimension, given by name or id and resolved as a dimension reference resolves in an envelope (`req-grid-dimension-reference-5`, `tap_grid/specs/spec-grid-dimension.md`).
- Each value is a non-empty string.
- The field is optional on every write path. An absent field or `{}` means the configuration stamps nothing. Leaving it out infers nothing, because an opt-in left out is simply not taken, so explicit over silent (Q85c) is not engaged.
- An omitted field is read as no stamping, the same as `{}`. No path refuses an omitted field, and no configuration is recorded as undeclared.
- A member that does not resolve, names a reserved grid key (`tap.*`, including `tap.time`), or has a value that is not a non-empty string is refused on the field, naming the member.
- A member whose dimension allows only a fixed set of values is refused when its value is not one of them. Left to the run, the envelope rules would refuse every document the run writes.
- Two members that resolve to the same dimension, one given by name and one by id, are refused on the field, naming both, when their values differ. When the values are equal the two members are one stamp entry, and nothing is refused (explicit over silent, Q85c).
- Validation runs on every write path that already validates a configuration: the configuration service and editor, the API, a boot profile entry, and a GRIFT or seed import (`req-tap-cares-runconfig-validation`). Every check in this list applies on every path from the release that carries this spec; no path refuses an omitted field.
- A boot profile entry is judged in two places. What the profile alone decides is refused when the profile loads, before any write: a value that is not a non-empty string, a `tap.*` name, and a non-empty stamp on a kind that writes no GRIFT. Whether a member resolves to a live dimension, and whether a bounded dimension allows its value, are facts of the grid, so they are judged when the entry is applied, by the same check every configuration write passes, and a refusal there fails the entry as any refused entry fails. Each entry is applied in its own write: the refused entry writes nothing, the profile's `on_failure` decides whether boot stops there, and entries applied before it stay.
- Values are fixed strings: nothing in a value is expanded from the run, the account or the document.

**Which components.** Every component kind whose runs write grid data through a GRIFT document: collectors, actions and receivers. An emitter writes no grid data of its own: its import, submit and reject entry points raise `ParallelImportRefused` (`tap_cares/run_context.py:145-153`), and the `tap_cares.emitter` role writes only core's own bookkeeping (`tap_cares/emission.py:255`, `:668`). Its configuration still carries the field, and a non-empty value is refused, naming the reason (ACID 9).

The rule is by what a kind writes, not by a list of kinds: a configuration of a kind whose runs write no GRIFT document (an emitter today, and a workflow, whose steps each write under their own configuration) is refused a non-empty `stamp_dimensions`. It is refused, not ignored, so a label that would never be applied cannot be saved.

**Where it is applied.** The GRIFT importer applies the stamp, at write time. The stamp is a parameter of the write that only core sets: the CARES runner gives it to the run's write scope (`run_write_scope`, `tap_grid/write_identity.py`) beside the run's write identity (`req-grift-yield` rule 1), and the importer reads it from the scope (`req-grid-import-grift-run-stamp`, `tap_grid/specs/spec-grid-import-grift.md`).

- The stamp is the `stamp_dimensions` of the configuration revision the run was started with. It is resolved once, when the scope is entered, and does not change during the run.
- A GRIFT document has no field for the stamp. A sender that wants a label on what it writes puts the dimension on its entities.
- An import outside a run's write scope stamps nothing.
- Every run's documents are imported inside the run's scope, so one place covers them all:
  - the collector run context (`run_context.py`, `import_grift`, which both `submit_grift` and `submit_grift_batches` use);
  - the action context (`action_run.py`, `submit_grift`);
  - a reception (`receivers/reception.py`). A reception whose route has no configuration stamps nothing.
- The importer merges the stamp into a document's envelopes after the upgrade and before anything else reads them, so validation, identity keys and the write all see the stamped record.
- A stamped dimension that is part of a type's identity key takes part in the key as a dimension the component sent would. Two configurations that stamp it with different values therefore write two entities, and neither overwrites the other. For the same reason a configuration that drops or changes such a key writes a different entity from then on, and the entity it wrote before is left as it was.

`stamp_document` (`tap_cares/run_record.py`) keeps its one job, the batch-metadata stamp, which records the applied stamp (see "Recorded on the batch").

The component's code does not apply the stamp and cannot skip it.

**What is stamped.**

- **Stamped:** every node and edge record that carries an entity envelope, in every section that writes one: `nodes`, `edges`, and the `nodes` and `edges` of `inserts`, `updates` and `replaces` (`req-grift-write-sections`). Each stamp member is merged into the record's envelope `dimensions`.
- **Not stamped:**
  - a reference that only resolves an existing entity and writes nothing (an edge's endpoint). A record that is named by a batch-local `ref` is written, and is stamped;
  - a removal (`remove` lists, deletes, retirements);
  - the batch node (owner decision).

**The configuration wins.** Where a record's envelope already carries a stamped dimension, the configuration's value replaces the component's. Nothing is refused for it. This settles what the record sends. What is stored afterwards follows the record's own write rules, as for any key (`req-grid-import-grift-run-stamp` rule 7).

- The batch event for the record records the replaced value with its key, so the component's value is not lost from the record of what the run sent. This is one entry per record and is not aggregated.
- Two configurations that stamp one key with different values on one entity overwrite each other on each run, when their records replace another source's keys as a `nodes` or `edges` write does. A record that yields to another source (`on_other_source: yield`) leaves the other configuration's value stored. That is the configuration author's to settle, and history records each change.

**Overwrite warnings.** The importer reports a stamp that replaced a value, and a dropped stamp key that stayed. Each is a GRIFT issue in the import's `warnings`. None of them refuses anything: the record is written and the run completes.

| Case | What happened | Code | Level |
| --- | --- | --- | --- |
| 1 | The record's envelope carried a stamped key with a different value, and the configuration's value replaced it. | `stamp_overrode_component` | warn |
| 2 | The stored entity held a stamped key with a different value, owned by another source, and the write replaced it. A record that yields to the other source replaces nothing and raises none (`req-grid-import-grift-run-stamp` rule 7). | `stamp_overwrote_other_source` | warn |
| 3 | Two configurations stamp one key with different values on one entity. Each one's run replaces the other's value, so each run reports case 2. | `stamp_overwrote_other_source` | warn |
| 4 | The stored entity held a stamped key with the same value, owned by another source. Nothing changes and the other source keeps the key. | none | none |
| 5 | A key dropped from the stamp stays on an entity, because the component still sends it or another source owns it. | `stamp_key_kept_by_owner` | info |

- **Another source** is judged as ownership is: by the write identity of the batch the key's FLIP entry names (`req-grift-yield` rule 1; nested FLIP rule 12).
- **A dropped key (case 5)** is found from the batch record, with no other store. When the runner enters the run's write scope it compares the run's stamp with the `stamp_dimensions` recorded on the configuration's most recent batch written under an earlier revision of the configuration (see "Recorded on the batch"), and gives the dropped keys to the scope beside the stamp; the importer reads them there. The batch is the configuration's, whichever caller or run wrote it. A stamp changes only with a revision, so a batch of the same revision holds the same stamp, and a batch of a later revision (a newer run that finished while this one was queued) is not what this run's revision dropped anything from. A key in that earlier stamp and not in the run's stamp is dropped, and a stamp cleared to empty drops every key it held. It is reported for an entity the run writes when the key is still stored after the write: the record sent it, or its entry belongs to another source. A configuration with no earlier batch, or an earlier stamp of `none`, has no dropped key.
- **One issue per batch per distinct case.** Issues are aggregated in each batch by code, key, replaced value, new value and other owner. Each issue carries those in its `data` with a `count` of the records it covers. No sample of records is kept and the count has no cap.
- **Into the run report.** Core copies each of these issues into the run's report as a diagnostic core produced, at the issue's level, with the issue's `data`. The report's message code is the issue's code in capitals (`STAMP_OVERRODE_COMPONENT`, `STAMP_OVERWROTE_OTHER_SOURCE`, `STAMP_KEY_KEPT_BY_OWNER`), as report codes are written (`req-tap-cares-run-report`). This holds for a collector, an action and a receiver.
- The issue's `level` and `data` members are the GRIFT import result's (`req-grid-import-grift-run-stamp`).

**Warning at save.** The configuration editor warns when a save leaves the configuration stamping a key that another configuration of the same component stamps with a different value. The warning names the key, both values and the other configuration. The save is not refused and needs no second confirmation.

- Only configurations of the same component are compared. Two components that stamp one key differently are reported at run time, by case 2.
- Keys are compared as resolved dimensions, so a name and an id that resolve to one dimension are one key.
- Equal values raise no warning.

**Recorded on the batch.** The applied stamp is copied into the batch's reserved `run_configuration` metadata as `stamp_dimensions`, beside the configuration id and revision (`req-tap-cares-runconfig-traceability`). History therefore shows which labels a run applied and under which revision of its configuration. A document that sets `run_configuration` is already refused as a reserved key (`RESERVED_BATCH_KEYS`), so the stamp cannot be set by a component. When nothing is stamped, the batch records `stamp_dimensions` as `none`, so history tells a run that stamped nothing apart from a batch that carries no stamp record at all.

A reception's batches record it too. A reception pins no revision at a run start, so when its route has a configuration each import reads the configuration as it stands and records `run_configuration` (the configuration id, its revision and version, and `stamp_dimensions`) on the batches it writes, beside their `reception` metadata. A reception whose route has no configuration records no `run_configuration`.

**Ownership.** A stamped key is written by the run's batch, so under nested FLIP rule 12 it is owned by the run's source. A run's write identity names its configuration (`req-grift-yield` rule 1), so two configurations of one component are two sources.

- **A key dropped from the stamp:** the configuration's next run writes records without it. A format "1" `nodes` or `edges` write removes the keys its source owns that the component does not send, so the label comes off. A key the component itself supplies stays, because removing the stamp does not make it absent. A key another source owns stays too. Both are reported as case 5.
- **A key changed in value:** the next run's write changes the value and keeps the owner.
- **An `updates` record:** keeps absent keys, as for any key it does not carry.

**Rollout.** Additive, and not breaking. The field is new and optional, so a boot profile, a plugin seed or a user configuration that omits it still loads and stamps nothing. No boot-profile entry needs an operator edit, no plugin seed needs to change, and there is no staged window.

1. *Existing configurations.* The migration that adds the field is schema only. The field is nullable with no default, and the migration sets it on no stored configuration. A null or absent field stamps nothing, so no configuration needs a value and none is listed. No data step is needed.
2. `RunConfiguration`'s `MODEL_VERSION` rises with its `apply_version` migration (the version-raise rule, tap#1717).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-stamp-dimensions-1 | Optional And Validated | In Development | The field is optional on every write path: user-created configurations, the editor, the API, boot-profile entries and plugin seeds. An absent field or `{}` is accepted and stamps nothing. A member that does not resolve to a dimension, names a `tap.*` key, has a value that is not a non-empty string or that its bounded dimension does not allow, or collides with another member that resolves to the same dimension with a different value, is refused on the field, naming the member. This holds on the service, the API, a boot profile entry and a GRIFT or seed import, and the configuration is not written. A boot profile entry's `tap.*` name, or its non-empty stamp on a kind that writes no GRIFT, is refused when the profile loads, before any write. | Q85c; owner decision (optional, 2026-12-31, amending 2026-12-28) |
| req-tap-cares-runconfig-stamp-dimensions-2 | Every Written Record Is Stamped | In Development | A run of a configuration whose stamp is non-empty writes every stamp member on every node and edge record its documents write, in every section that carries an envelope. This holds for a collector (through `submit_grift` and `submit_grift_batches`), an action and a receiver. | One test per component kind |
| req-tap-cares-runconfig-stamp-dimensions-3 | Not The Component's Choice | In Development | A component's code cannot apply, skip or change the stamp. A run whose code sends records without the stamped keys still lands them stamped. A document has no member that sets, changes or turns off the stamp, and an import outside a run's write scope stamps nothing. | Applied by the importer from the run's write scope |
| req-tap-cares-runconfig-stamp-dimensions-4 | The Configuration Wins | In Development | A record whose envelope carries a stamped key with a different value takes the configuration's value, and unless it yields to another source it is stored with it. The batch event for the record records the component's replaced value with its key, one entry per record. Nothing is refused. | Owner decision (configuration wins) |
| req-tap-cares-runconfig-stamp-dimensions-5 | Not Stamped: References, Removals, The Batch Node | In Development | A reference that only resolves an entity, a removal, and the batch node itself carry no stamp member after the run. | Owner decision (batch node) |
| req-tap-cares-runconfig-stamp-dimensions-6 | Recorded On The Batch | In Development | Every batch a run writes holds the applied stamp in its `run_configuration` metadata as `stamp_dimensions`, and so does every batch a reception writes when its route has a configuration. A document that sets `run_configuration` is refused as a reserved key. | `req-tap-cares-runconfig-traceability` |
| req-tap-cares-runconfig-stamp-dimensions-7 | A Dropped Key Comes Off | In Development | After a key is removed from a configuration's stamp, the configuration's next format "1" `nodes` or `edges` write removes that key from the entities it writes, when the component does not send that key, because the configuration's source owns it. This holds for a record that still matches the entity: when the dropped key is part of the type's identity key the next record matches a different entity, and the earlier one is not written and keeps the label. A key the component supplies stays, and so does a key another configuration or a user owns. | Write identity (`req-grift-yield` rule 1) and nested FLIP rule 12 |
| req-tap-cares-runconfig-stamp-dimensions-8 | Fixed Values | In Development | A value containing text that looks like a template (for example `${account}`) is stored and stamped exactly as written. | Owner decision (fixed strings) |
| req-tap-cares-runconfig-stamp-dimensions-9 | A Kind That Writes No GRIFT Stamps Nothing | In Development | A configuration of a kind whose runs write no GRIFT document (an emitter, a workflow) with a non-empty `stamp_dimensions` is refused on the field, naming the reason, on every write path, and is never saved and then ignored. An emitter's import, submit and reject entry points raise `ParallelImportRefused` (`tap_cares/run_context.py:145-153`), and the `tap_cares.emitter` role's writes are core's own bookkeeping only (`tap_cares/emission.py:255`, `:668`). | `tap_cares/run_context.py`; `tap_cares/emission.py` |
| req-tap-cares-runconfig-stamp-dimensions-10 | Schema-Only Migration, No Data Step | In Development | The migration that adds the field is schema only. The field is nullable with no default, and the migration sets it on no stored configuration. A null or absent field stamps nothing, so no configuration is listed and no data step runs. | Rollout; additive, not breaking |
| req-tap-cares-runconfig-stamp-dimensions-11 | Overwrites Warn And The Run Completes | In Development | A run whose stamp replaces a value the record's envelope carried reports `stamp_overrode_component`, and one whose stamp replaces a different stored value another source owns reports `stamp_overwrote_other_source`, both at level warn. Two configurations that stamp one key differently on one entity each report the second code on their own run. A record that yields to another source replaces nothing and reports no second code. An equal value another source owns reports nothing and keeps its owner. Each batch holds one issue per code, key, replaced value, new value and other owner, with a count and no cap. Every record is written, the run completes, and each issue is in the run's report as a core diagnostic. | Owner decision (2027-01-01: warn, proceed, in the importer) |
| req-tap-cares-runconfig-stamp-dimensions-12 | A Dropped Key That Stays Is Reported | In Development | After a key is removed from a configuration's stamp, a run that writes an entity on which the key is still stored after the write, because the component sent it or another source owns it, reports `stamp_key_kept_by_owner` at level info, aggregated as the warnings are, and the report holds it. This holds when the stamp was cleared to empty. The dropped key is found from the `stamp_dimensions` recorded on the configuration's most recent batch of an earlier revision, and no other store holds an earlier stamp. | Owner decision (2027-01-01: case 5 info) |
| req-tap-cares-runconfig-stamp-dimensions-13 | The Editor Warns At Save | In Development | Saving a configuration whose stamp holds a key that another configuration of the same component stamps with a different value shows a warning naming the key, both values and the other configuration, and the configuration is saved. A configuration of another component with a different value, and an equal value, raise no warning. | Owner decision (2027-01-01: C; Q494 same component only) |

---

## Reconcile Authority And Budget

RID: `req-tap-cares-runconfig-reconcile`

Status: `Implemented`

#### Status Details

Implemented in the 0.10 build. Decided by the owner on 2026-12-28. Revised on 2026-12-29 for the 0.10 breaking release, which is fresh grid only (the 0.10 decision, DECISION.md). A run retires what it no longer observes only when the collector and the configuration that runs it both allow it, and the budget that bounds its probing is set per configuration, with no default. The decisions:

- Authority needs both switches on. The collector's switch is the master: it stays on the `Collector` node (`req-tap-cares-collector-model-12`), and turning it off disarms every configuration of that collector. The configuration's switch is per configuration.
- The budget is per configuration and required. It is the most candidates one run hands to falsifiers; candidates beyond it are recorded as undetermined for budget. Each grid and each configuration sets it. Core supplies no value.
- The budget chain on the collector is removed, and the `Collector`'s `reconcile_budget` field is dropped in the 0.10 build. Nothing reads it once the configuration owns the budget.
- Both fields are required from the first 0.10 boot. There is no migration that sets them, no staged window, and no undeclared state.
- No repeat probing. Confirmation stays as `req-grid-reconcile-hysteresis` defines it. The breaker stays in backlog (`req-grid-reconcile-breaker`).
- Both fields belong to a collector's configuration only. Only a collector's run has a reconcile phase, so on an action's, an emitter's or a receiver's configuration either field is refused. A later release that gives an action a reconcile phase adds the fields to action configurations then, as a breaking change of its own.
- The budget bounds each spender separately. The verb hands at most that many candidates to falsifiers, and a collector that probes on its own evidence makes at most that many probes. Core keeps no shared count between them.
- There is no unlimited budget. The budget is an integer, and 0 probes nothing.
- A run keeps the authority and budget it was opened with. Both are stamped on the run's lifecycle batch at kickoff, before any collector code runs, and the reconcile record reflects that stamp. An edit to the configuration or to the collector's switch while a run waits in the queue reaches the next run, not that one, even though the run's configuration revision is pinned later, at worker start (`req-tap-cares-runconfig-traceability`).

Reconcile 1a and 1b are one 0.10 build.

#### Implementation

**Authority.** `RunConfiguration` gains `reconcile_authority`, a boolean. It is required on every collector configuration on every write path (user, editor, API, boot profile and plugin seed) from the first 0.10 boot. Nothing defaults it, and no migration sets it. A run retires candidates only when `Collector.reconcile_authority` and the configuration's `reconcile_authority` are both true. Otherwise the run stays additive-only and records each candidate as not judged. The run's lifecycle batch names the switch that was off as `reconcile.authority_off`, with four values: `none` when both switches are on; `collector` when only the collector's is off; `configuration` when only the configuration's is off; `both` when both are off. When the collector's switch is off the value is never `configuration`, because the collector's switch alone disarms every configuration of its collector. The value is stamped when the run opens, in the lifecycle batch's `reconcile_config.authority_off`, so a run that never reaches the verb still says which switch was off; the verb copies it into its record, `reconcile.authority_off`, and the not-judged note on each candidate names the switch.

**Budget.** `RunConfiguration` gains `reconcile_budget`, an integer of at least 0, with no default. It is required on every collector configuration on every write path, plugin seeds included. An omitted value is refused on the field, and nothing is written. No value is filled in. The run reads the budget from its configuration only. The fallback chain in `_reconcile_config` (`tap_cares/services/__init__.py`), which reads the collector node, then the class's `RECONCILE_BUDGET_DEFAULT`, then 100, is removed. The `Collector` field `reconcile_budget` is dropped in the 0.10 build. The budget bounds each spender separately: the verb hands at most that many candidates to falsifiers, and a collector that probes on its own evidence makes at most that many probes of its own. Core keeps no count shared between the two. There is no unlimited value: the stamp carries an integer, and a stamp without one probes nothing.

**Where the rule is held.** Both columns are nullable and carry no default, because the fields are stated on one of the four kinds and absent on the other three. "Required" and "refused" are judged where the component kind is known and every write path passes: the pre-commit consistency check (`tap_cares/run_configuration_consistency.py`), which reads the kind from the node the configuration's one live `CONFIGURES` edge points at. A collector's configuration that states either field as null is refused on that field. An action's, an emitter's or a receiver's configuration that states either field is refused on that field, and the refusal names the kind: "reconcile_authority is not valid on an action configuration". Two surfaces refuse earlier, before any write, with the same wording: the boot profile loader, for a `configurations` entry, and the seed guard, for a plugin bundle (the authoring guard and boot preflight). The editor's form shows the two fields on a collector's configuration only, both required, with no initial value on a new one. A collector's configuration that holds a null all the same (a row written below the pipeline) refuses the run at kickoff, before any write, naming the field.

**Arming.** `arm_reconcile` sets the collector's switch and nothing else. It takes no budget, and its audit record holds the switch before and after.

**The collector context.** A collector that withdraws or probes on its own evidence reads the run's authority and budget from its context: `ctx.reconcile_authority`, true only when both switches are on, and `ctx.reconcile_budget`. Core fills both from the stamp on the run's lifecycle batch through the verb's own reader, so the context and the verb cannot disagree. Both are read-only: a collector cannot set either, and the collectors-never-retire walk still forbids naming the stamp's key in collector code.

**Carried into the run.** The run carries both values into its lifecycle batch when it opens, as it does today. The verb reads them from the batch and takes no authority or budget argument (`req-grid-reconcile-verb`). The batch names the switch that was off in `reconcile.authority_off` (`req-tap-cares-runconfig-reconcile-1`). Because every collector configuration carries both values, a run always has them.

**Rollout.** Fresh grid only, in the 0.10 breaking release. The upgrade note says so: back up the old grid, reset the volume, boot 0.10, and re-run the collectors. There is no migration that sets either field, no listing of configurations, and no re-arming. Plugin seeds declare both fields from the first 0.10 boot, through the plugin housekeeping epic (tap#1760), and a seed without them is refused at load. The 0.10 upgrade note also says the `reconcile_authority` and `reconcile_budget` fields must be present in every collector entry of a boot profile's `configurations` section, and absent from every other entry.

`RunConfiguration`'s `MODEL_VERSION` rises to 6 with its schema change in the 0.10 build, and `Collector`'s to 3 as it loses `reconcile_budget` (the version-raise rule, tap#1717). The `run_configuration` step is the identity; the `collector` step drops the field. Migrations `0031` to `0033` of `tap_cares` add the two columns, record the two versions, and drop the collector's column.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-reconcile-1 | Both Switches Required For Retirement | Implemented | A run retires a candidate only when the collector's and the configuration's `reconcile_authority` are both true. When either is false the run records every candidate as not judged, and the lifecycle batch names the switch that was off in `reconcile.authority_off`, with four values: `none` when both switches are on, `collector` when only the collector's is off, `configuration` when only the configuration's is off, and `both` when both are off. When the collector's switch is off the value is never `configuration`. The value is stamped at kickoff in `reconcile_config.authority_off` and copied into the verb's record. | Owner decision 2026-12-28. `tap_cares/tests/test_arm_reconcile.py::TestTheTwoSwitches` (the four values over the two switches); `tap_grid/tests/test_reconcile_verb.py::TestAuthorityOff` (each off value records not judged and retires nothing, and the record names the switch); `tap_cares/tests/test_run_configuration_reconcile.py``::TestTheStamp` (the reader fails closed). |
| req-tap-cares-runconfig-reconcile-2 | Budget Required, No Default | Implemented | A collector configuration without `reconcile_budget`, or without `reconcile_authority`, is refused on the field on every write path, plugin seeds included, and nothing is written. No value is filled in. | Owner decision 2026-12-28; fresh-grid 0.10 decision 2026-12-29. `tap_cares/tests/test_run_configuration_reconcile.py``::TestRequiredOnACollectorConfiguration` (the service, a batch write, an explicit null, an edit that clears, a patch); `tap_boot/tests/test_profile_configurations.py::TestReconcileFields`; `tap_cares/tests/test_seed_guard.py::TestReconcileFields`. |
| req-tap-cares-runconfig-reconcile-3 | Budget From The Configuration Only | Implemented | A run's budget is the configuration's `reconcile_budget`. The class's `RECONCILE_BUDGET_DEFAULT` and the value 100 are never read. A test sets a configuration to a value and sees the run use exactly that value, with no collector field present in the model (`req-tap-cares-runconfig-reconcile-4`). | Removes the chain in `tap_cares/services/__init__.py`. `tap_cares/tests/test_arm_reconcile.py::TestTheTwoSwitches::test_the_budget_is_the_configurations_and_nothing_else`. |
| req-tap-cares-runconfig-reconcile-4 | Collector Field Dropped | Implemented | The `Collector` model drops `reconcile_budget` in the 0.10 build, and no code path reads or writes it. | Nothing reads it once the configuration owns the budget; listed in the 0.10 release body. Migration `0033_collector_reconcile_budget_dropped`; `tap_cares/tests/test_run_configuration_reconcile.py``::TestTheMigrations::test_the_collectors_step_drops_its_budget_and_nothing_else`. |
| req-tap-cares-runconfig-reconcile-5 | No Reset Migration | Implemented | No migration sets `reconcile_authority` or `reconcile_budget` on any stored row. The 0.10 schema add is plain, and no configuration is listed, reset or re-armed. | Fresh grid only (0.10 decision). `tap_cares/tests/test_run_configuration_reconcile.py``::TestTheMigrations`. |
| req-tap-cares-runconfig-reconcile-6 | Seeds Required From The First 0.10 Boot | Implemented | A plugin seed without either field is refused at load from the first 0.10 boot, on the same terms as a user configuration. No seed loads undeclared. | Fleet bump, tap#1760. `tap_cares/tests/test_seed_guard.py::TestReconcileFields`; `tap_cares/tests/test_run_configuration_reconcile.py``::TestRequiredOnACollectorConfiguration::test_a_plugins_seed_without_either_is_refused_on_the_same_terms`. |
| req-tap-cares-runconfig-reconcile-7 | No Repeat Probing | Implemented | A run probes each candidate at most once within the budget. No second probe of the same candidate is made to confirm an answer. | Confirmation is `req-grid-reconcile-hysteresis`; the breaker stays in backlog. The dispatch hands each candidate to its falsifier once (`tap_grid/tests/test_reconcile_verb.py::TestBudget`). |
| req-tap-cares-runconfig-reconcile-8 | Refused Where It Means Nothing | Implemented | An action's, an emitter's or a receiver's configuration that states `reconcile_authority` or `reconcile_budget` is refused on that field on every write path, plugin seeds and boot profile entries included, and nothing is written. The refusal names the kind: "reconcile_authority is not valid on an action configuration". | Only a collector's run has a reconcile phase. Adding the fields to another kind later is a breaking change of its own. "States" means a value: `true`, `false` or an integer. Null is the unstated value, the one every other kind's row stores, so a write or a seed that carries an explicit null on another kind is accepted as stating nothing; the boot profile schema is stricter and admits no null at all. `tap_cares/tests/test_run_configuration_reconcile.py``::TestRefusedOnEveryOtherKind`; `tap_cares/tests/test_receiver_routes.py::test_a_routes_configuration_that_states_a_reconcile_field_is_refused`; `tap_boot/tests/test_profile_configurations.py::TestReconcileFields`; `tap_cares/tests/test_seed_guard.py::TestReconcileFields`. |
| req-tap-cares-runconfig-reconcile-9 | Read-Only Collector Context | Implemented | The collector context gives the run's effective authority (`ctx.reconcile_authority`, true only when both switches are on) and its budget (`ctx.reconcile_budget`), read from the stamp on the run's lifecycle batch that the verb reads. A collector cannot set either, and nothing a collector does changes what the verb reads. | A collector that withdraws or probes on its own evidence gates on these and reads neither switch from a node. `tap_cares/tests/test_run_configuration_reconcile.py``::TestTheCollectorContext`. |
| req-tap-cares-runconfig-reconcile-10 | Arming Sets The Collector Switch Only | Implemented | `arm_reconcile` and `manage.py arm_reconcile` set `Collector.reconcile_authority` and nothing else. Neither takes a budget, and the audit record holds the switch before and after. | The `--budget` option is removed; listed in the 0.10 upgrade note. `tap_cares/tests/test_arm_reconcile.py::TestTheVerb::test_arming_takes_no_budget`, `::TestTheCommand::test_the_command_takes_no_budget`. |

**Deferred requirement.** An earlier draft carried an eighth requirement: falsifiers receive the run's configuration id, `secret_ref` and settings, so they probe the same account the run used. It is not in this spec and is not built in the 0.10 release. It is deferred to unified-systems-com/tap#2193, which owns the falsifier contract. Until that issue lands, falsifiers have no same-account guarantee. The read-only collector context (`req-tap-cares-runconfig-reconcile-9`) is not that requirement: it shows a collector the run's authority and budget, and gives a falsifier nothing.

## Deferred Configuration Work
----
RID: `req-tap-cares-runconfig-backlog`

Status: `Backlog`

- **Ownership of seeded configurations**, in Issue# 1394 - tap: create-if-absent seeds that a user owns after the first write, and profile-managed configurations whose UI edits are refused, as in Grafana provisioning's `allowUiUpdates`. Both need grid machinery that doesn't exist today, a create-only import mode and an enforced ownership marker. In v0, `seeded_by` warns instead.
- **Cloning with lineage**, in Issue# 1394 - tap: a "clone" action that prefills the create form from an existing configuration, and a `CLONED_FROM` edge that records the lineage. Built once a defined consumer use case exists (owner ruling 2026-11-27).
- **One-off run configurations.** A likely shape: clone a configuration, edit it, run it, and mark it temporary or one-off. Not designed.
- **Refinements in Issue# 1394 - tap:** a cap lowered while a job is queued; resetting watermarks when a scope is widened (in v0, run a full refresh, `req-tap-cares-progressive-watermark-9`); a `secret_ref` changed A→B→A; cross-configuration caps and rate limits; further race tests.
- **A history version column** comes back as its own fleet wave if the history-count invariant (`req-grid-history-version`) cannot be held.
- **Scoped grants** (Issue# 1204 - tap): grants per component or per configuration, and a per-credential "use" grant.
- **A collector-side analogue of emitter arming**, and options such as no self-approval (the person who edits a configuration may not arm it) (Issue# 1204 - tap).
- **Per-configuration `SIDE_EFFECTS`** (Issue# 1371 - tap).
- **Operations, in Issue# 1394 - tap** (owner ruling 2026-11-27): pausing or disabling a configuration; failure notifications; job retention; export and promotion of configurations made in the UI; a test-before-save self-test of a candidate configuration; the rolling-deploy schema-skew case, where old and new workers see different `CONFIG_SCHEMA_VERSION`s.
- **Staying on Issue# 907 - tap**, out of this spec: edge authority; the actor or role a run executes as (Issue# 1204 - tap); dangling-edge and rejection policy; the collector's reconcile switch, which stays on `Collector` (`req-tap-cares-collector-model-12`); the reconcile breaker and repeat probing, in backlog (`req-grid-reconcile-breaker`); file-based operator settings.

### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-runconfig-backlog-1 | Deferred Work Named | Backlog | Each item lands as its own requirement when a consumer needs it. | |

## Adoption

Moving each plugin onto run configurations (the cut-over) is separate work, one issue per plugin.

**First step: declare.** Every plugin, and core's in-repo test plugins (`grid_fixtures` and the `validation_sample` fixture, `tap_plugins/tests/fixtures/validation_sample`, first), adds a one-line declaration to each collector and emitter class, `RUN_CONFIGURATION = NOT_CONFIGURABLE` or its `CONFIG_SCHEMA`, and a not-configurable component's plugin ships its seed. Once core enforces `req-tap-cares-runconfig-schema-4` and `req-tap-cares-runconfig-seed-guard`, plugin CI goes red and boot refuses until each plugin declares. That is a deliberate, loud failure, not a regression to work around.

**Schedules.** Plugin schedule bundles that target a collector today retarget, as part of the cut-over, to the uuid of that collector's seeded configuration (a configurable default, or its `not_configurable` one).

What moves and what stays, under `req-tap-cares-runconfig-credential`'s liveness test (inventory read from the plugin repositories and their specs; each cut-over confirms a moved field is not needed to authenticate):

| Plugin | Moves to a configuration | Stays in the envelope or operator file |
| --- | --- | --- |
| aws_core | `regions` / `regions_allowed`, `partition`, `use_fips_endpoint`, `expected_account_id`, include / exclude types, `accounts_allowed`, `retire_within_selection`, findings budgets, Inspector and SSM compliance flags, `generate_credential_report`; assume-role `role_arn`, `role_session_name`, `duration_seconds` | The credential |
| github_core | `owner`, `repos`, `initial_run_limit`; the SBOM collector's settings file beside its secret | `api_base_url`; the credential |
| qualys | `subscription` (verified against the credential at run start), `scope`, `sources`, `integrations`, `networks` | `api_host`, `ca_bundle`; the credential |
| anchore | `account` (verified against the credential at run start), `scope.*`, `inventory_max_age_hours`, `limits.*` (required fields, seeded with today's values), `create.*`, `annotation_excluded_keys` | `base_url`, `ca_bundle`, `scheme`; the credential |
| tenable (spec only) | `network_name`, `scope`, `scan_result_window_days`, `feed_stale_days` | `base_url`, `ssl_verify`, `ca_bundle`; the credential |
| zizmor | `PERSONA`, today a constant (Issue# 310 - tap) | |
| compliance_core, fedramp_20x_vdr | `SEARCH_ENTITY_IDS`, today a constant | |
| grype, vuln_mosaic | | Mirror settings, in their operator settings files |

## Prior Art

- **Airbyte connector specification.** A JSON Schema subset its UI renders as a form, `oneOf` discriminated by a constant, `order` and `multiline` hints, and secrets marked in the schema. Borrowed: the subset and the hints. Changed: a secret-marked field is refused here rather than stored, because secrets never enter a configuration.
- **Airbyte attempts, SLSA provenance, Airflow 3 bundle versions** (surveyed on Issue# 907 - tap, 2026-11-21): the run points at the exact configuration it ran with. That is the id and revision on the job and the batch.
- **Airbyte and Fivetran** forbid sharing a cursor across connections (data loss or corruption), and Fivetran re-syncs after a permission change: hence per-configuration watermarks and a new series on a new `secret_ref`.
- **Meltano** keys incremental state by a state ID per pipeline, not per extractor; the series here is the configuration, not the collector.
- **Issue# 308 - tap.** zizmor's plugin-owned settings node, user-creatable on the `Schedule` precedent, is the shape this generalizes.
