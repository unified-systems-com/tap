# tap-cares Receiver Specification

## Philosophy

A receiver is the R in CARES: an inbound endpoint an outside system calls to hand TAP data. Until
2026-12-06 it was a component of its own, with a protocol-handler registry, a core gate, authenticators,
operator activation bound to served code, limits, health and a record per request. Owner ruling **l1**
(unified-systems-com/tap#1766) replaced all of that: **a receiver is a `tap_api` route.** An app hands
tap_api a router (`req-tap-api-router-hook`); an operation that accepts an explicit credential
(`tap_auth`'s `Accepts("oauth_bearer")` or `Accepts("signed_request")`, `req-tap-api-credentials`) makes
its mount *switched*: it installs off, answers `404` while off, and is switched on by an operator with
`manage.py api_route on <label>` (`req-tap-api-route-switch`). `tap_auth` resolves and audits every
explicit credential before the view runs; the view's writes run as the resolved user, so every batch they
commit names that user. The credential's own provenance on the batch (`tap_auth.credential`) is
`tap_auth`'s follow-up and not built yet (see [The Opt-In Reception Job](#the-opt-in-reception-job)).

What `tap_cares` keeps is small, and this spec is only that: the **"receiver extras"** on a switched route.

- **The `Receiver` node** (`req-tap-cares-receiver-node`): one per switched mount, keyed by its app label,
  written by boot's reconcile as the shared receiver actor. It is where the route's operator settings
  attach and where its receptions are recorded from.
- **The route's settings** (`req-tap-cares-receiver-settings`): a route with operator settings declares
  them collector-style through `AppConfig.api_route_settings()`, keeps them on a `RunConfiguration` that
  `CONFIGURES` its node, and reads them live on each request (`req-tap-api-route-switch-5`).
- **The opt-in reception job** (`req-tap-cares-receiver-record`): a route whose write mints run-keyed
  nodes opens a `ReceptionJob` to key them by. Nothing else needs one.
- **The shared receiver actor** (`req-tap-cares-receiver-actor`): `tap_cares.receiver`, the program actor a
  signed-request scheme names and the bookkeeping runs as.
- **The sample** (`req-tap-cares-receiver-sample`): a signed-only route in the test profile that proves the
  extras end to end, and the reference an author copies.

What l1 dropped is listed under [Retired Requirements](#retired-requirements): the activation binding,
served-code digests and reload; the receiver gate, protocol handlers and authenticators (now `tap_auth`'s
credential kinds); receiver limits (one site-wide body bound, `req-tap-api-body-bound`, and a signed
scheme's own cap); health; the mandatory reception record (failed authentication is `tap_auth.auth_failed`;
write provenance belongs on the batch, by its actor now and by `tap_auth.credential` once that is built). The owner confirmed the drops for `/mcp` on 2026-12-06: "the old shape
was too complicated to begin with."

## Goals

|    |              |                                                                 |
| :---: | ---       | ---                                                             |
| 1. | A Route | An inbound endpoint is a `tap_api` route; `tap_cares` adds a node, settings and an opt-in run, never a second door |
| 2. | Declared | A switched route's app declares its settings (or that it has none), its preflight and, for a signed route, its scheme; nothing defaults one |
| 3. | Live | Settings are read on each request, as the switch is; no binding, no reload |
| 4. | A Mirror | The node, the configuration and the run reuse the collector's machinery |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-cares-receiver-shape | [What A Receiver Is](#what-a-receiver-is) | Implemented | A switched `tap_api` route; not schedulable |
| req-tap-cares-receiver-node | [The `Receiver` Node](#the-receiver-node) | Implemented | One per switched mount, keyed by app label, written by reconcile |
| req-tap-cares-receiver-settings | [Route Settings](#route-settings) | Implemented | `api_route_settings()` required; settings read live from one configuration |
| req-tap-cares-receiver-actor | [The Receiver Actor](#the-receiver-actor) | Implemented | The shared `tap_cares.receiver` program actor |
| req-tap-cares-receiver-record | [The Opt-In Reception Job](#the-opt-in-reception-job) | Implemented | A run only for a route that mints run-keyed nodes |
| req-tap-cares-receiver-sample | [The Sample Receiver](#the-sample-receiver) | Implemented | A signed-only route in the test profile |
| req-tap-cares-receiver-amendments | [Amendments To Other Specs](#amendments-to-other-specs) | Implemented | Each list of component kinds names the receiver |
| req-tap-cares-receiver-class | [Retired Requirements](#retired-requirements) | Retired | Ruling l1 |
| req-tap-cares-receiver-protocol | [Retired Requirements](#retired-requirements) | Retired | Ruling l1; protocols are tap_api's |
| req-tap-cares-receiver-gate | [Retired Requirements](#retired-requirements) | Retired | Ruling l1; `tap_auth.middleware.CredentialMiddleware` and `Accepts` |
| req-tap-cares-receiver-limits | [Retired Requirements](#retired-requirements) | Retired | Ruling l1; `req-tap-api-body-bound` and a scheme's `max_body_bytes` |
| req-tap-cares-receiver-authenticators | [Retired Requirements](#retired-requirements) | Retired | Ruling l1; `tap_auth` credential kinds |
| req-tap-cares-receiver-context | [Retired Requirements](#retired-requirements) | Retired | Ruling l1 |
| req-tap-cares-receiver-activation | [Retired Requirements](#retired-requirements) | Retired | Ruling l1; `req-tap-api-route-switch` |
| req-tap-cares-receiver-actions | [Retired Requirements](#retired-requirements) | Retired | Ruling l1 |
| req-tap-cares-receiver-mcp | [Retired Requirements](#retired-requirements) | Retired | Ruling l1; MCP is the `mcp` plugin's route, under its own spec |
| req-tap-cares-receiver-lockdown | [Retired Requirements](#retired-requirements) | Retired | Ruling l1 |
| req-tap-cares-receiver-backlog | [Retired Requirements](#retired-requirements) | Retired | Ruling l1 |

## What A Receiver Is
----
RID: `req-tap-cares-receiver-shape`

Status: `Implemented`

A receiver is a switched `tap_api` mount: an installed app's router (`get_api_router()`) at least one of
whose operations accepts a credential other than the session. `tap_api.mounts.switched_labels()` lists
them; it builds no URLconf and touches no database. Everything about serving it (the route shape, the
credential kinds, the switch, the preflight, the body bound) is `tap_api`'s and `tap_auth`'s, specified in
`tap_api/specs/spec-tap-api-v0.md` and contract #2 on tap#1766.

A receiver is not schedulable: a schedule whose target configuration `CONFIGURES` a `Receiver` is refused.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-shape-1 | A Fourth Component | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Proposed`. |
| req-tap-cares-receiver-shape-2 | Its Own Registry | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): there is no receiver registry; `tap_api.mounts` resolves the routes. | Was `Implemented`. |
| req-tap-cares-receiver-shape-3 | Not Schedulable | Implemented | A `SCHEDULED_TARGET` edge to a configuration that `CONFIGURES` a `Receiver` is refused at the close of the write. | `tap_cares/schedule_consistency.py`; the seed guard refuses a bundle schedule on one too. |

## The `Receiver` Node
----
RID: `req-tap-cares-receiver-node`

Status: `Implemented`

Each switched mount has one `Receiver` node: `name` (the app's verbose name), `description`, and
`api_label`, the mount's app label verbatim, which is its natural key. `tap_cares.receivers.nodes.
reconcile_receiver_nodes()` is the only writer. Boot runs it beside the collector, emitter and action
reconciles, and so do `validate_plugin`'s runs level and the upgrade fixture, which seed plugins outside a
boot. It runs as the shared receiver actor, authorized once at its top for `cares.record_receptions`. It
first checks every switched mount's settings declaration (`req-tap-cares-receiver-settings`), so an app
that declares none refuses boot before anything is written. A missing node is created with a minted id; a
drifted name or description is patched. A node whose label no longer serves a switched mount is kept and
logged, never retired: a retirement needs `grid.delete`, which the receiver actor does not hold, and the
node may still carry an operator's configuration, as a collector's node outlives its plugin.

`Receiver` is version 3. A grid holding a receiver written before l1 is reloaded, not migrated: such a
receiver names a registry key, not a route, and nothing is backfilled (pre-users, owner note 2026-11-13).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-node-1 | Registration Writes Nothing | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-node-2 | Reconcile Is Idempotent | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-node-3 | Paths Derived, Not Listed | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-node-4 | Path Collisions Refused | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-node-5 | Exempt From The First Request | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-node-6 | One Node Per Switched Mount | Implemented | After reconcile, each switched mount has exactly one `Receiver` node keyed by its app label, a session-only mount has none, and a second reconcile with nothing changed writes nothing. | `tap_cares/tests/test_receiver_routes.py`; `tap_plugins/tests/test_sample_receiver.py`. |
| req-tap-cares-receiver-node-7 | An Unswitched Label Keeps Its Node | Implemented | When a label stops serving a switched mount, reconcile keeps its node and logs `[6d2f]` naming it; nothing is retired. | `tap_cares/tests/test_receiver_routes.py`. |

## Route Settings
----
RID: `req-tap-cares-receiver-settings`

Status: `Implemented`

Every app with a switched mount defines `AppConfig.api_route_settings()` (`tap_cares.receivers.nodes.
SETTINGS_HOOK`). It returns `None`, declaring that the route has no operator settings, or a class carrying
the collector-style declaration: `CONFIG_SCHEMA` with `CONFIG_SCHEMA_VERSION` (and `CONFIG_MIGRATIONS`),
or `RUN_CONFIGURATION = NOT_CONFIGURABLE`, with the same secret declarations a collector may make. The
class is checked by `check_declaration` on a view that supplies both overlap declarations as `False` (a
request is not a scheduled run). An app with no hook, or with a refused declaration, refuses boot
(`api_route_settings` refuse-boot flaw); nothing defaults the choice (explicit over silent defaults,
owner ruling Q85c).

A route with settings keeps them on exactly one live `RunConfiguration` that `CONFIGURES` its `Receiver`
node, written through the configuration service, the editor, a boot profile `configurations` entry
(`"receiver": "<app label>"`) or its plugin's seed, under the same rules as any configuration. A route
with no settings takes no configuration: one that configures its node is refused. The route reads its
settings with `tap_cares.receivers.nodes.route_settings(api_label)` on every request
(`req-tap-api-route-switch-5`), which returns a copy of that configuration's settings, or `None` when the
route declares none, has no live node or not exactly one live configuration, the stored settings fail the
declaration's schema at its current version, or any read fails (only the exception's class is logged,
`[6d2e]`; a read fault is unconfigured, as `tap_api.switch.is_serving`'s is off). Settings stamped with an
older schema version are first carried forward by the declaration's own `CONFIG_MIGRATIONS` steps
(`migrate_settings`, as a collector's run does at its start), so a version bump never strands a valid
configuration; a newer stamp, a missing step or a step that fails reads as `None`. So does a configuration
saved under another declaration: a different configurability, or, at the same schema version, a different
schema `$id`. It never raises and applies no default. The read runs under core's own authority, as the
shared receiver actor (authorized once at its top for `grid.read`), never under the request's caller: a
route's settings are core's configuration, not data the caller reads, so a bearer token whose human or
ceiling lacks `grid.read` still gets its configured route.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-settings-1 | Declared Or Refused | Implemented | A switched mount whose app has no `api_route_settings()`, or whose class fails `check_declaration`, refuses reconcile; `None` declares no settings; a valid class yields its declaration. | `tap_cares/tests/test_receiver_routes.py`. |
| req-tap-cares-receiver-settings-2 | Read Live, Never Guessed | Implemented | `route_settings` returns the one live configuration's settings and, after an edit, the edited ones on the next call; settings stamped with an older schema version are carried forward by the declaration's own steps, as a collector's run does, then validated; it returns `None` for a route with no settings, with no node, with no configuration, with stored settings that fail the schema after any such carry, stamped with a newer schema version or one no step carries, saved under another configurability or another schema `$id` at the same version, and on a read fault, logging only the exception's class. The read is the receiver actor's: a caller with a `grid.discover`-only or empty ceiling, or without `grid.read`, gets the same settings and no flaw is logged. | `tap_cares/tests/test_receiver_routes.py`; `req-tap-api-route-switch-5`; tap#1762 items 11 and 13. |

## The Receiver Actor
----
RID: `req-tap-cares-receiver-actor`

Status: `Implemented`

`tap_cares.receiver` is one shared, protected program actor, minted by auth sync with exactly the
`tap_cares.receiver` role: `grid.read`, `grid.write`, `grid.import_grift` and `cares.record_receptions`
(owner direction 2026-12-05). A signed-request scheme names it as the user a verified request runs as
(`tap_auth.signed_request.SignedRequestScheme.actor`), so a signed route's writes are attributed to it.
The receiver bookkeeping runs as it: the `Receiver` nodes' reconcile and an opt-in reception job's
lifecycle, each authorized once at its top for `cares.record_receptions`, as a collector's batches are.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-actor-4 | Who Ran It Is Recorded | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-actor-14 | Bound Only After Authentication | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-actor-15 | A User-Yielding Authenticator Runs As The User | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Proposed`. |
| req-tap-cares-receiver-actor-16 | A User Lacking The Capability Is Refused | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-actor-17 | Attribution Names The User | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-actor-11 | Shared Actor After Sync | Implemented | After auth sync, one protected program actor `tap_cares.receiver` exists, a member of exactly the protected group `tap_cares.receiver`, whose grants are exactly `grid.read`, `grid.write`, `grid.import_grift` and `cares.record_receptions`; a second sync creates no second actor or group and changes no grant, and a stray grant or group membership is removed. | Owner direction 2026-12-05. |
| req-tap-cares-receiver-actor-12 | Program-Only | Implemented | The receiver actor is `program`-kind with no usable password; a password set on it is repaired by the next sync; a password login as it fails; its role is assignable to programs only and is not login-grantable. | Mirrors `tap_cares.collector`. |
| req-tap-cares-receiver-actor-13 | Reads And Writes Under acting_as | Implemented | With no other actor bound, `acting_as` the receiver actor reads a node, writes a small batch through `write_batch` and imports one through `grift_import`, each batch authorized once at its top and attributed to `tap_cares.receiver`. | Owner direction 2026-12-05. |

## The Opt-In Reception Job
----
RID: `req-tap-cares-receiver-record`

Status: `Implemented`

A route records nothing of its own by default: failed authentication is `tap_auth`'s audit record
(`tap_auth.auth_failed`), and every batch a credentialed request commits is to carry that credential's
provenance (`tap_auth.credential`), which is `tap_auth`'s follow-up to contract #2 and **not built yet**;
until it lands, a write's batch carries its actor only, plus the job's id when a reception opened one. A
route whose write mints run-keyed nodes (a type that inherits `RunMinted`, whose natural key holds
`tap_run_id`) needs a run to key them by, and opens one with `tap_cares.receivers.reception.reception(request,
api_label=...)`:

- the block's first `submit_grift` opens a `ReceptionJob` through `open_run`, as its own owner, as the
  receiver actor on a lifecycle batch of its own (source `tap_cares.reception`), with a `HAS_RECEPTION_JOB`
  edge from the label's `Receiver` node. The job names the route (`api_label`), the request id
  (`correlation_id`, `tap_auth`'s), the credential kind, the user it resolved to and, for a bearer token,
  the client; never a credential;
- each `submit_grift` runs as the request's caller (its bound caller context, never replaced), is
  authorized once at its top for `grid.import_grift`, stamps the job's id on every run-minted node, and
  stamps `metadata.reception` (`job_id`, `api_label`) on every batch; the job's row lock is held through
  each batch's commit, and the rows each landed batch wrote are counted inside it;
- a safe method (`GET`, `HEAD`, `OPTIONS`, `TRACE`) never writes: `submit_grift` is refused before
  anything opens;
- the job closes when the block exits: `complete` when every batch landed and the block returned,
  otherwise `failed` (`partial_effect` when something landed); the lifecycle batch closes or fails with
  it, and only the exception's class is recorded. A block that writes nothing opens no job. A job its dead
  worker left running is abandoned by the mop-up, which also fails its lifecycle batch.

`ReceptionJob` is version 2; a grid holding a reception written before l1 is reloaded.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-record-1 | One Started, At Most One Finished | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-record-2 | No Content Kept | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-record-3 | Reads Leave No Run | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-record-4 | Writes Leave One Run | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-record-6 | Committed Then Raised | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-record-7 | Committed Then Rejected | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-record-8 | Processing Apart From Delivery | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-record-5 | Lifecycle By The Receiver Actor | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-record-9 | Lock Held Through The Commit | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-record-10 | Orphan Closed By The Flat-Age Fallback | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-record-11 | Rejected Import Is Not Complete | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-record-12 | Safe Methods Never Write | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-record-13 | Only Valid Batch Ids Recorded | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-record-14 | No Answer Is Not Complete | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-record-15 | Setup Failure Still Finished | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-record-16 | Writes Leave One Run | Implemented | A signed request to the sample that writes one node leaves one `ReceptionJob` `complete`, linked from the route's node, naming the route, `signed_request` and the receiver actor; the node carries the job's id and the batch `metadata.reception`. | `tap_plugins/tests/test_sample_receiver.py`. |
| req-tap-cares-receiver-record-17 | No Write, No Run | Implemented | A block that submits nothing opens no job, and a `GET` that submits is refused before anything is written. | `tap_plugins/tests/test_sample_receiver.py`. |
| req-tap-cares-receiver-record-18 | Committed Then Raised | Implemented | A block that commits one batch and then raises leaves its job `failed` / `partial_effect` with outcome `error`, and the exception's message is not recorded. | `tap_plugins/tests/test_sample_receiver.py`. |

## The Sample Receiver
----
RID: `req-tap-cares-receiver-sample`

Status: `Implemented`

Core's in-tree fixture plugin `validation_sample` (`tap_plugins/tests/fixtures/validation_sample`), which
only the `core_ci` test profile installs, hands tap_api one router: `POST
/api/validation_sample/sample-receiver`, with `auth=Accepts("signed_request")`. Its app declares:

- `api_signed_request_scheme()`: header `X-Sample-Signature`, prefix `sha256=`, challenge
  `HMAC-SHA256 realm="validation_sample", header="X-Sample-Signature"`, key `validation_sample:sample_receiver`
  of kind `validation_sample_hmac_key`, field `hmac_key`, `max_body_bytes` 1024 (owner ruling 2026-12-06,
  Q88a), actor `tap_cares.receiver`;
- `api_route_preflight()` returning `[]` and `api_route_settings()` returning `None`: it has nothing to
  check and no settings.

It installs off. An operator provisions the envelope and runs `manage.py api_route on validation_sample`.
`tap_auth` verifies the signature (a missing, malformed or wrong one answers `401` with the challenge; a body
over 1024 bytes `413`; an envelope with no key `500`), so the view runs only for a verified request. The
view accepts exactly `{"message": "<non-empty text>"}` and refuses with `400`, writing nothing, a body
that is not JSON, names a member twice, is not that one-member object, or whose message holds a NUL or a
lone surrogate. An accepted request mints one `validation_sample__sample_reception` (natural key `tap_run_id`)
through the opt-in reception job and answers `201` naming the job and the node.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-sample-1 | End To End | Implemented | With the sample switched on, a signed POST answers `201`, leaves one `ReceptionJob` `complete` and one node stamped with its id; an unsigned or wrongly signed POST answers `401` with the challenge and writes nothing; an oversized body answers `413`; while the route is off, the same POST answers `404`. | `tap_plugins/tests/test_sample_receiver.py`, on the real URLconf and the real `api_route` command. Live on a booted `core_ci` stack, 2026-12-07. |
| req-tap-cares-receiver-sample-2 | Not In A Production Profile | Implemented | No shipped production boot profile registers or enables the sample receiver. | A profile not marked `dev_local` counts as production. `tap_plugins/tests/test_sample_receiver.py`. |

## Amendments To Other Specs
----
RID: `req-tap-cares-receiver-amendments`

Status: `Implemented`

Trace: `process` — amendments carried in the pull requests that land this spec; the amended specs and the receiver branch at each listed site are the record

Each list of component kinds names the receiver, the way the action spec named actions (owner ruling
2026-12-04, Q29a: there is no shared table of component kinds). `spec-tap-cares-run.md` names
`ReceptionJob` as a self-owning owner job beside `CollectionJob`, `EmissionJob` and `ActionJob`, and the
mop-up sweeps it. `spec-tap-cares-run-configuration.md` names `Receiver` as a fourth `CONFIGURES` target. The
scheduler is not amended: receivers are not schedulable (`req-tap-cares-receiver-shape-3`).

**As built after l1.** A receiver branch remains at each site that names the kinds: the self-owning owner
types (`tap_cares/runs.py`), the mop-up's owner and program-actor lookups (`tap_cares/run_lifecycle.py`), the
`CONFIGURES` target check (`tap_cares/run_configuration_consistency.py`, which reads a receiver's
declaration from its route), the configuration service (a receiver is named by its app label), boot profile
`configurations`, the seed guard, run inspection, the schedule write check and boot's kind-collision
preflight. The activation fields (`desired_state`, `activated_*`) and `receiver_limits` are gone from
`RunConfiguration` (version 5).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-amendments-1 | Amended Together | Retired | The pull request that lands this spec carries each amendment in the table, and each amended spec states that a receiver has a run configuration and, for a request that writes, a run under its rules. | Owner ruling 2026-12-04, Q29a. Retired 2026-12-07 by ruling l1 (tap#1766, #1807 review): a route has a configuration only when it declares settings ([Route Settings](#route-settings)), and a run only when it opts in ([The Opt-In Reception Job](#the-opt-in-reception-job)). |
| req-tap-cares-receiver-amendments-2 | Schedulers Untouched | Implemented | No amendment adds a receiver to a list of schedule targets; the scheduler spec's target lists are unchanged by this spec. | |

## Retired Requirements
----

Ruling l1 (2026-12-06, unified-systems-com/tap#1766) retired the receiver component's own machinery. Each
row keeps its number; none is reused. What replaced each RID is named in the requirements table above.

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-class-1 | Missing Declaration Refused | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-class-2 | Both Halves Refused | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-class-3 | Unknown Names Refused | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-class-4 | Protocol Configuration Validated | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-protocol-1 | Handler Declares Its Schemas | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-protocol-2 | https Mounts On The Web Service | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Proposed`. |
| req-tap-cares-receiver-protocol-3 | Methods Enforced | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-protocol-4 | Serving Layer Confirmed | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-protocol-5 | Plugin Handler Accepted | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Proposed`. |
| req-tap-cares-receiver-protocol-6 | Incomplete Handler Refused | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-protocol-7 | Unregistered Protocol Refused | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-protocol-8 | Handler Code Bound | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-gate-1 | Not Serving Is Unmounted | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-gate-2 | Order Holds | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-gate-3 | Cookies Ignored | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-gate-4 | No CSRF On Non-Session Receivers, Unchanged Elsewhere | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-gate-12 | Session Receiver Checks CSRF | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-gate-13 | Bearer Receiver Ignores The Session | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Proposed`. |
| req-tap-cares-receiver-gate-14 | Site Frame Protection On Gate Answers | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-gate-5 | Body Unread Until Verified | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-gate-6 | Stalled Upload Freed | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-gate-7 | Disconnected Stream Recorded Once | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-gate-10 | One Snapshot Per Request | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-gate-11 | Pinned Runner Or Refused | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-gate-8 | Serving Layer Lost After Activation | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-gate-9 | Worker Death Leaves A Started Record | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Proposed`. |
| req-tap-cares-receiver-limits-1 | No Defaults | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-limits-11 | Body Size Bounded | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-limits-2 | Body Limit Answers | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-limits-12 | Other Limits Answer | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-limits-3 | Deadline Bounds The Request | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-limits-4 | Same Caps On Every Worker | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-limits-5 | Live Overrun Keeps Its Slot | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-limits-6 | Exactly The Cap Under Contention | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-limits-9 | Lease Outlasts Confirmed Termination | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-limits-10 | Rate History Survives Reload | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-limits-7 | Nothing Culled | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-limits-8 | Failed Renewal Fails Admission Closed | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-authenticators-1 | Always Called, Always Recorded | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-authenticators-2 | OAuth Bearer Checks Audience | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Proposed`. |
| req-tap-cares-receiver-authenticators-3 | Own Authenticator Treated Alike | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-authenticators-4 | No Credential In The Record | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-context-1 | Standard Calls Recorded | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-context-2 | Denial Shares The Id | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-context-3 | Rejected Payload Writes Nothing | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-context-4 | Labels Never Carry Request Text | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-activation-1 | Installs Inactive | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-activation-2 | One Writer, Gated, Audited | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-activation-3 | Code Change Stops, Other Changes Stage | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-activation-6 | Reload Moves The Binding Atomically | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-activation-7 | Gate Reads The Bound Row | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-activation-4 | Refused While Unready | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-activation-8 | Served Code Bound | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-activation-5 | Two Fields Apart | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Implemented`. |
| req-tap-cares-receiver-actions-1 | Through The Entry Point | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-actions-2 | Ceiling Applies | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-actions-4 | Nothing Survives A Failed Edge | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-actions-3 | Live Reception Only | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-mcp-1 | Registered As A Receiver | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-mcp-2 | Read-Only Ceiling On Policy Checks | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-mcp-3 | Unlisted Tools Absent | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-mcp-5 | Disallowed Origin Refused | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-mcp-6 | Headers Agree With The Body | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-mcp-8 | Search Dispatch Mapping Bound | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-mcp-7 | Module Search Code Bound | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-mcp-4 | Tool List Edit Staged Until Reload | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-mcp-9 | Runs As The Token's Human | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-mcp-10 | Scope Checked Once, Step-Up Answered | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-mcp-11 | Listing Is The Intersection | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-lockdown-1 | One Actor Per Receiver | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-lockdown-2 | Refused Elsewhere | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-lockdown-3 | Bookkeeping Path, Own Rows Only | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-lockdown-4 | Ceiling Holds | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-lockdown-5 | Scopes Carried End To End | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-lockdown-6 | GRIFT Path Still Capped | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-lockdown-7 | Streaming Iterator Capped | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-lockdown-8 | No Widening By Reconstruction | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-lockdown-9 | The Human's Loss Applies At Once | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-lockdown-10 | Role Grants Stage, Removals Apply | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
| req-tap-cares-receiver-backlog-1 | Deferred Work Named | Retired | Retired 2026-12-06 by ruling l1 (tap#1766): receivers became tap_api routes. | Was `Backlog`. |
