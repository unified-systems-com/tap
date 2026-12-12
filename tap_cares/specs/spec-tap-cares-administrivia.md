# tap-cares Administrivia Surface Specification

## Philosophy

tap-cares's administrivia surface gives humans a clear control surface for observing and operating CARES capabilities. The first target is collectors: users should be able to see which collectors exist, whether their runner code is available, what happened during recent runs, and manually execute the FedRAMP 20x KSI collector from a TAP-native page.

The canonical CARES runtime concepts remain owned by `tap_cares`: `Collector`, `CollectionJob`, `HAS_COLLECTION_JOB`, collector registry resolution, Django Tasks execution, and GRIFT batch correlation. The pages and panels that surface these concepts live in the Administrivia plugin under `plugins/administrivia/tap_cares/` because Administrivia is TAP's first-party host for internal operator pages — every spec describing one of those pages is filenamed `spec-...-administrivia.md` so the operator-page surface is trivially grep-able as a class.

This surface is intentionally human-triggered. Pressing a Run button is explicit user intent to execute an existing on-grid collector capability. This spec does not introduce autonomous actions, scheduler policy, or a new write path around the CARES service layer.

## Goals

|    |                     |                                                                 |
| :---: | ---              | ---                                                             |
| 1. | Observable          | Show collector readiness, run state, last outcome, and failures |
| 2. | Executable          | Let a user manually execute an on-grid collector capability |
| 3. | Drillable           | Let users inspect a collector's run history and GRIFT batch outcomes |
| 4. | Implementation-Clear | Keep CARES semantics in `tap_cares` while hosting UI code in Administrivia |
| 5. | KSI-Ready           | Support the initial "run FedRAMP 20x KSI collector" workflow |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-cares-administrivia-ownership | [Administrivia Ownership](#administrivia-ownership) | Implemented | CARES owns semantics; Administrivia hosts the operator pages |
| req-tap-cares-administrivia-homepage | [CARES Homepage](#cares-homepage) | Implemented | Overview page for CARES subsystem status, starting with collectors |
| req-tap-cares-administrivia-collector-table | [Collector Table](#collector-table) | Implemented | Table listing available collectors and their latest run state |
| req-tap-cares-administrivia-collector-readiness | [Collector Readiness Display](#collector-readiness-display) | Proposed | CARES surfaces collector self-test status and doc-linked next steps |
| req-tap-cares-administrivia-manual-run | [Manual Collector Execution](#manual-collector-execution) | In Development | Human-triggered Run per run configuration calls `run_collection()` with that configuration and a client idempotency key |
| req-tap-cares-administrivia-htmx-trigger | [HTMX Trigger Surface](#htmx-trigger-surface) | Implemented | v0 browser POST path for manual collector execution |
| req-tap-cares-administrivia-collector-detail | [Collector Detail Page](#collector-detail-page) | Implemented | Collector-specific page with metadata and run history |
| req-tap-cares-administrivia-run-observability | [Run Observability](#run-observability) | Implemented | Display timestamps, status, errors, task IDs, and GRIFT batch correlation |
| req-tap-cares-administrivia-ksi-path | [FedRAMP KSI Collector Path](#fedramp-ksi-collector-path) | Implemented | Initial happy path for executing the KSI collector from the homepage |
| req-tap-cares-administrivia-schedule-table | [Schedule Table](#schedule-table) | Implemented | Schedules panel on the CARES homepage, alongside the collectors panel |
| req-tap-cares-administrivia-schedule-detail | [Schedule Detail Page](#schedule-detail-page) | Implemented | Schedule-specific page with configuration, target, and fire history |
| req-tap-cares-administrivia-fire-history | [Fire History](#fire-history) | Implemented | Per-schedule fire log surfaced on the detail page |
| req-tap-cares-administrivia-configuration-list | [Run Configuration List](#run-configuration-list) | In Development | Every configuration of every collector and emitter, with validity and run status |
| req-tap-cares-administrivia-configuration-page | [Run Configuration Page](#run-configuration-page) | In Development | One configuration: settings, secret ref, flags, revisions, the runs that used it |
| req-tap-cares-administrivia-configuration-edit | [Run Configuration Create And Edit](#run-configuration-create-and-edit) | In Development | Hosts tap_cares's generic typed editor; refusals per field; seeded warning |
| req-tap-cares-administrivia-job-configuration-column | [Configuration Column On Job Tables](#configuration-column-on-job-tables) | In Development | Each collection job table names the configuration and revision a run used |
| req-tap-cares-administrivia-api-trigger | [API Trigger Surface](#api-trigger-surface) | Backlog | Future API chokepoint for collector execution requests |

### Administrivia Ownership
----
RID: `req-tap-cares-administrivia-ownership`

Status: `Implemented`

Trace: `process` — repo-layout and naming convention (CARES specs file under `tap_cares/specs/`, operator pages host in the Administrivia plugin); conformance is authoring discipline, and the execution contracts it restates are owned by spec-tap-cares-collector.md

The CARES administrivia-surface requirements live in `tap_cares/specs/` because the behavior being surfaced belongs to `tap_cares`. The naming convention is deliberate: any spec whose pages or panels render through the Administrivia plugin is filenamed `spec-...-administrivia.md` (e.g. this file, `spec-tap-cares-administrivia.md`), and any cross-spec reference uses the same form. That makes the operator-surface family trivially grep-able as a class — `grep -rln "spec-.*-administrivia"` returns the full set.

The initial page, panel, template, static asset, and optional view code lives in:

```text
plugins/administrivia/tap_cares/
```

Administrivia should reference this spec from its hosted-surface index rather than duplicating these CARES requirements.

The administrivia surface must use existing CARES services and models:

- `Collector` for on-grid collector capability rows
- `CollectionJob` for run history
- `HAS_COLLECTION_JOB` for collector-to-run provenance
- `tap_cares.registry.get_collector()` or equivalent registry inspection for runner availability
- `tap_cares.services.run_collection()` for manual execution and for Self-test-only runs (via its `run_mode` argument — `full` vs `self_test_only`, per `tap_cares/specs/spec-tap-cares-collector.md` `req-tap-cares-collector-self-test-16`)
- `CollectionJob.self_test` for the persisted phase-1 readiness result (the surface reads the latest job's value; readiness is never written to the `Collector` node)
- `CollectionJob --PRODUCED_BATCH--> Batch` edges for imported/skipped GRIFT batch correlation (`tap_grid/specs/spec-grid-edge.md` `req-grid-edge-produced-batch`; there is no `CollectionJob.grift_batches` field per `req-tap-cares-collector-grift-import-6`)
- `RunConfiguration` and the `tap_cares.services` reads over it (`configuration_states`, `run_status`, `runs_of_configuration`, `configuration_revisions`, `admission_blocker`, `schedule_target`, `configurations_by_id`), and `tap_cares.config_form.RunConfigurationEditorDescriptor` for create and edit (`spec-tap-cares-run-configuration.md`, `req-tap-cares-runconfig-web`)
- `Schedule` for on-grid recurring policy rows
- `ScheduleFire` for fire history
- `SCHEDULED_TARGET` / `HAS_FIRED` / `TRIGGERED_JOB` edges for schedule-target, schedule-fire, and fire-job provenance

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-administrivia-ownership-1 | Spec Lives With CARES | Implemented | CARES administrivia-surface behavior is specified under `tap_cares/specs/`. | |
| req-tap-cares-administrivia-ownership-2 | Pages Live In Administrivia | Implemented | The pages, panels, templates, and static assets that render this surface live under `plugins/administrivia/tap_cares/`. | |
| req-tap-cares-administrivia-ownership-3 | Service Layer Execution | Implemented | Manual execution routes through `tap_cares.services.run_collection()`. | |
| req-tap-cares-administrivia-ownership-4 | No New Execution Path | Implemented | The administrivia surface does not bypass collector registry, Django Tasks, CollectionJob, or GRIFT import contracts. | |
| req-tap-cares-administrivia-ownership-5 | Filename Convention | Implemented | Specs whose pages or panels are hosted by the Administrivia plugin are filenamed `spec-...-administrivia.md`, so the operator-surface family is grep-able as a class. | |

### CARES Homepage
----
RID: `req-tap-cares-administrivia-homepage`

Status: `Implemented`

Trace: `external` — administrivia plugin (evicted; its panels and shipped tests cite this RID)

The CARES homepage is the top-level Administrivia page for CARES subsystem status.

v0 focuses on collectors and schedules. The page should be structured so future sections can add receivers, emitters, and actions without redesigning the route.

Initial route:

```text
/administrivia/cares
```

Page content:

- summary strip with collector counts and run health
- collectors table
- schedules table — see [Schedule Table](#schedule-table)

Recommended summary values:

- total collector nodes
- collectors with resolvable runner code
- collectors with missing runner code
- collectors by readiness status (`ready`, `warning`, `unconfigured`, `misconfigured`, `error`)
- currently running collection jobs
- last successful collection time
- collectors whose latest run failed

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-administrivia-homepage-1 | Route Exists | Implemented | CARES homepage is reachable at `/administrivia/cares`. | |
| req-tap-cares-administrivia-homepage-2 | Collector Focus | Implemented | v0 homepage shows collector status before other CARES subsystems exist. | |
| req-tap-cares-administrivia-homepage-3 | Summary Strip | Implemented | Homepage includes aggregate collector health and run-state summary values. | |
| req-tap-cares-administrivia-homepage-4 | Future Subsystems Reserved | Implemented | Layout leaves room for future receivers, emitters, actions, and schedules. | |

### Collector Table
----
RID: `req-tap-cares-administrivia-collector-table`

Status: `Implemented`

Trace: `external` — administrivia plugin (evicted; its panels and shipped tests cite this RID)

The collectors table lists all on-grid `Collector` nodes and summarizes their execution readiness and recent run outcome.

Initial columns:

| Column | Source | Notes |
| --- | --- | --- |
| Name | `Collector.name` | Row opens collector detail page |
| Source Plugin | `collector_registry` scope (raw dotted path) | Shown as a small code badge. Human-readable plugin names are a future enhancement (deferred — see Future). |
| Description | `Collector.description` | Plain text; gets the dominant horizontal column space |
| Status | collector self-test result | `ready`, `warning`, `unconfigured`, `misconfigured`, or `error`, with short next-step text and docs link when applicable |
| Run State | latest `CollectionJob.status` | `idle`, `queued` (`running` with `task_started_at` empty), `running`, or current status (`req-tap-cares-run-collection-job`) |
| Last Run | latest finished `CollectionJob.conclusion` | The finished run's outcome: `complete`, `partial`, `failed`, or `abandoned` (status `abandoned`), or `never run`; a partial run is never shown as a success (`req-tap-cares-run-conclusion`) |
| Last Run At | latest finished `CollectionJob.finished_at` | Empty for never run |
| Summary | latest finished `CollectionJob.report` summary | At-a-glance one-liner describing the last run, from the run report's summary (`req-tap-cares-run-report`); empty when the component set none. |
| Action | Administrivia panel POST | One entry per run configuration of the collector, each with its own Self-test and Run buttons; there is no per-collector Run (`req-tap-cares-runconfig-web-3`). The entry names the configuration and links its page; a not-configurable collector's one entry reads "Not configurable". A configurable collector with no configuration shows a link to create one. |

The Status column is distinct from run history. A collector can have a successful previous run and still be `misconfigured` today because a secret file was removed, a binary disappeared, or a required upstream is unreachable. Conversely, a collector can be `ready` even if it has never been run.

Availability is no longer a standalone column. Missing runner code is represented as readiness `error` with a `RUNNER_UNAVAILABLE` check. The Run button stays disabled for non-runnable readiness states, and those rows are tinted to indicate that operator action is needed.

The Registry Key column was removed because the full `scope:key` is already visible on the collector detail page; the homepage table doesn't need to repeat it.

The table auto-refreshes via a quiet HTMX GET poll every 5 seconds so manual-Run state and in-flight job lifecycle transitions appear without an operator reload. The poll is rooted on the panel container and re-issued each swap. The poll never runs a live self-test: the Status column renders from the latest persisted `CollectionJob.self_test` (a cheap field read). A fresh readiness check is only ever produced by an explicit Self-test action (a `self_test_only` `CollectionJob`), keeping live collector checks off the 5-second cadence.

The table should avoid implying that readiness and last run outcome are the same thing. A collector with a non-ready self-test result can still have a historical successful run; the row tint, status pill, and disabled Run button surface current readiness without conflating it with the last-run outcome.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-administrivia-collector-table-1 | All Collectors Listed | Implemented | Table includes every on-grid `Collector` node. | |
| req-tap-cares-administrivia-collector-table-2 | Readiness Distinct | Proposed | Collector readiness is shown by Status column, row tint, and Run button state, separate from last-run outcome columns. | Replaces the previous registry-availability-only display. |
| req-tap-cares-administrivia-collector-table-3 | Latest Job Summarized | Implemented | Table displays latest run state, last finished run, timestamp, and bounded error summary. | |
| req-tap-cares-administrivia-collector-table-4 | Row Drilldown | Implemented | Clicking a collector row opens the collector-specific Administrivia page. | |
| req-tap-cares-administrivia-collector-table-5 | Quiet Auto-Refresh | Implemented | The table polls itself via HTMX GET every 5 seconds and replaces its outer HTML in place, so manual-Run state and in-flight job transitions appear without a page reload. | |

### Collector Readiness Display
----
RID: `req-tap-cares-administrivia-collector-readiness`

Status: `Proposed`

The CARES administrivia surface consumes the collector self-test contract from `tap_cares/specs/spec-tap-cares-collector.md` `req-tap-cares-collector-self-test`. It does not re-implement self-test mechanics; in particular it does not call the `self_test_collector` service entry point directly and does not persist readiness itself. Self-test is **phase 1 of a `CollectionJob`**, the run-task body is the sole writer of the structured result onto `CollectionJob.self_test` (`req-tap-cares-collector-self-test-2`), and `run_collection()` is the sole creator of `CollectionJob` rows (`req-tap-cares-collector-job-model-18`). Administrivia is a read-and-trigger surface over that contract.

For each collector row, Administrivia should:

1. Resolve the registered runner so a missing runner is shown as readiness `error` (a `RUNNER_UNAVAILABLE` check is produced by the self-test service; the surface displays it).
2. Read the **latest `CollectionJob.self_test`** for the collector as current best-known readiness — a cheap field read, not a live check (`req-tap-cares-collector-self-test-9`).
3. Display the top-level readiness status.
4. Display or expose the self-test summary.
5. Render individual checks on the collector detail page.
6. Render documentation links from result/check `docs` references when present.
7. Disable the Run button unless the latest-known status is `ready` or `warning` (UI courtesy gate; the authoritative gate is phase 1 of the run itself — `req-tap-cares-collector-self-test-10`).

The table must **not** run live collector self-tests on its 5-second HTMX poll: the Status column is rendered from the latest persisted `CollectionJob.self_test`. A fresh readiness check is obtained only by an explicit Self-test action. Readiness is persisted exactly where the collector contract puts it — on `CollectionJob.self_test`, the unified run+readiness history — and never on the `Collector` grid node and never in a separate readiness store.

The collector table and detail page both include a Self-test button. The button POST calls `tap_cares.services.run_collection(collector, run_mode="self_test_only")`, which creates a `self_test_only` `CollectionJob` on the standard async path (`req-tap-cares-collector-self-test-16`). Because the job is async, the result is **not** rendered synchronously in the POST response: the detail page surfaces it by polling (below), and the table surfaces only a "queued" flash plus its existing 5-second lifecycle poll — the full check list is viewed on the detail page, not inline in the table.

**Unknown readiness.** When no `CollectionJob` has produced a `self_test` yet (a brand-new collector that has never run or self-tested), readiness is `unknown`. `unknown` is **not** a non-runnable status: it is neutral, the courtesy gate stays open, and phase-1 of the next run is the authoritative readiness check (`req-tap-cares-collector-self-test-10`). The surface invites the operator to queue a Self-test.

**Detail page layout (operator-intent ordering).** The collector detail page orders actions by when the operator needs them:

- The **Run** button is the page's primary action: large and prominent, top-right of the page header, alone (no Self-test button competing in the header). It is courtesy-gated from the latest persisted `CollectionJob.self_test` and disabled while a run is in progress.
- The **Self-test** button is a secondary action co-located in the *same row/div as the self-test results*, lower down the page — where an operator already is when they are thinking about readiness. It is not in the header.
- That self-test results block **HTMX-polls itself** (a scoped `hx-select` re-fetch on the standard panel route, ~5s) and re-renders from the **latest persisted `CollectionJob.self_test`**. The poll never triggers a live self-test — it re-reads persisted state — so an async `self_test_only` job's result appears in place without a manual reload, consistent with `req-tap-cares-collector-self-test-9` (cheap field read, not a live check on a timer).

The detail page shows the full check list with pass/warn/fail/skip state, message, redaction-safe context, `checked_at`, and docs links. This is the first bridge between plugin-authored docs and the operator UI: errors should point to canonical docs rather than carry full setup instructions inline.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-administrivia-collector-readiness-1 | Self-Test Consumed | Proposed | The surface reads the latest `CollectionJob.self_test` for each collector; it does not call `self_test_collector` directly and does not run live self-tests on the table poll. | Cross-ref `req-tap-cares-collector-self-test-9`. |
| req-tap-cares-administrivia-collector-readiness-2 | Status Column | Proposed | The collector table displays readiness status separately from latest run state and last run outcome. | |
| req-tap-cares-administrivia-collector-readiness-3 | Run Button Gated | Proposed | Manual Run is disabled for `unconfigured`, `misconfigured`, and `error`; `ready` and `warning` are runnable in v0. This is a courtesy gate; the authoritative gate is phase 1 of the run. | Cross-ref `req-tap-cares-collector-self-test-10`. |
| req-tap-cares-administrivia-collector-readiness-4 | Detail Checks | Proposed | The collector detail page renders the full accumulated self-test checks with messages, status, safe context, and docs links. | |
| req-tap-cares-administrivia-collector-readiness-5 | Docs Links | Proposed | Docs references returned by self-tests render as links to canonical plugin documentation. Interim: raw `ref`/`label` shown, no link (the named stub). | Resolution owned by `specs/spec-docs.md` `req-docs-ref-resolution`; web rendering by `tap_web` `req-web-rendering-docref`; both Backlog. |
| req-tap-cares-administrivia-collector-readiness-6 | No Separate Readiness Store | Proposed | Administrivia writes no readiness to the `Collector` node and keeps no separate readiness store; readiness is persisted by the run-task body on `CollectionJob.self_test` and the surface only reads the latest. | Cross-ref `req-tap-cares-collector-self-test-2`. |
| req-tap-cares-administrivia-collector-readiness-7 | Self-Test Button | Proposed | Collector table and detail surfaces provide a Self-test button whose POST calls `run_collection(collector, run_mode="self_test_only")`, creating a `self_test_only` `CollectionJob`. Result is not rendered synchronously: detail page polls it in; table shows a queued flash and full results live on the detail page. | Cross-ref `req-tap-cares-collector-self-test-16`; replaces the earlier "without creating a CollectionJob" framing. |
| req-tap-cares-administrivia-collector-readiness-8 | Detail Action Ordering | Proposed | On the collector detail page the Run button is the primary action, large/prominent/top-right/alone; the Self-test button is secondary, co-located in the same row/div as the self-test results lower down. | Operator-intent ordering. |
| req-tap-cares-administrivia-collector-readiness-9 | Self-Test Block Polls | Proposed | The detail-page self-test results block HTMX-polls (scoped `hx-select`, ~5s) and re-renders from the latest persisted `CollectionJob.self_test`; the poll re-reads persisted state and never triggers a live self-test. | Cross-ref `req-tap-cares-collector-self-test-9`. |
| req-tap-cares-administrivia-collector-readiness-10 | Unknown Readiness Is Open | Proposed | With no `CollectionJob.self_test` yet, readiness is `unknown`: neutral, not a non-runnable status, courtesy gate stays open; phase-1 of the next run is authoritative. | Cross-ref `req-tap-cares-collector-self-test-10`. |

### Manual Collector Execution
----
RID: `req-tap-cares-administrivia-manual-run`

Status: `In Development`

Trace: `external` — administrivia plugin (evicted; its panels and shipped tests cite this RID)

The CARES administrivia surface provides a manual Run action **per run configuration**, and a Self-test beside it, on the homepage and on the collector detail page. There is no per-collector Run (amended by `req-tap-cares-runconfig-web-3`, `spec-tap-cares-run-configuration.md`). On the detail page, a collector with exactly one configuration keeps its single prominent header Run, acting on that configuration (`-collector-readiness-8`); with several, each configuration's row carries its own pair. Run per configuration on the collector detail page as well as the homepage: owner ruling 2026-11-29 (cares-config Q29).

The Run action is a human-triggered POST. It must:

1. Resolve the target `Collector` by entity ID and take the chosen run configuration's entity ID from the form.
2. Verify that the collector's registry key resolves to a registered runner.
3. As a **courtesy** pre-check on the detail page, read the latest `CollectionJob.self_test` and refuse the click for a non-runnable last-known status (`unconfigured` / `misconfigured` / `error`). This is convenience only — it is a cheap field read, not a fresh live check. The **authoritative** gate is phase 1 of the run itself (`req-tap-cares-collector-self-test-10`).
4. Carry the **client-generated idempotency key** the browser minted for that form (`req-tap-cares-runconfig-concurrency-8`): one key per rendered form, kept across a double-click, so a double-click opens one run. A Run request without a key is refused, never run unkeyed. Self-test requests carry one too, so a double-click queues one self-test (owner ruling 2026-11-29, cares-config Q29).
5. Call `tap_cares.services.run_collection(collector, run_configuration=<configuration>, idempotency_key=<key>)` (default `run_mode="full"`; Self-test passes `run_mode="self_test_only"`). A configuration that does not configure the collector is refused by the service (`req-tap-cares-runconfig-selection-2`).
6. Display the created `CollectionJob`; a start refused at the limit comes back as a closed job naming the blocking run, and the flash says so.
7. Refresh the homepage row or navigate to the collector detail page.

**At the limit.** While a configuration is at its limit, its Run button is disabled and the row names and links the blocking run (`req-tap-cares-runconfig-concurrency-8`), read from `tap_cares.services.admission_blocker`, which is advisory and takes no lock. The service-layer policy is `req-tap-cares-runconfig-concurrency`: declared overlap per component, atomic admission, a refusal recorded and never queued.

**Full refresh** sits beside Run only for a configuration whose component uses watermarks (`req-tap-cares-runconfig-web`). No component can declare watermarks yet (`req-tap-cares-progressive-watermark-9`, Proposed), so the action has no case and is not built; it lands with watermark-9. **Emitter** Run controls are Backlog with the emitter table (`req-tap-cares-v0-emitter-14`).

The UI handler must not create `CollectionJob` nodes or `HAS_COLLECTION_JOB` edges directly. It is an adapter from a browser POST into the CARES execution service. `run_collection()` owns job creation, edge creation, task enqueueing, and concurrency enforcement, and that service must route TAP-managed node and edge creation through the grid service layer.

**Current Deviation (v0).** The eventual flow inserts the scheduler subsystem between the Administrivia POST and `run_collection`: the Administrivia panel handler creates a `ScheduledCollection` (or run-now trigger) and the scheduler picks it up and calls `run_collection`. The scheduler subsystem is not yet specced or built. Until it lands, the Administrivia panel handler calls `run_collection` directly. This is documented in the collector spec at `req-tap-cares-collector-run-collection` and is the same temporary state described there.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-administrivia-manual-run-1 | POST Only | Implemented | Manual execution uses a POST action, not a GET link. | |
| req-tap-cares-administrivia-manual-run-8 | Run Per Configuration | In Development | The homepage and the collector detail page offer Run and Self-test per run configuration and no per-collector Run; each POST names the configuration and calls `run_collection` with it. | Amends this requirement per `req-tap-cares-runconfig-web-3`. |
| req-tap-cares-administrivia-manual-run-9 | Idempotency Key Per Request | In Development | Each Run request carries a key the browser minted for its form; two requests with one key open one run; a Run request without a key is refused and opens nothing. | `req-tap-cares-runconfig-concurrency-8`. |
| req-tap-cares-administrivia-manual-run-10 | Disabled At The Limit | In Development | While `admission_blocker` names a blocking run for a configuration, that configuration's Run is disabled and the row links the blocking run. | Advisory display; the service refuses authoritatively. |
| req-tap-cares-administrivia-manual-run-2 | Registry Checked | Implemented | UI checks runner availability before enqueuing and surfaces missing runner errors. | |
| req-tap-cares-administrivia-manual-run-3 | Uses run_collection | Implemented | Manual execution calls `tap_cares.services.run_collection()`. | |
| req-tap-cares-administrivia-manual-run-4 | Job Visible | Implemented | The resulting `CollectionJob` is visible after the action completes. | |
| req-tap-cares-administrivia-manual-run-5 | Duplicate Running Guard | Implemented | UI may prevent or warn against starting a second manual run when the collector already has a `RUNNING` job. | Superseded in practice by `-manual-run-9` and `-10`: the idempotency key and Run disabled at the configuration's limit. |
| req-tap-cares-administrivia-manual-run-6 | No Direct Node Creation In UI | Implemented | The UI handler does not directly create `CollectionJob` nodes or `HAS_COLLECTION_JOB` edges. | Creation belongs to CARES services and the grid service layer. |
| req-tap-cares-administrivia-manual-run-7 | Readiness Courtesy Check | Proposed | UI reads the latest `CollectionJob.self_test` and refuses the click for a non-runnable last-known status, surfacing the self-test summary/docs links. This is a courtesy gate only; phase-1 of the run is authoritative. | Cross-ref `req-tap-cares-collector-self-test-9` (courtesy) and `-10` (authoritative). |

### HTMX Trigger Surface
----
RID: `req-tap-cares-administrivia-htmx-trigger`

Status: `Implemented`

Trace: `external` — administrivia plugin (evicted; its panels and shipped tests cite this RID)

The initial browser trigger surface for manual collector execution is an HTMX POST handled by an Administrivia CARES panel type.

The preferred v0 flow:

1. The CARES homepage hosts a collector-administrivia panel.
2. Each collector row renders a Run button inside a small form.
3. The form posts to the panel endpoint with HTMX.
4. The panel type implements `handle_post(panel, request)`.
5. `handle_post()` validates the action and target collector entity ID.
6. `handle_post()` calls `tap_cares.services.run_collection()`.
7. The panel re-renders itself or the affected row with updated job state.

The POST target is the existing TAP Web panel endpoint:

```text
/panel/<panel-slug>--<panel-entity-id>/
```

Example form shape:

```html
<form hx-post="/panel/<panel-slug>--<panel-entity-id>/"
      hx-target="#cares-collectors-panel"
      hx-swap="outerHTML">
  <input type="hidden" name="action" value="run_collector">
  <input type="hidden" name="collector_entity_id" value="<collector-entity-id>">
  <button type="submit">Run</button>
</form>
```

This is intentionally a v0 Administrivia-surface adapter, not a general external API. The HTMX handler must not contain collector execution semantics beyond request validation, message shaping, and invoking the CARES service. It must not bypass the service layer for node creation, edge creation, task enqueueing, or concurrency checks.

Because bespoke HTMX POST handlers can become scattered management chokepoints, this path should be revisited once TAP invests more heavily in `tap_api` as the canonical external request surface. See [API Trigger Surface](#api-trigger-surface).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-administrivia-htmx-trigger-1 | Panel POST Surface | Implemented | v0 manual collector execution is triggered by HTMX POST to a TAP Web panel endpoint. | |
| req-tap-cares-administrivia-htmx-trigger-2 | handle_post Dispatch | Implemented | The CARES Administrivia panel type handles POSTs through `handle_post(panel, request)`. | |
| req-tap-cares-administrivia-htmx-trigger-3 | Action Validated | Implemented | The handler validates the requested action and collector entity ID before calling services. | |
| req-tap-cares-administrivia-htmx-trigger-4 | Service Layer Only | Implemented | The handler calls `run_collection()` and does not create nodes, edges, jobs, or tasks directly. | |
| req-tap-cares-administrivia-htmx-trigger-5 | Fragment Refresh | Implemented | Successful or failed POSTs return a refreshed panel or row fragment with visible state. | |

### Collector Detail Page
----
RID: `req-tap-cares-administrivia-collector-detail`

Status: `Implemented`

Trace: `external` — administrivia plugin (evicted; its panels and shipped tests cite this RID)

The collector detail page shows one collector's metadata, registry health, manual run action, and run history.

URL shape (chosen for v0):

```text
/administrivia/cares/collector?entity_id=<collector_entity_id>
```

TAP Web pages route from `Page.slug` directly; path parameters under a static page slug are not supported by current Page routing. v0 follows the same precedent the KSI Indicator Profile page uses (entity_id via query param). The Administrivia hosted-surface index records the actual route shape.

Required sections (ordered by operator intent — see
`req-tap-cares-administrivia-collector-readiness-8`):

- header: collector identity (name, description, entity ID) on the left; the
  primary **Run** button large/prominent/alone on the right
- registry details: full registry key, source scope, local key, resolution status
- self-test block: current readiness status, summary, `checked_at`, docs links,
  and accumulated checks, with the secondary **Self-test** button co-located in
  the same row as the results; the block HTMX-polls itself and re-renders from
  the latest persisted `CollectionJob.self_test`
  (`req-tap-cares-administrivia-collector-readiness-9`)
- latest run summary
- run history table

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-administrivia-collector-detail-1 | Single Collector Input | Implemented | Page resolves the collector from a URL-provided `collector_entity_id` or `entity_id`. | |
| req-tap-cares-administrivia-collector-detail-2 | Registry Health Displayed | Implemented | Detail page displays registry key and whether it resolves. | |
| req-tap-cares-administrivia-collector-detail-3 | Manual Run Available | Implemented | Detail page exposes the same human-triggered run action as the homepage. | |
| req-tap-cares-administrivia-collector-detail-4 | Run History Table | Implemented | Detail page lists previous `CollectionJob` nodes for the collector. | |
| req-tap-cares-administrivia-collector-detail-5 | Readiness Detail | Proposed | Detail page displays the full collector self-test result including headline status, summary, checks, safe context, and docs links. | Cross-ref `req-tap-cares-administrivia-collector-readiness`. |

### Run Observability
----
RID: `req-tap-cares-administrivia-run-observability`

Status: `Implemented`

Trace: `external` — administrivia plugin (evicted; its panels and shipped tests cite this RID)

The collector detail page should make previous collection runs inspectable enough to diagnose first-order failures without leaving the CARES administrivia surface.

Run history columns:

| Column | Source | Notes |
| --- | --- | --- |
| Name | `CollectionJob.name` | Link to object viewer or expanded detail |
| Status | `CollectionJob.status` and `CollectionJob.conclusion` | The run's state and, once finished, its conclusion with the reason code |
| Enqueued | `CollectionJob.enqueued_at` | |
| Started | `CollectionJob.task_started_at` | Empty while queued |
| Finished | `CollectionJob.finished_at` | |
| Duration | derived from timestamps | Blank while running |
| Task Result ID | `CollectionJob.task_result_id` | Backend-defined string |
| GRIFT Batches | `CollectionJob --PRODUCED_BATCH--> Batch` edges | imported/skipped counts and IDs, from the edge `disposition` property (`req-grid-edge-produced-batch`); there is no `CollectionJob.grift_batches` field |
| Summary | `CollectionJob.report` summary | At-a-glance one-liner for the run, from the run report's summary. |

v0 does not require a rich log/event stream because that remains backlog work in `spec-tap-cares-collector.md`. The UI should not pretend detailed logs exist until the run-record/log spec exists.

#### Per-run deep dive

The Run column links to a dedicated CARES Run Detail page at slug `/administrivia/cares/run` with query parameter `?entity_id=<CollectionJob entity_id>`. The page renders the run report stored on `CollectionJob.report` (`req-tap-cares-run-report`):

- Run header — collector name + link to its detail page, status pill, the conclusion and its reason, lifecycle timestamps, derived duration, the report's summary, task result ID.
- Scopes table — every declared scope with its terminal status (`req-tap-cares-run-conclusion`).
- Counts strip — the report's exact diagnostic counts by level plus GRIFT imported / skipped batch counts; when the stored sample is capped, a note says how many entries were dropped (`req-tap-cares-run-diagnostics`).
- Diagnostics sections (Errors, Warnings, Info), each listing the stored sample's entries with their `code`, `message`, `site` UUIDv7, and an expandable `context` payload (pretty-printed JSON).
- GRIFT batches section listing imported and skipped batch entity IDs.

The deep dive is read-only; running a collector remains the responsibility of the collector_table and collector_detail panels. The page exists so an operator can answer "what specifically went wrong in this run" without leaving the Administrivia surface — particularly useful for collectors like KSI that accumulate every detected error in a single run.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-administrivia-run-observability-1 | Lifecycle Fields Visible | Implemented | Run history displays status and lifecycle timestamps. | |
| req-tap-cares-administrivia-run-observability-2 | Summary Visible | Implemented | Every finished run shows its conclusion with the reason code and the run report's summary ("Imported 46 indicators (rev_pin v0.1.4)"); the summary is empty when the component set none. | Amended for the run report (tap#1447): `CollectionJob.summary` is gone; the administrivia cutover (administrivia-tap#60) renders this. |
| req-tap-cares-administrivia-run-observability-3 | GRIFT Correlation Visible | Implemented | Imported and skipped GRIFT batch IDs/counts are visible from run history. | |
| req-tap-cares-administrivia-run-observability-4 | Logs Not Invented | Implemented | UI does not invent rich logs before CARES specifies log/event records. | |
| req-tap-cares-administrivia-run-observability-5 | Per-Run Deep-Dive Page | Implemented | Each run history row links to `/administrivia/cares/run?entity_id=<job_uuid>` which renders the full `results["info"]`, `results["warn"]`, `results["error"]` structured events plus per-entry context payloads. Read-only. | Implemented by the `cares_run_detail` panel in `plugins/administrivia/tap_cares/panels/run_detail/`. |

### FedRAMP KSI Collector Path
----
RID: `req-tap-cares-administrivia-ksi-path`

Status: `Implemented`

Trace: `external` — administrivia plugin (evicted; its panels and shipped tests cite this RID)

The first concrete workflow is the ability to open the CARES homepage and manually execute the FedRAMP 20x KSI collector.

This requires:

- a registered collector runner for the KSI catalog collector
- an on-grid `Collector` node for that runner
- the collector table row showing the runner as available
- a Run button for that row
- the run creating a `CollectionJob`
- the job recording success or failure visibly
- any produced GRIFT batches appearing through `CollectionJob --PRODUCED_BATCH--> Batch` edges

The KSI collector's source parsing, safety checks, diff, and GRIFT generation remain governed by `spec-tap-cares-v0.md` and the FedRAMP KSI plugin specs. This requirement only defines the Administrivia path for invoking and observing the collector.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-administrivia-ksi-path-1 | KSI Row Visible | Implemented | CARES homepage includes a FedRAMP 20x KSI collector row when the collector node is seeded. | |
| req-tap-cares-administrivia-ksi-path-2 | KSI Runner Available | Implemented | The row reports available when the KSI collector runner is registered. | |
| req-tap-cares-administrivia-ksi-path-3 | KSI Manual Run | Implemented | Pressing Run enqueues the KSI collector through `run_collection()`. | |
| req-tap-cares-administrivia-ksi-path-4 | KSI Job Observable | Implemented | The resulting job status, summary, and GRIFT batch correlation are visible in the CARES administrivia surface. | |

### Schedule Table
----
RID: `req-tap-cares-administrivia-schedule-table`

Status: `Implemented`

Trace: `external` — administrivia plugin (evicted; its panels and shipped tests cite this RID)

The schedules table lists all on-grid `Schedule` nodes and summarizes their target collector and most recent fire outcome. It mounts as a second panel on the CARES homepage, immediately below the collectors table.

The panel is read-only in v0. Enable/disable toggles, create/edit forms, and schedule deletion are deferred — schedules are created via GRIFT or shell while the operator surface stabilizes.

Initial columns:

| Column | Source | Notes |
| --- | --- | --- |
| Name | `Schedule.name` | Row links to `/administrivia/cares/schedule?entity_id=<schedule_entity_id>` |
| Description | `Schedule.description` | Plain text; gets the dominant horizontal column space, mirroring the collectors table treatment. |
| Target | `SCHEDULED_TARGET` edge → `RunConfiguration` → the `Collector` or `Emitter` it `CONFIGURES`, resolved by `tap_cares.services.schedule_target` | The configuration's name links its page; a collector's name links its detail page. An emitter target is legitimate (`cares.schedule_emitters`): its name shows unlinked with an "emitter" label (no emitter page exists yet, `req-tap-cares-v0-emitter-14`), with no error pill and no misconfigured tint. A target that does not resolve renders as a tinted error cell whose title is the resolver's problem line. |
| Cron | `Schedule.cron_expression` | Code-style badge |
| Enabled | `Schedule.enabled` | `enabled` / `disabled` pill. Disabled rows are tinted the same way non-ready collector rows are tinted today. |
| Last fire | latest `ScheduleFire.status` + `scheduled_for` | Status pill (TRIGGERED / SKIPPED / FAILED / PENDING) plus the slot timestamp. Blank for schedules with no fires yet. |
| Active runs | count over `Schedule → HAS_FIRED → ScheduleFire → TRIGGERED_JOB → CollectionJob` and `→ TRIGGERED_EMISSION → EmissionJob`, by core's occupancy predicates (`occupying_statuses`, `live_emission_jobs`, `req-tap-cares-runconfig-concurrency-6`) | Displayed `N / max_active_runs` so the operator sees both the current count and the cap. |
| Summary | latest `ScheduleFire.summary` | Scheduler-authored one-liner. Truncated; full value in the cell title attribute. |

Row tints:

- Disabled schedules: greyed row, mirrors the non-ready collector treatment.
- Missing target collector: error-tinted row. A schedule whose `SCHEDULED_TARGET` edge points at a Collector with no registered runner will fail every fire forever — surfacing the misconfig on the homepage matters.

The table auto-refreshes via a quiet HTMX GET poll every 5 seconds, same pattern as the collectors table. The poll is rooted on the panel container and re-issued each swap.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-administrivia-schedule-table-1 | All Schedules Listed | Implemented | Table includes every on-grid `Schedule` node. | |
| req-tap-cares-administrivia-schedule-table-2 | Target Linked | In Development | Each row links the schedule's target run configuration's page and the collector it configures (`req-tap-cares-runconfig-selection-1`); a schedule on an emitter's configuration shows the emitter unlinked and labelled "emitter", and is not marked misconfigured; active runs count emissions (`TRIGGERED_EMISSION`) as well as collections. | Under the 0.6 `SCHEDULED_TARGET` (to a `RunConfiguration`) the 0.3 panels showed every schedule as having no target. |
| req-tap-cares-administrivia-schedule-table-3 | Last Fire Summarized | Implemented | Table shows the most recent `ScheduleFire` status, slot, and summary for each schedule. | |
| req-tap-cares-administrivia-schedule-table-4 | Active Runs Visible | Implemented | Active-run count and `max_active_runs` cap are displayed per row. | |
| req-tap-cares-administrivia-schedule-table-5 | Row Drilldown | Implemented | Clicking a schedule row opens the schedule detail page. | |
| req-tap-cares-administrivia-schedule-table-6 | Quiet Auto-Refresh | Implemented | Table polls itself via HTMX GET every 5 seconds and replaces its outer HTML in place. | |
| req-tap-cares-administrivia-schedule-table-7 | Misconfig Surfaced | Implemented | Disabled schedules and schedules with a missing-runner target are visually distinguished from healthy rows. | |
| req-tap-cares-administrivia-schedule-table-8 | Read-Only v0 | Implemented | The table does not surface enable/disable toggles, create/edit forms, or delete actions in v0. | Schedule mutations come via GRIFT or shell until a dedicated edit surface lands. |

### Schedule Detail Page
----
RID: `req-tap-cares-administrivia-schedule-detail`

Status: `Implemented`

Trace: `external` — administrivia plugin (evicted; its panels and shipped tests cite this RID)

The schedule detail page shows one schedule's identity, configuration, target collector, and fire history.

URL shape:

```text
/administrivia/cares/schedule?entity_id=<schedule_entity_id>
```

Same query-parameter pattern as the collector detail page (`req-tap-cares-administrivia-collector-detail`). TAP Web pages route from `Page.slug` directly; path parameters under a static page slug are not supported.

Required sections:

- **Identity** — name, description, entity_id.
- **Configuration** — `cron_expression`, `enabled`, `enabled_at`, `max_active_runs`, `last_schedule_fired`.
- **Target** — the run configuration the schedule targets (`SCHEDULED_TARGET`, `req-tap-cares-runconfig-selection-1`) linked to its page, and the collector it configures linked to its detail page, or the emitter it configures shown unlinked with its registry key (an emitter schedule is legitimate, `cares.schedule_emitters`), all resolved by `tap_cares.services.schedule_target`. If the target collector has no registered runner, surface a "missing runner" callout. If the target does not resolve, surface the resolver's problem line.
- **Fire history** — see [Fire History](#fire-history).

The detail page is read-only in v0, consistent with `req-tap-cares-administrivia-schedule-table-8`. The page also includes a "Back to CARES homepage" link, mirroring the collector detail page footer.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-administrivia-schedule-detail-1 | Single Schedule Input | Implemented | Page resolves the schedule from a URL-provided `entity_id`. | |
| req-tap-cares-administrivia-schedule-detail-2 | Identity Block | Implemented | Detail page displays name, description, and entity_id. | |
| req-tap-cares-administrivia-schedule-detail-3 | Configuration Block | Implemented | Detail page displays cron_expression, enabled, enabled_at, max_active_runs, and last_schedule_fired. | |
| req-tap-cares-administrivia-schedule-detail-4 | Target Block | In Development | Detail page surfaces the target run configuration and the collector it configures, each linked, or the emitter it configures, unlinked with its registry key; an unresolved target or a missing runner is flagged with the reason; an emitter target is not. The fire history follows `TRIGGERED_EMISSION` too, showing an emission's status unlinked (its run page is Backlog, `req-tap-cares-v0-emitter-14`). | |
| req-tap-cares-administrivia-schedule-detail-5 | Fire History Present | Implemented | Detail page includes the fire history table from `req-tap-cares-administrivia-fire-history`. | |
| req-tap-cares-administrivia-schedule-detail-6 | Read-Only v0 | Implemented | The detail page does not surface enable/disable toggles, configuration edit forms, or delete actions in v0. | |
| req-tap-cares-administrivia-schedule-detail-7 | Back Link | Implemented | Page includes a footer link back to `/administrivia/cares`. | |

### Fire History
----
RID: `req-tap-cares-administrivia-fire-history`

Status: `Implemented`

Trace: `external` — administrivia plugin (evicted; its panels and shipped tests cite this RID)

The fire history table lists `ScheduleFire` rows for a single schedule, newest first, so operators can see what the scheduler has actually done for this schedule.

Columns:

| Column | Source | Notes |
| --- | --- | --- |
| Scheduled for | `ScheduleFire.scheduled_for` | UTC minute slot the scheduler evaluated. |
| Fired at | `ScheduleFire.fired_at` | Wall-clock time when the scheduler ran. Useful for spotting tick lag (e.g. `fired_at` later than `scheduled_for + a few seconds` means the consumer was busy or delayed). |
| Status | `ScheduleFire.status_display` | `TRIGGERED` / `SKIPPED` / `FAILED` / `PENDING` pill. |
| Missed | `ScheduleFire.missed_count` | Small badge when greater than zero; dash otherwise. |
| Summary | `ScheduleFire.summary` | Scheduler-authored one-liner. Truncated cell, full text in title attribute. |
| Configuration | the triggered job's `run_configuration_id` and revision | See [Configuration Column On Job Tables](#configuration-column-on-job-tables). Blank when no job exists. |
| Job | `TRIGGERED_JOB` edge → `CollectionJob`, or `TRIGGERED_EMISSION` edge → `EmissionJob` | For a TRIGGERED collection fire, links to the run detail page (`/administrivia/cares/run?entity_id=<job>`); an emission's status shows unlinked, its run page being Backlog (`req-tap-cares-v0-emitter-14`). Blank for SKIPPED / FAILED / PENDING — no underlying job exists. |

The fire history is capped at the most recent 100 fires in v0. Without a retention policy in place yet (see `spec-tap-cares-scheduler.md` Backlog), an every-minute schedule produces 1,440 fires per day; capping at 100 keeps the page usable. The cap is informational, not authoritative — `ScheduleFire` rows continue to accumulate on the grid; the table simply shows the top 100.

The fire history table is read-only. The Job column hops directly to the existing run detail page rather than introducing a fire-specific detail page, since for TRIGGERED fires the run detail already shows every event the scheduler produced for that slot, and for non-TRIGGERED fires the row itself already shows the relevant information (status, summary, missed count).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-administrivia-fire-history-1 | Newest First | Implemented | Fire history rows are sorted by `scheduled_for` descending. | |
| req-tap-cares-administrivia-fire-history-2 | Status Pill | Implemented | Each fire's status is shown as a TRIGGERED / SKIPPED / FAILED / PENDING pill. | |
| req-tap-cares-administrivia-fire-history-3 | Slot And Wall-Clock | Implemented | Each row shows both `scheduled_for` (cron slot) and `fired_at` (wall-clock) so tick lag is observable. | |
| req-tap-cares-administrivia-fire-history-4 | Missed Visible | Implemented | Missed slot count is shown when greater than zero. | |
| req-tap-cares-administrivia-fire-history-5 | Job Drilldown | Implemented | TRIGGERED fires include a Job link to the underlying `CollectionJob` run detail page. | |
| req-tap-cares-administrivia-fire-history-6 | Cap At 100 | Implemented | v0 displays the most recent 100 fires; older fires remain on the grid but are not rendered. | Cap is informational; retention policy is tracked in scheduler backlog. |
| req-tap-cares-administrivia-fire-history-7 | No Standalone Fire Page | Implemented | v0 does not introduce a per-fire detail page; TRIGGERED fires drill to run detail, non-TRIGGERED fires are fully described by the row. | A standalone fire detail page can be added later if a concrete use case emerges. |

### Run Configuration List
----
RID: `req-tap-cares-administrivia-configuration-list`

Status: `In Development`

Hosts the list `req-tap-cares-runconfig-web-1` and `-5` specify, at `/administrivia/cares/configurations` (panel type `cares_run_configuration_list`, bundle `cares-run-configurations`). One row per live configuration of every collector and emitter: component (registry key), name (linked to its page; "Not configurable" for a not-configurable one), description, configurability, stored schema version, valid (with the contradictory / awaits-migration / newer-than-code flag), last successful run, last run's status and conclusion (with its reason, from `RunStatusSummary`), and current failure streak. A `seeded` badge marks a configuration whose `seeded_by` is set. The homepage links to it.

**Data loading.** Gryphon cannot express validity, failure streak or admission limits; owner ruling 2026-11-29 (cares-config Q26): panels call tap_cares service functions. The panel calls `configuration_states` and `run_status` and re-derives none of their rules (`req-grid-search-canonical-read-3`).

**Paging.** The list renders every configuration, unpaged: owner ruling 2026-11-29 (cares-config Q29).

**Reads.** Besides the `tap_cares.services` calls, the panels read a few rows straight from their models: the configuration page reads the configuration it renders through `RunConfiguration.all_objects` (so a retired one still shows), and the create page's picker lists the `Collector` and `Emitter` rows. Accepted for now by owner ruling 2026-11-29 (cares-config Q29); moving them to core reads is a filed follow-up.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-administrivia-configuration-list-1 | Every Configuration Listed | In Development | The list shows every live configuration with its component, name, description, configurability, schema version and validity. | `req-tap-cares-runconfig-web-1`. |
| req-tap-cares-administrivia-configuration-list-2 | Status From Core | In Development | Last success, last status and failure streak are `run_status`'s values, unchanged. | `req-tap-cares-runconfig-web-5`. |

### Run Configuration Page
----
RID: `req-tap-cares-administrivia-configuration-page`

Status: `In Development`

Hosts the page `req-tap-cares-runconfig-web-1` specifies, at `/administrivia/cares/configuration?entity_id=<uuid>` (panel type `cares_run_configuration_detail`). It shows the configuration's identity and the component it configures, configurability, schema id and version, `max_concurrent_runs`, the secret **reference** only (never envelope contents), the validity flags and problems `configuration_state` reports, the settings (migrated in memory where they await migration), the revision history (`configuration_revisions`, ordinal by `history_id`, each linking its batch), and every run that used it with the revision each used (`runs_of_configuration`; refusals included, reading "no revision"). An optional `&history_id=<n>` pins a revision: the page shows that revision's settings and secret ref, which is where a job table's configuration link lands (`req-tap-cares-runconfig-web-4`). The runs table shows 25 runs a page, newest first, with Newer / Older links (`&runs_page=<n>`): owner ruling 2026-11-29 (cares-config Q29).

A not-configurable configuration reads "Not configurable", says the component runs without settings, and offers no edit. A configuration whose `seeded_by` is set shows the seeded warning (`req-tap-cares-runconfig-web-6`): it names the source and says the next boot overwrites edits, so to keep your own settings, create a new configuration (linked). For a not-configurable one, which has no edit and no second configuration, the warning says only that it changes when its seed changes.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-administrivia-configuration-page-1 | Page Contents | In Development | The page shows settings, secret ref, flags, revision history and the runs that used it with their revisions. | `req-tap-cares-runconfig-web-1`. |
| req-tap-cares-administrivia-configuration-page-2 | Pinned Revision | In Development | With `history_id`, the page shows that revision's settings. | `req-tap-cares-runconfig-web-4`. |
| req-tap-cares-administrivia-configuration-page-3 | Not Configurable | In Development | A not-configurable configuration reads "Not configurable", says the component runs without settings, and has no edit action. | `req-tap-cares-runconfig-web-1`. |
| req-tap-cares-administrivia-configuration-page-4 | Seeded Warning | In Development | A configuration with `seeded_by` shows a warning naming the source and saying the next boot overwrites edits. | `req-tap-cares-runconfig-web-6`. |
| req-tap-cares-administrivia-configuration-page-5 | Runs Paged At 25 | In Development | The runs table shows 25 runs a page, newest first; with 27 runs, page 1 shows 25 and page 2 shows the other 2. | Owner ruling 2026-11-29 (cares-config Q29). |

### Run Configuration Create And Edit
----
RID: `req-tap-cares-administrivia-configuration-edit`

Status: `In Development`

Hosts tap_cares's generic `RunConfigurationEditorDescriptor` (`req-tap-cares-runconfig-web-2`) on two pages: `/administrivia/cares/configuration/new?component=<scope:key>` and `/administrivia/cares/configuration/edit?entity_id=<uuid>`. One panel type, `cares_run_configuration_editor`, mounts twice; each instance declares `config.mode` (`create` or `edit`), required and without a default. Without `component`, the create page lists the configurable collectors and emitters to pick from. The form is the descriptor's (typed fields from the component's `CONFIG_SCHEMA`; raw JSON with the reason when the schema is not form-drawable); a save goes through the descriptor and so the configuration service. When the service refuses, the panel re-renders the bound form with each refusal beside its field. A successful save opens the configuration's page. The edit form of a seeded configuration shows the seeded warning, and saving is still allowed (`req-tap-cares-runconfig-web-6`). A not-configurable configuration has no edit form.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-administrivia-configuration-edit-1 | Saves Through The Service | In Development | Create and edit save through the descriptor and configuration service, and open the configuration's page. | `req-tap-cares-runconfig-web-2`. |
| req-tap-cares-administrivia-configuration-edit-2 | Refusals Per Field | In Development | A refused save re-renders the bound form with the refusal on its field and writes nothing. | `req-tap-cares-runconfig-web-2`. |
| req-tap-cares-administrivia-configuration-edit-3 | Seeded Edit Allowed | In Development | A seeded configuration's edit form shows the warning and saves. | `req-tap-cares-runconfig-web-6`. |

### Configuration Column On Job Tables
----
RID: `req-tap-cares-administrivia-job-configuration-column`

Status: `In Development`

The collection job tables (the collector detail run history, the run detail page, and the schedule fire history) gain a Configuration column: the configuration's name (named through `configurations_by_id`, a retired one included and marked) linked to its page at the revision the run used (`&history_id=`), with that revision's version. A run that bound no revision (refused at the limit, ended before reading one, or not started yet) reads "no revision". The emission half waits on the emitter job table (`req-tap-cares-v0-emitter-14`, Backlog).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-administrivia-job-configuration-column-1 | Collection Tables | In Development | Each collection job table row names its configuration and links its page at the run's revision. | `req-tap-cares-runconfig-web-4`, collection half. |
| req-tap-cares-administrivia-job-configuration-column-2 | Emission Tables | Backlog | Each emission job table row does the same. | Waits on `req-tap-cares-v0-emitter-14`. |

### API Trigger Surface
----
RID: `req-tap-cares-administrivia-api-trigger`

Status: `Backlog`

Manual collector execution should eventually be reachable through a TAP API endpoint rather than only through a bespoke HTMX panel POST.

The reason is architectural, not cosmetic: external requests that trigger operational behavior should converge on `tap_api` so TAP has one chokepoint for authorization, validation, auditing, rate limiting, error shaping, and future machine clients. HTMX may still be used in the browser, but it should call or be backed by the same API contract rather than growing parallel behavior inside individual panel handlers.

Future API shape should be specified before implementation. A possible route family:

```text
POST /api/tap_cares/collectors/{collector_entity_id}/runs
```

The future API endpoint must call the same CARES execution service as the v0 HTMX handler. It must not duplicate collection semantics or bypass service-layer node and edge creation.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-administrivia-api-trigger-1 | Backlog Requirement Exists | Backlog | A future API trigger surface is tracked explicitly. | |
| req-tap-cares-administrivia-api-trigger-2 | API Chokepoint | Backlog | Future externally-triggered collector runs route through `tap_api` or an approved plugin API router. | |
| req-tap-cares-administrivia-api-trigger-3 | Shared Service | Backlog | The API endpoint calls the same CARES execution service used by the Administrivia surface. | |
| req-tap-cares-administrivia-api-trigger-4 | No Duplicate Semantics | Backlog | API and HTMX/browser behavior do not grow separate collector execution logic. | |
| req-tap-cares-administrivia-api-trigger-5 | Management Controls | Backlog | API design accounts for authorization, validation, auditing, error shaping, and rate limiting. | |

## Out Of Scope

- Autonomous collector execution.
- Scheduler administrivia.
- Receiver, emitter, and action administrivia (emitter configurations appear in the run configuration list; emitter Run controls are Backlog with `req-tap-cares-v0-emitter-14`).
- Rich collector log/event records beyond existing `CollectionJob` fields.
- A credential/authenticator management UI.
- General capability enable/disable or feature-flag behavior.

## Future

- Add scheduler status and schedule-triggered run history once CARES scheduler specs land.
- Add receiver, emitter, and action sections to the CARES homepage.
- Define a richer run detail page once status/log/event records are specified.
- Add Administrivia affordances for reviewing GRIFT batches before merge if the collector workflow separates collection and merge in a later phase.
- Replace the raw `collector_registry` scope in the Source Plugin column with the owning plugin's human-readable display name. A first attempt added per-scope display metadata to `ScopedRegistry`; it was backed out in favor of focusing on functional fixes. The durable path is a dedicated TAP-level plugin registry that lets any Administrivia page look up plugin display metadata by slug; that registry doesn't exist yet and should be specified before the column copy changes.
